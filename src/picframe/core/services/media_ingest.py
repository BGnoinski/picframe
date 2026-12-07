"""
Media Ingest Service.

This module provides a background worker that watches an incoming directory
for uploaded media and moves it into the picture directory. Videos the current
device cannot play through its hardware decode path are transcoded first. The
worker runs one job at a time and backs off while the CPU is hot so long
transcodes do not push the board into thermal throttling.
"""

import errno
import json
import logging
import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from picframe.core.events.dto import CurrentMediaChangedEvent, State, StateEvent
from picframe.core.models.media import MediaType
from picframe.core.ports import IThermalSensor
from picframe.core.renderers.gst_playback_policy import (
    DEFAULT_SOFTWARE_DECODE_LIMIT,
    RPI_HARDWARE_DECODE_LIMITS,
    PlaybackPolicy,
    VideoStreamFacts,
)
from picframe.core.repositories.interfaces import IConfigRepository
from picframe.core.utils.video_transcoder import (
    HDR_TRANSFERS,
    TranscodeTarget,
    build_ffmpeg_command,
)

logger = logging.getLogger(__name__)

INGEST_ACTION_MOVE = "move"
INGEST_ACTION_TRANSCODE = "transcode"
INGEST_ACTION_REJECT = "reject"

INGEST_STATE_QUEUED = "queued"
INGEST_STATE_PROCESSING = "processing"
INGEST_STATE_PAUSED = "paused"
INGEST_STATE_DONE = "done"
INGEST_STATE_FAILED = "failed"

DEFAULT_IMAGE_EXTENSIONS = [".jpg", ".jpeg", ".png", ".heic", ".heif"]
DEFAULT_VIDEO_EXTENSIONS = [".mp4", ".mkv", ".flv", ".mov", ".avi", ".webm", ".hevc"]
PARTIAL_SUFFIX = ".part"
# Upload names are staged with a prefix and suffix; keep the result under NAME_MAX.
MAX_UPLOAD_NAME_BYTES = 200
PROBE_TIMEOUT_SECONDS = 120.0
FFMPEG_NICENESS = 10
FFMPEG_STOP_TIMEOUT_SECONDS = 10.0
PAUSE_REASON_VIDEO = "Waiting for the video to finish"
# Attempts per file before an unexpected error moves it to the failed directory.
MAX_ATTEMPTS = 3
ERROR_BACKOFF_SECONDS = 5.0
# Wait before retrying when a required tool such as ffmpeg is missing.
RETRY_LATER_SECONDS = 60.0
# Partial files in the incoming directory younger than this may still be uploading.
STALE_PARTIAL_SECONDS = 3600.0
MAX_ERROR_LENGTH = 500


class IngestRetryLater(Exception):
    """A file cannot be processed yet for a reason unrelated to the file itself."""


@dataclass(frozen=True)
class IngestPlan:
    """The planned handling for a single incoming file."""

    action: str
    reason: str
    target: TranscodeTarget | None = None


@dataclass
class IngestJob:
    """Status of a file seen in the incoming directory."""

    filename: str
    state: str
    message: str = ""
    output: str | None = None


def probe_video(filepath: str) -> dict[str, Any] | None:
    """
    Probe a video file with ffprobe.

    Args:
        filepath: The absolute path to the video file.

    Returns:
        dict | None: The parsed ffprobe JSON, or None if the file could not be probed.

    Raises:
        IngestRetryLater: If ffprobe is not installed.
    """
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        filepath,
    ]
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, check=True, timeout=PROBE_TIMEOUT_SECONDS
        )
        probe_data: dict[str, Any] = json.loads(result.stdout)
        return probe_data
    except FileNotFoundError as e:
        raise IngestRetryLater("ffprobe is not installed") from e
    except subprocess.CalledProcessError as e:
        detail = (e.stderr or "").strip()[-MAX_ERROR_LENGTH:] or f"exit code {e.returncode}"
        logger.warning(f"MediaIngestService: ffprobe failed for {filepath}: {detail}")
        return None
    except subprocess.TimeoutExpired:
        logger.warning(f"MediaIngestService: ffprobe timed out for {filepath}")
        return None
    except json.JSONDecodeError as e:
        logger.warning(f"MediaIngestService: ffprobe returned invalid JSON for {filepath}: {e}")
        return None


class MediaIngestPlanner:
    """
    Decides whether an incoming video can be used as-is or must be transcoded.

    Playability is judged by the same ``PlaybackPolicy`` the GStreamer worker
    uses, so ingest and playback agree on the per-model hardware envelope.
    """

    def __init__(
        self,
        hardware_model: str,
        max_software_decode_resolution: str | None = None,
        max_resolution: str = "1920x1080",
    ) -> None:
        """
        Initialize the MediaIngestPlanner.

        Args:
            hardware_model: The ``/proc/device-tree/model`` string, or "" off-Pi.
            max_software_decode_resolution: The configured software decode ceiling.
            max_resolution: Upper bound for transcoded output, e.g. "1920x1080".
        """
        self._hardware_model = hardware_model
        self._max_software_decode_resolution = max_software_decode_resolution
        self._max_resolution = PlaybackPolicy.parse_resolution_limit(max_resolution)
        # Decoder elements are an OS-image property shared by the source and any
        # transcoded output, so ingest judges playability on the model envelope.
        self._policy = PlaybackPolicy(hardware_model, lambda _facts: True)

    def plan(self, filepath: str, probe_data: dict[str, Any] | None) -> IngestPlan:
        """
        Plan the handling of a probed video file.

        Args:
            filepath: The path of the incoming video.
            probe_data: The ffprobe JSON for the file, or None if probing failed.

        Returns:
            IngestPlan: Move as-is, transcode with a target, or reject.
        """
        if not probe_data:
            return IngestPlan(INGEST_ACTION_REJECT, "probe_failed")

        video_stream = next(
            (s for s in probe_data.get("streams", []) if s.get("codec_type") == "video"),
            None,
        )
        if video_stream is None:
            return IngestPlan(INGEST_ACTION_REJECT, "no_video_stream")

        facts = self._stream_facts(filepath, video_stream)
        pixel_format = str(video_stream.get("pix_fmt") or "")
        is_hdr = video_stream.get("color_transfer") in HDR_TRANSFERS
        is_high_bit_depth = "p10" in pixel_format or "p12" in pixel_format

        if is_hdr or is_high_bit_depth:
            reason = "hdr" if is_hdr else "high_bit_depth"
            return IngestPlan(
                INGEST_ACTION_TRANSCODE, reason, self._transcode_target(facts, tone_map=is_hdr)
            )

        decision = self._policy.select_playback_decision(
            f"file://{filepath}",
            "waylandsink",
            force_software_decoders=False,
            max_software_decode_resolution=self._max_software_decode_resolution,
            stream_facts=facts,
        )
        if decision.decision != "skip":
            return IngestPlan(INGEST_ACTION_MOVE, decision.decision)
        return IngestPlan(
            INGEST_ACTION_TRANSCODE,
            decision.fallback_reason or "unsupported",
            self._transcode_target(facts, tone_map=False),
        )

    def _stream_facts(self, filepath: str, video_stream: dict[str, Any]) -> VideoStreamFacts:
        """Map an ffprobe video stream onto the playback policy facts."""
        try:
            width = int(video_stream.get("width") or 0) or None
            height = int(video_stream.get("height") or 0) or None
        except (TypeError, ValueError):
            width = height = None

        framerate = None
        r_frame_rate = video_stream.get("r_frame_rate")
        if r_frame_rate and "/" in r_frame_rate:
            try:
                num, den = r_frame_rate.split("/")
                if int(den) > 0:
                    framerate = float(num) / float(den)
            except (TypeError, ValueError):
                framerate = None

        return VideoStreamFacts(
            caps=None,
            caps_string=None,
            codec=PlaybackPolicy.normalized_codec(video_stream.get("codec_name")),
            width=width,
            height=height,
            framerate=framerate,
            container=PlaybackPolicy.container_hint_from_uri(f"file://{filepath}"),
        )

    def _transcode_target(self, facts: VideoStreamFacts, tone_map: bool) -> TranscodeTarget:
        """Choose the output codec and size for this device."""
        model_family = PlaybackPolicy.raspberry_pi_model_family(self._hardware_model)
        limits = RPI_HARDWARE_DECODE_LIMITS.get(model_family or "", {})
        codec = "h265" if "h265" in limits else "h264"
        limit = limits.get(codec)

        if limit is not None:
            max_width, max_height, max_fps = limit.width, limit.height, limit.max_fps
        else:
            # No hardware decode on this host: stay inside the software ceiling.
            software_limit = self._policy.software_decode_limit(
                self._max_software_decode_resolution
            ) or PlaybackPolicy.parse_resolution_limit(DEFAULT_SOFTWARE_DECODE_LIMIT)
            assert software_limit is not None
            max_width, max_height, max_fps = software_limit.width, software_limit.height, None

        if self._max_resolution is not None:
            max_width = min(max_width, self._max_resolution.width)
            max_height = min(max_height, self._max_resolution.height)

        if max_fps is not None and (facts.framerate is None or facts.framerate <= max_fps):
            max_fps = None

        return TranscodeTarget(
            codec=codec,
            max_width=max_width,
            max_height=max_height,
            max_fps=max_fps,
            tone_map=tone_map,
        )


class MediaIngestService:
    """
    Background worker that moves or transcodes uploaded media into pic_dir.
    """

    def __init__(
        self,
        config_repository: IConfigRepository,
        thermal_sensor: IThermalSensor | None = None,
        hardware_model: str | None = None,
        probe: Callable[[str], dict[str, Any] | None] = probe_video,
        poll_interval: float = 2.0,
    ) -> None:
        """
        Initialize the MediaIngestService.

        Args:
            config_repository: The repository to fetch ingest configuration.
            thermal_sensor: Optional CPU temperature sensor used for back-off.
            hardware_model: The ``/proc/device-tree/model`` string. Read from the
                device tree when None; "" means no Raspberry Pi model.
            probe: Callable returning ffprobe JSON for a video path.
            poll_interval: Seconds between scans of the incoming directory.
        """
        self._config_repo = config_repository
        self._thermal_sensor = thermal_sensor
        self._hardware_model = (
            hardware_model if hardware_model is not None else self._read_hardware_model()
        )
        self._probe = probe
        self._poll_interval = poll_interval
        self._thread: threading.Thread | None = None
        self._is_running = False
        self._lock = threading.Lock()
        self._jobs: dict[str, IngestJob] = {}
        self._last_sizes: dict[str, int] = {}
        self._attempts: dict[str, int] = {}
        # Files that failed and could not be moved aside, or whose source could
        # not be removed after publishing; skipped while they stay in place.
        self._abandoned: set[str] = set()
        # Files waiting for a missing tool, with the time to try them again.
        self._deferred: dict[str, float] = {}
        self._retry_messages: dict[str, str] = {}
        self._next_partial_sweep = 0.0
        # Video decode and display share CPU cores and memory bandwidth with
        # ffmpeg, so transcodes are held while a video is on screen and playing.
        self._showing_video = False
        self._playback_paused = False
        self._video_active = threading.Event()

    def on_current_media_changed(self, event: CurrentMediaChangedEvent) -> None:
        """Track whether the frame is now showing a video."""
        display_item = event.media_item
        primary = getattr(display_item, "primary", None)
        media_type = getattr(primary, "media_type", None)
        with self._lock:
            self._showing_video = media_type == MediaType.VIDEO
            self._update_video_active()

    def on_state_changed(self, event: StateEvent) -> None:
        """Track whether playback is paused; a paused video does not need the CPU."""
        if event.state == State.PAUSED:
            paused = True
        elif event.state in (State.PLAYING, State.TRANSITIONING, State.PREPARING_VIDEO):
            paused = False
        else:
            return
        with self._lock:
            self._playback_paused = paused
            self._update_video_active()

    def _update_video_active(self) -> None:
        """Set the video hold from the tracked media and playback state. Caller holds the lock."""
        if self._showing_video and not self._playback_paused:
            self._video_active.set()
        else:
            self._video_active.clear()

    @staticmethod
    def _read_hardware_model() -> str:
        try:
            with open("/proc/device-tree/model", "rb") as model_file:
                return model_file.read().decode(errors="ignore").strip("\x00\n ")
        except OSError:
            return ""

    def start(self) -> None:
        """Start the background worker thread."""
        if self._is_running:
            return

        self._is_running = True
        self._thread = threading.Thread(
            target=self._worker_loop, daemon=True, name="MediaIngestService"
        )
        self._thread.start()
        logger.info("MediaIngestService started.")

    def stop(self) -> None:
        """Stop the background worker thread."""
        if not self._is_running:
            return

        self._is_running = False
        if self._thread:
            # Allow a running ffmpeg time to exit before giving up on the thread.
            self._thread.join(timeout=FFMPEG_STOP_TIMEOUT_SECONDS + 5.0)
        logger.info("MediaIngestService stopped.")

    def is_enabled(self) -> bool:
        """
        Check whether media ingest is enabled in the configuration.

        Returns:
            bool: True if ``model.ingest_enabled`` is set.
        """
        return self._config_repo.get_app_config_bool("model.ingest_enabled", False)

    def is_upload_auth_required(self) -> bool:
        """
        Check whether uploads require the web UI password.

        Returns:
            bool: True if ``model.ingest_upload_auth`` is set.
        """
        return self._config_repo.get_app_config_bool("model.ingest_upload_auth", False)

    def reserve_upload_path(self, filename: str) -> str:
        """
        Reserve a hidden staging path in the incoming directory for an upload.

        The staging file is ignored by the scanner until ``complete_upload``
        renames it, so a partially received upload is never processed.

        Args:
            filename: The client-supplied filename.

        Returns:
            str: The staging path to write the upload to.

        Raises:
            ValueError: If the filename is empty, hidden, a staging name, too
                long, or contains control characters.
        """
        name = os.path.basename(filename.replace("\\", "/")).strip()
        if (
            not name
            or name.startswith(".")
            or name.endswith(PARTIAL_SUFFIX)
            or any(ord(char) < 32 or ord(char) == 127 for char in name)
            or len(name.encode("utf-8", errors="surrogateescape")) > MAX_UPLOAD_NAME_BYTES
        ):
            raise ValueError(f"Invalid upload filename {filename!r}")

        incoming_dir = self._incoming_dir()
        os.makedirs(incoming_dir, exist_ok=True)
        return os.path.join(incoming_dir, f".{uuid.uuid4().hex}.{name}{PARTIAL_SUFFIX}")

    def complete_upload(self, staging_path: str) -> str:
        """
        Publish a finished upload into the incoming directory.

        Args:
            staging_path: A path returned by ``reserve_upload_path``.

        Returns:
            str: The final path in the incoming directory.
        """
        directory, staging_name = os.path.split(staging_path)
        # Strip the leading "." + uuid + "." and the trailing ".part".
        name = staging_name.split(".", 2)[2][: -len(PARTIAL_SUFFIX)]
        final_path = self._unique_path(directory, name)
        os.replace(staging_path, final_path)
        self._set_job(os.path.basename(final_path), INGEST_STATE_QUEUED)
        logger.info(f"MediaIngestService: Received upload {os.path.basename(final_path)}")
        return final_path

    def get_jobs(self) -> list[IngestJob]:
        """
        Return a snapshot of known ingest jobs.

        Returns:
            list[IngestJob]: Copies of the tracked jobs, oldest first.
        """
        with self._lock:
            return [IngestJob(**vars(job)) for job in self._jobs.values()]

    def _config_str(self, key: str, default: str) -> str:
        return str(self._config_repo.get_app_config(key, default))

    def _config_float(self, key: str, default: float) -> float:
        try:
            return float(self._config_repo.get_app_config(key, default))
        except (TypeError, ValueError):
            return default

    def _incoming_dir(self) -> str:
        return os.path.expanduser(self._config_str("model.ingest_dir", "~/.picframe/incoming"))

    def _failed_dir(self) -> str:
        return os.path.expanduser(
            self._config_str("model.ingest_failed_dir", "~/.picframe/ingest-failed")
        )

    def _destination_dir(self) -> str:
        pic_dir = os.path.expanduser(self._config_str("model.pic_dir", "~/Pictures"))
        subdir = self._config_str("model.ingest_subdir", "uploads").strip("/")
        return os.path.join(pic_dir, subdir) if subdir else pic_dir

    def _extensions(self, key: str, default: list[str]) -> set[str]:
        values = self._config_repo.get_app_config(key, default)
        if not isinstance(values, list):
            values = default
        return {str(ext).lower() for ext in values}

    def _set_job(
        self, filename: str, state: str, message: str = "", output: str | None = None
    ) -> None:
        with self._lock:
            self._jobs[filename] = IngestJob(filename, state, message, output)

    def _worker_loop(self) -> None:
        """The main loop for the background worker thread."""
        while self._is_running:
            try:
                if not self._config_repo.get_app_config_bool("model.ingest_enabled", False):
                    time.sleep(self._poll_interval)
                    continue

                if time.monotonic() >= self._next_partial_sweep:
                    self._remove_stale_partials()
                    self._next_partial_sweep = time.monotonic() + STALE_PARTIAL_SECONDS

                ready = self._scan_incoming()
                if not ready:
                    time.sleep(self._poll_interval)
                    continue

                self._process_next(ready[0])

            except Exception as e:
                logger.error(f"MediaIngestService error: {e}", exc_info=True)
                # Sleep briefly on error to prevent tight loop
                time.sleep(ERROR_BACKOFF_SECONDS)

    def _process_next(self, path: str) -> None:
        """
        Process one incoming file, retrying or setting it aside on errors.

        Unexpected errors (a full disk, a permission problem) are retried a few
        times and then the file is moved to the failed directory, so one bad
        file cannot block the queue or be retried forever. A missing tool is
        not the file's fault, so the file stays queued and is set aside for a
        while so other files keep moving.
        """
        filename = os.path.basename(path)
        try:
            self._process_file(path)
        except IngestRetryLater as e:
            message = str(e)
            if self._retry_messages.get(path) != message:
                logger.warning(f"MediaIngestService: Cannot process {filename} yet: {message}")
                self._retry_messages[path] = message
            self._deferred[path] = time.monotonic() + RETRY_LATER_SECONDS
            self._set_job(filename, INGEST_STATE_QUEUED, message)
            return
        except Exception as e:
            attempts = self._attempts.get(path, 0) + 1
            if attempts < MAX_ATTEMPTS:
                self._attempts[path] = attempts
                logger.warning(
                    f"MediaIngestService: {filename} failed (attempt {attempts} of "
                    f"{MAX_ATTEMPTS}): {e}"
                )
                self._set_job(filename, INGEST_STATE_QUEUED, f"Retrying after error: {e}")
                self._sleep_while_running(ERROR_BACKOFF_SECONDS)
                return
            self._attempts.pop(path, None)
            logger.error(f"MediaIngestService: Giving up on {filename}: {e}", exc_info=True)
            try:
                self._fail(path, f"Could not be processed: {e}")
            except Exception as move_error:
                logger.error(f"MediaIngestService: Could not move {filename} aside: {move_error}")
                self._abandoned.add(path)
                self._set_job(filename, INGEST_STATE_FAILED, f"Could not be processed: {e}")
            return
        self._attempts.pop(path, None)
        self._retry_messages.pop(path, None)

    def _sleep_while_running(self, seconds: float) -> None:
        """Sleep for up to seconds, returning early when the service stops."""
        for _ in range(max(1, round(seconds / 0.5))):
            if not self._is_running:
                return
            time.sleep(0.5)

    def _remove_stale_partials(self) -> None:
        """
        Delete partial files left behind by an interrupted upload or job.

        Partial files in the destination directory are only written by this
        worker, which has not started a job yet, so they are all stale. Partial
        files in the incoming directory may belong to an upload in progress and
        are only removed once they are old.
        """
        now = time.time()
        for directory, min_age in (
            (self._destination_dir(), 0.0),
            (self._incoming_dir(), STALE_PARTIAL_SECONDS),
        ):
            try:
                entries = list(os.scandir(directory))
            except FileNotFoundError:
                continue
            except OSError as e:
                logger.warning(f"MediaIngestService: Could not scan {directory}: {e}")
                continue
            for entry in entries:
                if not (entry.name.startswith(".") and entry.name.endswith(PARTIAL_SUFFIX)):
                    continue
                try:
                    if not entry.is_file() or now - entry.stat().st_mtime < min_age:
                        continue
                    os.remove(entry.path)
                    logger.info(f"MediaIngestService: Removed stale partial file {entry.path}")
                except OSError as e:
                    logger.warning(f"MediaIngestService: Could not remove {entry.path}: {e}")

    def _scan_incoming(self) -> list[str]:
        """
        Find incoming files that have finished uploading.

        A file is considered complete once its size is unchanged between two
        consecutive scans. Hidden files and in-progress ``.part`` files are ignored.

        Photos come before videos, each oldest first. A video can need a
        transcode that takes many minutes and is held while the CPU is hot or a
        video is playing; a photo is filed in a moment, so it should never wait
        behind one.

        Returns:
            list[str]: Absolute paths of stable files, photos first, then the
                rest, each group oldest first.
        """
        incoming_dir = self._incoming_dir()
        os.makedirs(incoming_dir, exist_ok=True)

        image_extensions = self._extensions("model.image_extensions", DEFAULT_IMAGE_EXTENSIONS)
        now = time.monotonic()
        sizes: dict[str, int] = {}
        candidates: list[tuple[bool, float, str]] = []
        for entry in os.scandir(incoming_dir):
            if not entry.is_file() or entry.name.startswith("."):
                continue
            if entry.name.endswith(PARTIAL_SUFFIX):
                continue
            if entry.path in self._abandoned or self._deferred.get(entry.path, 0.0) > now:
                # Skipped for now, but still present: keep its per-file state.
                sizes[entry.path] = -1
                continue
            stat = entry.stat()
            sizes[entry.path] = stat.st_size
            if self._last_sizes.get(entry.path) == stat.st_size:
                is_photo = os.path.splitext(entry.name)[1].lower() in image_extensions
                candidates.append((not is_photo, stat.st_mtime, entry.path))
            else:
                with self._lock:
                    job = self._jobs.get(entry.name)
                if job is None or job.state in (INGEST_STATE_DONE, INGEST_STATE_FAILED):
                    self._set_job(entry.name, INGEST_STATE_QUEUED)

        self._last_sizes = {path: size for path, size in sizes.items() if size >= 0}
        # Forget per-file state for files that are gone, so a later upload that
        # reuses a name starts fresh.
        for state in (self._attempts, self._deferred, self._retry_messages):
            for path in [path for path in state if path not in sizes]:
                del state[path]
        self._abandoned &= set(sizes)
        return [path for _, _, path in sorted(candidates)]

    def _process_file(self, path: str) -> None:
        """Move, transcode, or reject a single incoming file."""
        filename = os.path.basename(path)
        extension = os.path.splitext(filename)[1].lower()
        image_extensions = self._extensions("model.image_extensions", DEFAULT_IMAGE_EXTENSIONS)
        video_extensions = self._extensions("model.video_extensions", DEFAULT_VIDEO_EXTENSIONS)

        self._set_job(filename, INGEST_STATE_PROCESSING)
        self._last_sizes.pop(path, None)

        if extension in image_extensions:
            output = self._publish(path, filename)
            self._set_job(filename, INGEST_STATE_DONE, output=output)
            logger.info(f"MediaIngestService: Moved {filename} to {output}")
            return

        if extension not in video_extensions:
            self._fail(path, f"Unsupported file type '{extension or filename}'.")
            return

        plan = MediaIngestPlanner(
            self._hardware_model,
            max_software_decode_resolution=self._config_str(
                "viewer.max_software_decode_resolution", DEFAULT_SOFTWARE_DECODE_LIMIT
            ),
            max_resolution=self._config_str("model.ingest_max_resolution", "1920x1080"),
        ).plan(path, self._probe(path))

        if plan.action == INGEST_ACTION_REJECT:
            self._fail(path, f"Not a playable video ({plan.reason}).")
            return

        if plan.action == INGEST_ACTION_MOVE:
            output = self._publish(path, filename)
            self._set_job(filename, INGEST_STATE_DONE, output=output)
            logger.info(f"MediaIngestService: Moved {filename} to {output} ({plan.reason})")
            return

        assert plan.target is not None
        logger.info(
            f"MediaIngestService: Transcoding {filename} to {plan.target.codec} "
            f"({plan.reason}, max {plan.target.max_width}x{plan.target.max_height})"
        )
        self._transcode(path, filename, plan.target)

    def _transcode(self, path: str, filename: str, target: TranscodeTarget) -> None:
        """Transcode a video into the destination directory."""
        destination_dir = self._destination_dir()
        os.makedirs(destination_dir, exist_ok=True)
        output_name = os.path.splitext(filename)[0] + ".mp4"
        partial_path = os.path.join(destination_dir, f".{output_name}{PARTIAL_SUFFIX}")

        self._wait_for_cool_cpu(filename)
        self._wait_for_video_to_stop(filename)
        if not self._is_running:
            return

        command = build_ffmpeg_command(path, partial_path, target)
        try:
            succeeded, error = self._run_ffmpeg(command, filename)
        except Exception:
            self._remove_quietly(partial_path)
            raise
        if not succeeded:
            self._remove_quietly(partial_path)
            if self._is_running:
                self._fail(path, f"Transcode failed: {error}")
            return

        final_path = self._unique_path(destination_dir, output_name)
        os.replace(partial_path, final_path)
        self._remove_source(path)
        self._set_job(filename, INGEST_STATE_DONE, output=final_path)
        logger.info(f"MediaIngestService: Transcoded {filename} to {final_path}")

    def _run_ffmpeg(self, command: list[str], filename: str) -> tuple[bool, str]:
        """
        Run ffmpeg at low priority, pausing it while the CPU is too hot or a
        video is playing.

        Returns:
            tuple[bool, str]: Whether ffmpeg succeeded, and its error output if not.

        Raises:
            IngestRetryLater: If ffmpeg is not installed.
            RuntimeError: If ffmpeg was killed by a signal it was not sent here,
                          e.g. by the kernel when memory ran out.
        """
        pause_temperature = self._config_float("model.ingest_pause_temperature", 75.0)
        resume_temperature = self._config_float("model.ingest_resume_temperature", 65.0)
        # ffmpeg's error output goes to a file rather than a pipe: a pipe is only
        # drained after exit, and a full pipe would block ffmpeg forever.
        if shutil.which(command[0]) is None:
            raise IngestRetryLater("ffmpeg is not installed")
        # Start ffmpeg through nice so every thread it creates runs at the lower
        # priority; renicing after start would miss threads already created.
        nice = shutil.which("nice")
        if nice is not None:
            command = [nice, "-n", str(FFMPEG_NICENESS), *command]
        with tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as stderr_file:
            try:
                process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=stderr_file)
            except FileNotFoundError as e:
                raise IngestRetryLater("ffmpeg is not installed") from e

            paused = False
            too_hot = False
            try:
                while process.poll() is None:
                    if not self._is_running:
                        return False, "stopped"

                    temperature = self._read_temperature()
                    if not too_hot and temperature is not None and temperature >= pause_temperature:
                        too_hot = True
                    elif too_hot and (temperature is None or temperature <= resume_temperature):
                        too_hot = False
                    video_playing = self._video_active.is_set()

                    if not paused and (too_hot or video_playing):
                        process.send_signal(signal.SIGSTOP)
                        paused = True
                        if too_hot and temperature is not None:
                            reason = f"CPU at {temperature:.0f}C"
                        else:
                            reason = PAUSE_REASON_VIDEO
                        self._set_job(filename, INGEST_STATE_PAUSED, reason)
                        logger.info(f"MediaIngestService: Paused {filename}, {reason}")
                    elif paused and not too_hot and not video_playing:
                        process.send_signal(signal.SIGCONT)
                        paused = False
                        self._set_job(filename, INGEST_STATE_PROCESSING)
                        logger.info(f"MediaIngestService: Resumed {filename}")
                    time.sleep(1.0)
            finally:
                if process.poll() is None:
                    self._stop_process(process, paused)

            stderr_file.seek(0)
            error = stderr_file.read().strip()[-MAX_ERROR_LENGTH:]

        if process.returncode < 0:
            raise RuntimeError(f"ffmpeg was killed by signal {-process.returncode}")
        if process.returncode != 0:
            return False, error or f"exit code {process.returncode}"
        return True, ""

    @staticmethod
    def _stop_process(process: "subprocess.Popen[bytes]", paused: bool) -> None:
        """Stop ffmpeg, resuming it first if it was paused, and kill it if it hangs."""
        if paused:
            process.send_signal(signal.SIGCONT)
        process.terminate()
        try:
            process.wait(timeout=FFMPEG_STOP_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            logger.warning("MediaIngestService: ffmpeg did not stop, killing it")
            process.kill()
            process.wait()

    def _wait_for_video_to_stop(self, filename: str) -> None:
        """Block before starting a transcode while a video is playing."""
        if not self._video_active.is_set():
            return

        self._set_job(filename, INGEST_STATE_PAUSED, PAUSE_REASON_VIDEO)
        logger.info(f"MediaIngestService: Video playing, waiting before {filename}")
        while self._is_running and self._video_active.is_set():
            time.sleep(1.0)
        self._set_job(filename, INGEST_STATE_PROCESSING)

    def _wait_for_cool_cpu(self, filename: str) -> None:
        """Block before starting a job while the CPU is above the pause threshold."""
        pause_temperature = self._config_float("model.ingest_pause_temperature", 75.0)
        resume_temperature = self._config_float("model.ingest_resume_temperature", 65.0)
        temperature = self._read_temperature()
        if temperature is None or temperature < pause_temperature:
            return

        self._set_job(filename, INGEST_STATE_PAUSED, f"CPU at {temperature:.0f}C")
        logger.info(
            f"MediaIngestService: CPU at {temperature:.1f}C, waiting to cool before {filename}"
        )
        while self._is_running:
            time.sleep(self._poll_interval)
            temperature = self._read_temperature()
            if temperature is None or temperature <= resume_temperature:
                break
        self._set_job(filename, INGEST_STATE_PROCESSING)

    def _read_temperature(self) -> float | None:
        if self._thermal_sensor is None:
            return None
        return self._thermal_sensor.read_celsius()

    def _publish(self, path: str, filename: str) -> str:
        """
        Move a file into the destination directory without exposing a partial copy.

        Within one filesystem the file is renamed into place. Across filesystems
        it is copied to a hidden partial file first, and the source is only
        removed once the copy is in place, so an interruption never loses it.

        Returns:
            str: The final path of the published file.
        """
        destination_dir = self._destination_dir()
        os.makedirs(destination_dir, exist_ok=True)
        try:
            final_path = self._unique_path(destination_dir, filename)
            os.rename(path, final_path)
            return final_path
        except OSError as e:
            if e.errno != errno.EXDEV:
                raise

        partial_path = os.path.join(destination_dir, f".{filename}{PARTIAL_SUFFIX}")
        try:
            shutil.copy2(path, partial_path)
            final_path = self._unique_path(destination_dir, filename)
            os.replace(partial_path, final_path)
        except Exception:
            self._remove_quietly(partial_path)
            raise
        self._remove_source(path)
        return final_path

    def _remove_source(self, path: str) -> None:
        """
        Remove an incoming file once its output is in the library.

        Failing here must not fail the job: the output already exists, and a
        retry would publish a second copy. The file is skipped instead.
        """
        try:
            os.remove(path)
        except OSError as e:
            logger.error(
                f"MediaIngestService: Published {os.path.basename(path)} but could not "
                f"remove it from the incoming directory: {e}"
            )
            self._abandoned.add(path)

    @staticmethod
    def _remove_quietly(path: str) -> None:
        """Delete a file if it exists, logging rather than raising on failure."""
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        except OSError as e:
            logger.warning(f"MediaIngestService: Could not remove {path}: {e}")

    def _fail(self, path: str, message: str) -> None:
        """Move a file to the failed directory and record why."""
        filename = os.path.basename(path)
        failed_dir = self._failed_dir()
        os.makedirs(failed_dir, exist_ok=True)
        if os.path.exists(path):
            shutil.move(path, self._unique_path(failed_dir, filename))
        self._set_job(filename, INGEST_STATE_FAILED, message)
        logger.warning(f"MediaIngestService: {filename} failed: {message}")

    @staticmethod
    def _unique_path(directory: str, filename: str) -> str:
        """Return a path in directory that does not overwrite an existing file."""
        stem, extension = os.path.splitext(filename)
        candidate = os.path.join(directory, filename)
        counter = 1
        while os.path.exists(candidate):
            candidate = os.path.join(directory, f"{stem}-{counter}{extension}")
            counter += 1
        return candidate
