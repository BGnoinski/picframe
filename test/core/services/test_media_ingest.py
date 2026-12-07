import errno
import json
import os
import signal
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from picframe.core.events.dto import CurrentMediaChangedEvent, State, StateEvent
from picframe.core.models.media import DisplayItem, MediaItem, MediaType
from picframe.core.renderers.gst_playback_policy import PlaybackPolicy, VideoStreamFacts
from picframe.core.services.media_ingest import (
    INGEST_ACTION_MOVE,
    INGEST_ACTION_REJECT,
    INGEST_ACTION_TRANSCODE,
    INGEST_STATE_DONE,
    INGEST_STATE_FAILED,
    INGEST_STATE_PAUSED,
    INGEST_STATE_QUEUED,
    MAX_ATTEMPTS,
    PAUSE_REASON_VIDEO,
    STALE_PARTIAL_SECONDS,
    IngestRetryLater,
    MediaIngestPlanner,
    MediaIngestService,
    probe_video,
)
from picframe.core.utils.video_transcoder import TranscodeTarget

PI5 = "Raspberry Pi 5 Model B Rev 1.0"
PI4 = "Raspberry Pi 4 Model B Rev 1.2"
PI3 = "Raspberry Pi 3 Model B Plus Rev 1.3"
ZERO2 = "Raspberry Pi Zero 2 W Rev 1.0"


def video_probe(
    codec: str = "hevc",
    width: int = 1920,
    height: int = 1080,
    fps: str = "30/1",
    pix_fmt: str = "yuv420p",
    transfer: str | None = None,
) -> dict[str, Any]:
    stream: dict[str, Any] = {
        "codec_type": "video",
        "codec_name": codec,
        "width": width,
        "height": height,
        "r_frame_rate": fps,
        "pix_fmt": pix_fmt,
    }
    if transfer is not None:
        stream["color_transfer"] = transfer
    return {"streams": [stream, {"codec_type": "audio", "codec_name": "aac"}], "format": {}}


class SequenceThermalSensor:
    def __init__(self, readings: list[float | None]) -> None:
        self._readings = list(readings)

    def read_celsius(self) -> float | None:
        if len(self._readings) > 1:
            return self._readings.pop(0)
        return self._readings[0]


@pytest.fixture
def ingest_dirs(tmp_path: Path) -> dict[str, Path]:
    dirs = {
        "incoming": tmp_path / "incoming",
        "pictures": tmp_path / "Pictures",
        "failed": tmp_path / "failed",
    }
    dirs["incoming"].mkdir()
    return dirs


@pytest.fixture
def mock_config_repo(ingest_dirs: dict[str, Path]) -> MagicMock:
    repo = MagicMock()
    repo.get_app_config_bool.return_value = True
    values = {
        "model.ingest_dir": str(ingest_dirs["incoming"]),
        "model.ingest_failed_dir": str(ingest_dirs["failed"]),
        "model.ingest_subdir": "uploads",
        "model.ingest_max_resolution": "1920x1080",
        "model.ingest_pause_temperature": 75.0,
        "model.ingest_resume_temperature": 65.0,
        "model.pic_dir": str(ingest_dirs["pictures"]),
        "viewer.max_software_decode_resolution": "1280x720",
    }
    repo.get_app_config.side_effect = lambda key, default=None: values.get(key, default)
    return repo


def make_service(
    config_repo: MagicMock,
    probe_data: dict[str, Any] | None = None,
    hardware_model: str = PI5,
    thermal_sensor: Any = None,
) -> MediaIngestService:
    service = MediaIngestService(
        config_repo,
        thermal_sensor=thermal_sensor,
        hardware_model=hardware_model,
        probe=lambda _path: probe_data,
        poll_interval=0.0,
    )
    service._is_running = True
    return service


@pytest.fixture(autouse=True)
def tools_installed() -> Iterator[MagicMock]:
    with patch(
        "picframe.core.services.media_ingest.shutil.which",
        side_effect=lambda name: f"/usr/bin/{name}",
    ) as mock_which:
        yield mock_which


def ffmpeg_popen(process: MagicMock, stderr_text: str = "") -> Any:
    """Return a Popen stand-in that writes stderr_text to the stderr file."""

    def fake_popen(command: list[str], stdout: Any, stderr: Any) -> MagicMock:
        stderr.write(stderr_text)
        stderr.flush()
        return process

    return fake_popen


# --- Planner -----------------------------------------------------------------


def test_planner_moves_hevc_8bit_on_pi5() -> None:
    plan = MediaIngestPlanner(PI5, "1280x720").plan("/in/clip.mp4", video_probe())

    assert plan.action == INGEST_ACTION_MOVE
    assert plan.reason == "hardware_playbin"


def test_planner_transcodes_1080p_h264_on_pi5_to_hevc() -> None:
    plan = MediaIngestPlanner(PI5, "1280x720").plan("/in/clip.mp4", video_probe(codec="h264"))

    assert plan.action == INGEST_ACTION_TRANSCODE
    assert plan.reason == "hardware_unsupported_for_model"
    assert plan.target == TranscodeTarget(codec="h265", max_width=1920, max_height=1080)


def test_planner_moves_small_h264_within_software_limit_on_pi5() -> None:
    probe = video_probe(codec="h264", width=640, height=360)

    plan = MediaIngestPlanner(PI5, "1280x720").plan("/in/clip.mp4", probe)

    assert plan.action == INGEST_ACTION_MOVE
    assert plan.reason == "software_fallback"


def test_planner_tone_maps_iphone_hlg_main10() -> None:
    probe = video_probe(pix_fmt="yuv420p10le", transfer="arib-std-b67")

    plan = MediaIngestPlanner(PI5, "1280x720").plan("/in/IMG_0001.MOV", probe)

    assert plan.action == INGEST_ACTION_TRANSCODE
    assert plan.reason == "hdr"
    assert plan.target is not None
    assert plan.target.tone_map is True


def test_planner_transcodes_10bit_sdr_without_tone_map() -> None:
    plan = MediaIngestPlanner(PI4, "1280x720").plan(
        "/in/clip.mkv", video_probe(pix_fmt="yuv420p10le")
    )

    assert plan.action == INGEST_ACTION_TRANSCODE
    assert plan.reason == "high_bit_depth"
    assert plan.target is not None
    assert plan.target.tone_map is False


def test_planner_transcodes_pi4_quicktime_60fps_hevc() -> None:
    probe = video_probe(fps="60/1")

    plan = MediaIngestPlanner(PI4, "1280x720").plan("/in/clip.mov", probe)

    assert plan.action == INGEST_ACTION_TRANSCODE
    assert plan.reason == "hardware_quicktime_framerate_unsupported"
    assert plan.target == TranscodeTarget(codec="h265", max_width=1920, max_height=1080)


def test_planner_limits_framerate_for_pi3_h264() -> None:
    probe = video_probe(codec="h264", fps="60/1")

    plan = MediaIngestPlanner(PI3, "1280x720").plan("/in/clip.mp4", probe)

    assert plan.action == INGEST_ACTION_TRANSCODE
    assert plan.reason == "hardware_framerate_exceeded"
    assert plan.target == TranscodeTarget(
        codec="h264", max_width=1920, max_height=1080, max_fps=30.0
    )


def test_planner_converts_hevc_to_h264_on_pi3() -> None:
    probe = video_probe(width=3840, height=2160)

    plan = MediaIngestPlanner(PI3, "1280x720").plan("/in/clip.mp4", probe)

    assert plan.action == INGEST_ACTION_TRANSCODE
    assert plan.target == TranscodeTarget(codec="h264", max_width=1920, max_height=1080)


def test_planner_stays_inside_software_limit_off_pi() -> None:
    plan = MediaIngestPlanner("", "1280x720").plan("/in/clip.mp4", video_probe(codec="h264"))

    assert plan.action == INGEST_ACTION_TRANSCODE
    assert plan.target == TranscodeTarget(codec="h264", max_width=1280, max_height=720)


def test_planner_caps_output_at_configured_max_resolution() -> None:
    probe = video_probe(codec="h264", width=3840, height=2160)

    plan = MediaIngestPlanner(PI5, "1280x720", max_resolution="1280x720").plan(
        "/in/clip.mp4", probe
    )

    assert plan.target == TranscodeTarget(codec="h265", max_width=1280, max_height=720)


def test_planner_rejects_unprobeable_and_streamless_files() -> None:
    planner = MediaIngestPlanner(PI5, "1280x720")

    assert planner.plan("/in/a.mp4", None).action == INGEST_ACTION_REJECT
    no_video = {"streams": [{"codec_type": "audio"}], "format": {}}
    assert planner.plan("/in/a.mp4", no_video).reason == "no_video_stream"


@pytest.mark.parametrize("model", [PI5, PI4, PI3, ZERO2, ""])
@pytest.mark.parametrize(
    "probe",
    [
        video_probe(codec="h264", width=3840, height=2160, fps="60/1"),
        video_probe(width=3840, height=2160, fps="60/1", pix_fmt="yuv420p10le"),
        video_probe(codec="vp9", width=2560, height=1440),
    ],
)
def test_planned_transcode_output_is_playable_on_same_model(
    model: str, probe: dict[str, Any]
) -> None:
    plan = MediaIngestPlanner(model, "1280x720").plan("/in/clip.mkv", probe)
    assert plan.action == INGEST_ACTION_TRANSCODE
    assert plan.target is not None

    num, den = probe["streams"][0]["r_frame_rate"].split("/")
    output_facts = VideoStreamFacts(
        caps=None,
        caps_string=None,
        codec=plan.target.codec,
        width=plan.target.max_width,
        height=plan.target.max_height,
        framerate=plan.target.max_fps or float(num) / float(den),
        container="mp4",
    )
    decision = PlaybackPolicy(model, lambda _facts: True).select_playback_decision(
        "file:///out/clip.mp4",
        "waylandsink",
        force_software_decoders=False,
        max_software_decode_resolution="1280x720",
        stream_facts=output_facts,
    )

    assert decision.decision != "skip"


# --- Service -----------------------------------------------------------------


def test_scan_waits_until_file_size_is_stable(
    mock_config_repo: MagicMock, ingest_dirs: dict[str, Path]
) -> None:
    service = make_service(mock_config_repo)
    (ingest_dirs["incoming"] / "photo.jpg").write_bytes(b"jpeg")

    assert service._scan_incoming() == []
    assert service.get_jobs()[0].state == INGEST_STATE_QUEUED
    assert service._scan_incoming() == [str(ingest_dirs["incoming"] / "photo.jpg")]


def test_scan_ignores_hidden_and_partial_files(
    mock_config_repo: MagicMock, ingest_dirs: dict[str, Path]
) -> None:
    service = make_service(mock_config_repo)
    (ingest_dirs["incoming"] / ".hidden.jpg").write_bytes(b"x")
    (ingest_dirs["incoming"] / "upload.jpg.part").write_bytes(b"x")

    service._scan_incoming()

    assert service._scan_incoming() == []
    assert service.get_jobs() == []


def test_process_moves_image_into_uploads(
    mock_config_repo: MagicMock, ingest_dirs: dict[str, Path]
) -> None:
    service = make_service(mock_config_repo)
    source = ingest_dirs["incoming"] / "IMG_0001.HEIC"
    source.write_bytes(b"heic")

    service._process_file(str(source))

    published = ingest_dirs["pictures"] / "uploads" / "IMG_0001.HEIC"
    assert published.read_bytes() == b"heic"
    assert not source.exists()
    job = service.get_jobs()[0]
    assert (job.state, job.output) == (INGEST_STATE_DONE, str(published))


def test_process_does_not_overwrite_existing_upload(
    mock_config_repo: MagicMock, ingest_dirs: dict[str, Path]
) -> None:
    service = make_service(mock_config_repo)
    uploads = ingest_dirs["pictures"] / "uploads"
    uploads.mkdir(parents=True)
    (uploads / "photo.jpg").write_bytes(b"old")
    source = ingest_dirs["incoming"] / "photo.jpg"
    source.write_bytes(b"new")

    service._process_file(str(source))

    assert (uploads / "photo.jpg").read_bytes() == b"old"
    assert (uploads / "photo-1.jpg").read_bytes() == b"new"


def test_process_rejects_unsupported_file_type(
    mock_config_repo: MagicMock, ingest_dirs: dict[str, Path]
) -> None:
    service = make_service(mock_config_repo)
    source = ingest_dirs["incoming"] / "notes.txt"
    source.write_text("hello")

    service._process_file(str(source))

    assert (ingest_dirs["failed"] / "notes.txt").exists()
    job = service.get_jobs()[0]
    assert job.state == INGEST_STATE_FAILED
    assert "Unsupported file type '.txt'" in job.message


def test_process_moves_playable_video(
    mock_config_repo: MagicMock, ingest_dirs: dict[str, Path]
) -> None:
    service = make_service(mock_config_repo, probe_data=video_probe())
    source = ingest_dirs["incoming"] / "clip.mp4"
    source.write_bytes(b"video")

    with patch.object(service, "_run_ffmpeg") as mock_run:
        service._process_file(str(source))

    mock_run.assert_not_called()
    assert (ingest_dirs["pictures"] / "uploads" / "clip.mp4").read_bytes() == b"video"


def test_process_transcodes_unplayable_video(
    mock_config_repo: MagicMock, ingest_dirs: dict[str, Path]
) -> None:
    service = make_service(mock_config_repo, probe_data=video_probe(codec="h264"))
    source = ingest_dirs["incoming"] / "IMG_0002.MOV"
    source.write_bytes(b"video")

    def fake_run(command: list[str], filename: str) -> tuple[bool, str]:
        Path(command[-1]).write_bytes(b"transcoded")
        return True, ""

    with patch.object(service, "_run_ffmpeg", side_effect=fake_run) as mock_run:
        service._process_file(str(source))

    command = mock_run.call_args.args[0]
    assert command[command.index("-c:v") + 1] == "libx265"
    published = ingest_dirs["pictures"] / "uploads" / "IMG_0002.mp4"
    assert published.read_bytes() == b"transcoded"
    assert not source.exists()
    assert os.listdir(ingest_dirs["pictures"] / "uploads") == ["IMG_0002.mp4"]
    assert service.get_jobs()[0].state == INGEST_STATE_DONE


def test_process_moves_failed_transcode_aside(
    mock_config_repo: MagicMock, ingest_dirs: dict[str, Path]
) -> None:
    service = make_service(mock_config_repo, probe_data=video_probe(codec="h264"))
    source = ingest_dirs["incoming"] / "broken.mp4"
    source.write_bytes(b"video")

    def fake_run(command: list[str], filename: str) -> tuple[bool, str]:
        Path(command[-1]).write_bytes(b"partial")
        return False, "Invalid data found when processing input"

    with patch.object(service, "_run_ffmpeg", side_effect=fake_run):
        service._process_file(str(source))

    assert (ingest_dirs["failed"] / "broken.mp4").exists()
    assert os.listdir(ingest_dirs["pictures"] / "uploads") == []
    job = service.get_jobs()[0]
    assert job.state == INGEST_STATE_FAILED
    assert "Invalid data found" in job.message


def test_process_rejects_video_without_stream(
    mock_config_repo: MagicMock, ingest_dirs: dict[str, Path]
) -> None:
    service = make_service(mock_config_repo, probe_data=None)
    source = ingest_dirs["incoming"] / "fake.mp4"
    source.write_bytes(b"not a video")

    service._process_file(str(source))

    assert (ingest_dirs["failed"] / "fake.mp4").exists()
    assert service.get_jobs()[0].message == "Not a playable video (probe_failed)."


@patch("picframe.core.services.media_ingest.time.sleep")
def test_wait_for_cool_cpu_blocks_until_resume_temperature(
    mock_sleep: MagicMock, mock_config_repo: MagicMock
) -> None:
    sensor = SequenceThermalSensor([80.0, 72.0, 66.0, 64.0])
    service = make_service(mock_config_repo, thermal_sensor=sensor)

    service._wait_for_cool_cpu("clip.mp4")

    assert mock_sleep.call_count == 3
    assert service.get_jobs()[0].state != INGEST_STATE_PAUSED


@patch("picframe.core.services.media_ingest.time.sleep")
def test_wait_for_cool_cpu_returns_without_sensor(
    mock_sleep: MagicMock, mock_config_repo: MagicMock
) -> None:
    service = make_service(mock_config_repo, thermal_sensor=None)

    service._wait_for_cool_cpu("clip.mp4")

    mock_sleep.assert_not_called()


@patch("picframe.core.services.media_ingest.time.sleep")
@patch("picframe.core.services.media_ingest.subprocess.Popen")
def test_run_ffmpeg_pauses_while_hot_and_resumes_when_cool(
    mock_popen: MagicMock, mock_sleep: MagicMock, mock_config_repo: MagicMock
) -> None:
    process = MagicMock()
    process.poll.side_effect = [None, None, None, 0, 0]
    process.returncode = 0
    mock_popen.side_effect = ffmpeg_popen(process)
    sensor = SequenceThermalSensor([70.0, 78.0, 64.0])
    service = make_service(mock_config_repo, thermal_sensor=sensor)

    succeeded, error = service._run_ffmpeg(["ffmpeg"], "clip.mp4")

    assert (succeeded, error) == (True, "")
    assert [call.args[0] for call in process.send_signal.call_args_list] == [
        signal.SIGSTOP,
        signal.SIGCONT,
    ]


@patch("picframe.core.services.media_ingest.time.sleep")
@patch("picframe.core.services.media_ingest.subprocess.Popen")
def test_run_ffmpeg_reports_stderr_on_failure(
    mock_popen: MagicMock, mock_sleep: MagicMock, mock_config_repo: MagicMock
) -> None:
    process = MagicMock()
    process.poll.return_value = 1
    process.returncode = 1
    mock_popen.side_effect = ffmpeg_popen(process, "Unknown encoder 'libx265'\n")
    service = make_service(mock_config_repo)

    assert service._run_ffmpeg(["ffmpeg"], "clip.mp4") == (False, "Unknown encoder 'libx265'")


@patch("picframe.core.services.media_ingest.time.sleep")
@patch("picframe.core.services.media_ingest.subprocess.Popen")
def test_run_ffmpeg_keeps_only_the_end_of_long_errors(
    mock_popen: MagicMock, mock_sleep: MagicMock, mock_config_repo: MagicMock
) -> None:
    process = MagicMock()
    process.poll.return_value = 1
    process.returncode = 1
    # More than a pipe buffer of output; a pipe drained only after exit would block.
    mock_popen.side_effect = ffmpeg_popen(process, "decode error\n" * 10000 + "final error")
    service = make_service(mock_config_repo)

    succeeded, error = service._run_ffmpeg(["ffmpeg"], "clip.mp4")

    assert succeeded is False
    assert error.endswith("final error")
    assert len(error) <= 500


@patch("picframe.core.services.media_ingest.subprocess.Popen", side_effect=FileNotFoundError)
def test_run_ffmpeg_reports_missing_ffmpeg(
    mock_popen: MagicMock, mock_config_repo: MagicMock
) -> None:
    service = make_service(mock_config_repo)

    with pytest.raises(IngestRetryLater, match="ffmpeg is not installed"):
        service._run_ffmpeg(["ffmpeg"], "clip.mp4")


@patch("picframe.core.services.media_ingest.subprocess.Popen")
def test_run_ffmpeg_runs_under_nice(mock_popen: MagicMock, mock_config_repo: MagicMock) -> None:
    process = MagicMock(returncode=0)
    process.poll.return_value = 0
    mock_popen.side_effect = ffmpeg_popen(process)

    make_service(mock_config_repo)._run_ffmpeg(["ffmpeg", "-i", "in.mov"], "clip.mov")

    assert mock_popen.call_args.args[0] == [
        "/usr/bin/nice",
        "-n",
        "10",
        "ffmpeg",
        "-i",
        "in.mov",
    ]


def test_run_ffmpeg_asks_to_retry_when_ffmpeg_is_missing(
    mock_config_repo: MagicMock, tools_installed: MagicMock
) -> None:
    tools_installed.side_effect = lambda name: None if name == "ffmpeg" else f"/usr/bin/{name}"

    with pytest.raises(IngestRetryLater, match="ffmpeg is not installed"):
        make_service(mock_config_repo)._run_ffmpeg(["ffmpeg"], "clip.mov")


@patch("picframe.core.services.media_ingest.subprocess.Popen")
def test_run_ffmpeg_raises_when_killed_by_signal(
    mock_popen: MagicMock, mock_config_repo: MagicMock
) -> None:
    process = MagicMock(returncode=-9)
    process.poll.return_value = -9
    mock_popen.side_effect = ffmpeg_popen(process)

    with pytest.raises(RuntimeError, match="killed by signal 9"):
        make_service(mock_config_repo)._run_ffmpeg(["ffmpeg"], "clip.mp4")


@patch("picframe.core.services.media_ingest.time.sleep")
@patch("picframe.core.services.media_ingest.subprocess.Popen")
def test_run_ffmpeg_stops_paused_process_when_sensor_fails(
    mock_popen: MagicMock, mock_sleep: MagicMock, mock_config_repo: MagicMock
) -> None:
    process = MagicMock()
    process.poll.return_value = None
    mock_popen.side_effect = ffmpeg_popen(process)
    sensor = MagicMock()
    sensor.read_celsius.side_effect = [80.0, OSError("sensor gone")]
    service = make_service(mock_config_repo, thermal_sensor=sensor)

    with pytest.raises(OSError, match="sensor gone"):
        service._run_ffmpeg(["ffmpeg"], "clip.mp4")

    assert [call.args[0] for call in process.send_signal.call_args_list] == [
        signal.SIGSTOP,
        signal.SIGCONT,
    ]
    process.terminate.assert_called_once()


@patch("picframe.core.services.media_ingest.subprocess.Popen")
def test_run_ffmpeg_kills_process_that_ignores_terminate_on_stop(
    mock_popen: MagicMock, mock_config_repo: MagicMock
) -> None:
    process = MagicMock()
    process.poll.return_value = None
    process.wait.side_effect = [subprocess.TimeoutExpired("ffmpeg", 10), 0]
    mock_popen.side_effect = ffmpeg_popen(process)
    service = make_service(mock_config_repo)
    service._is_running = False

    assert service._run_ffmpeg(["ffmpeg"], "clip.mp4") == (False, "stopped")
    process.terminate.assert_called_once()
    process.kill.assert_called_once()


def test_transcode_removes_partial_output_when_ffmpeg_raises(
    mock_config_repo: MagicMock, ingest_dirs: dict[str, Path]
) -> None:
    service = make_service(mock_config_repo, probe_data=video_probe(codec="h264"))
    source = ingest_dirs["incoming"] / "clip.mov"
    source.write_bytes(b"video")

    def fake_run(command: list[str], filename: str) -> tuple[bool, str]:
        Path(command[-1]).write_bytes(b"partial")
        raise RuntimeError("ffmpeg was killed by signal 9")

    with patch.object(service, "_run_ffmpeg", side_effect=fake_run):
        with pytest.raises(RuntimeError):
            service._process_file(str(source))

    assert source.exists()
    assert os.listdir(ingest_dirs["pictures"] / "uploads") == []


# --- Probe -------------------------------------------------------------------


@patch("picframe.core.services.media_ingest.subprocess.run")
def test_probe_video_parses_json_with_timeout(mock_run: MagicMock) -> None:
    mock_run.return_value = MagicMock(stdout=json.dumps(video_probe()))

    assert probe_video("/in/clip.mp4") == video_probe()
    assert mock_run.call_args.args[0][-1] == "/in/clip.mp4"
    assert mock_run.call_args.kwargs["timeout"] > 0


@pytest.mark.parametrize(
    "error",
    [
        subprocess.CalledProcessError(1, "ffprobe", stderr="Invalid data found"),
        subprocess.TimeoutExpired("ffprobe", 120),
    ],
)
@patch("picframe.core.services.media_ingest.subprocess.run")
def test_probe_video_returns_none_for_unreadable_files(
    mock_run: MagicMock, error: Exception, caplog: Any
) -> None:
    mock_run.side_effect = error

    assert probe_video("/in/clip.mp4") is None
    assert "/in/clip.mp4" in caplog.text


@patch("picframe.core.services.media_ingest.subprocess.run")
def test_probe_video_returns_none_for_invalid_json(mock_run: MagicMock) -> None:
    mock_run.return_value = MagicMock(stdout="not json")

    assert probe_video("/in/clip.mp4") is None


@patch("picframe.core.services.media_ingest.subprocess.run", side_effect=FileNotFoundError)
def test_probe_video_asks_to_retry_when_ffprobe_is_missing(mock_run: MagicMock) -> None:
    with pytest.raises(IngestRetryLater, match="ffprobe is not installed"):
        probe_video("/in/clip.mp4")


# --- Worker error handling ---------------------------------------------------


@patch("picframe.core.services.media_ingest.time.sleep")
def test_process_next_retries_then_moves_file_aside(
    mock_sleep: MagicMock, mock_config_repo: MagicMock, ingest_dirs: dict[str, Path]
) -> None:
    service = make_service(mock_config_repo)
    source = ingest_dirs["incoming"] / "photo.jpg"
    source.write_bytes(b"jpg")

    with patch.object(service, "_publish", side_effect=OSError(errno.ENOSPC, "No space")):
        for attempt in range(1, MAX_ATTEMPTS):
            service._process_next(str(source))
            job = service.get_jobs()[0]
            assert job.state == INGEST_STATE_QUEUED
            assert "No space" in job.message
            assert source.exists()
        service._process_next(str(source))

    assert not source.exists()
    assert (ingest_dirs["failed"] / "photo.jpg").exists()
    job = service.get_jobs()[0]
    assert job.state == INGEST_STATE_FAILED
    assert job.message.startswith("Could not be processed")


@patch("picframe.core.services.media_ingest.time.sleep")
def test_process_next_skips_file_it_cannot_move_aside(
    mock_sleep: MagicMock, mock_config_repo: MagicMock, ingest_dirs: dict[str, Path]
) -> None:
    service = make_service(mock_config_repo)
    source = ingest_dirs["incoming"] / "photo.jpg"
    source.write_bytes(b"jpg")

    with (
        patch.object(service, "_publish", side_effect=PermissionError("read-only")),
        patch.object(service, "_fail", side_effect=PermissionError("read-only")),
    ):
        for _ in range(MAX_ATTEMPTS):
            service._process_next(str(source))

    assert service.get_jobs()[0].state == INGEST_STATE_FAILED
    service._scan_incoming()
    assert service._scan_incoming() == []


@patch("picframe.core.services.media_ingest.time.sleep")
def test_process_next_keeps_file_queued_while_ffprobe_is_missing(
    mock_sleep: MagicMock, mock_config_repo: MagicMock, ingest_dirs: dict[str, Path]
) -> None:
    service = make_service(mock_config_repo)
    service._probe = MagicMock(side_effect=IngestRetryLater("ffprobe is not installed"))
    source = ingest_dirs["incoming"] / "clip.mp4"
    source.write_bytes(b"video")

    for _ in range(MAX_ATTEMPTS + 1):
        service._process_next(str(source))

    assert source.exists()
    job = service.get_jobs()[0]
    assert (job.state, job.message) == (INGEST_STATE_QUEUED, "ffprobe is not installed")
    mock_sleep.assert_not_called()


def test_waiting_video_does_not_hold_up_other_files(
    mock_config_repo: MagicMock, ingest_dirs: dict[str, Path], caplog: Any
) -> None:
    service = make_service(mock_config_repo)
    service._probe = MagicMock(side_effect=IngestRetryLater("ffprobe is not installed"))
    video = ingest_dirs["incoming"] / "clip.mp4"
    video.write_bytes(b"video")
    os.utime(video, (1, 1))
    photo = ingest_dirs["incoming"] / "photo.jpg"
    photo.write_bytes(b"jpg")
    service._scan_incoming()

    assert service._scan_incoming()[-1] == str(video)
    service._process_next(str(video))
    service._process_next(str(video))
    service._scan_incoming()
    ready = service._scan_incoming()

    assert ready == [str(photo)]
    assert caplog.text.count("Cannot process clip.mp4 yet") == 1


def test_source_that_cannot_be_removed_is_not_published_twice(
    mock_config_repo: MagicMock, ingest_dirs: dict[str, Path]
) -> None:
    service = make_service(mock_config_repo)
    source = ingest_dirs["incoming"] / "photo.jpg"
    source.write_bytes(b"jpg")

    with (
        patch(
            "picframe.core.services.media_ingest.os.rename",
            side_effect=OSError(errno.EXDEV, "Invalid cross-device link"),
        ),
        patch(
            "picframe.core.services.media_ingest.os.remove",
            side_effect=PermissionError("read-only"),
        ),
    ):
        service._process_next(str(source))

    assert os.listdir(ingest_dirs["pictures"] / "uploads") == ["photo.jpg"]
    assert service.get_jobs()[0].state == INGEST_STATE_DONE
    service._scan_incoming()
    assert service._scan_incoming() == []


@patch("picframe.core.services.media_ingest.time.sleep")
def test_per_file_state_is_forgotten_when_the_file_is_gone(
    mock_sleep: MagicMock, mock_config_repo: MagicMock, ingest_dirs: dict[str, Path]
) -> None:
    service = make_service(mock_config_repo)
    source = ingest_dirs["incoming"] / "photo.jpg"
    source.write_bytes(b"jpg")
    with patch.object(service, "_publish", side_effect=OSError("busy")):
        service._process_next(str(source))
    assert service._attempts == {str(source): 1}

    source.unlink()
    service._scan_incoming()

    assert service._attempts == {}


@patch("picframe.core.services.media_ingest.time.sleep")
def test_process_next_resets_attempts_after_success(
    mock_sleep: MagicMock, mock_config_repo: MagicMock, ingest_dirs: dict[str, Path]
) -> None:
    service = make_service(mock_config_repo)
    source = ingest_dirs["incoming"] / "photo.jpg"
    source.write_bytes(b"jpg")

    with patch.object(service, "_publish", side_effect=OSError("busy")):
        service._process_next(str(source))
    assert service._attempts == {str(source): 1}

    service._process_next(str(source))

    assert service._attempts == {}
    assert service.get_jobs()[0].state == INGEST_STATE_DONE


# --- Publishing and cleanup --------------------------------------------------


def test_publish_across_filesystems_copies_then_removes_source(
    mock_config_repo: MagicMock, ingest_dirs: dict[str, Path]
) -> None:
    service = make_service(mock_config_repo)
    source = ingest_dirs["incoming"] / "photo.jpg"
    source.write_bytes(b"jpg")

    with patch(
        "picframe.core.services.media_ingest.os.rename",
        side_effect=OSError(errno.EXDEV, "Invalid cross-device link"),
    ):
        output = service._publish(str(source), "photo.jpg")

    assert Path(output).read_bytes() == b"jpg"
    assert not source.exists()
    assert os.listdir(ingest_dirs["pictures"] / "uploads") == ["photo.jpg"]


def test_publish_keeps_source_when_cross_filesystem_copy_fails(
    mock_config_repo: MagicMock, ingest_dirs: dict[str, Path]
) -> None:
    service = make_service(mock_config_repo)
    source = ingest_dirs["incoming"] / "photo.jpg"
    source.write_bytes(b"jpg")

    with (
        patch(
            "picframe.core.services.media_ingest.os.rename",
            side_effect=OSError(errno.EXDEV, "Invalid cross-device link"),
        ),
        patch(
            "picframe.core.services.media_ingest.shutil.copy2",
            side_effect=OSError(errno.ENOSPC, "No space"),
        ),
    ):
        with pytest.raises(OSError, match="No space"):
            service._publish(str(source), "photo.jpg")

    assert source.read_bytes() == b"jpg"
    assert os.listdir(ingest_dirs["pictures"] / "uploads") == []


def test_remove_stale_partials(mock_config_repo: MagicMock, ingest_dirs: dict[str, Path]) -> None:
    service = make_service(mock_config_repo)
    uploads = ingest_dirs["pictures"] / "uploads"
    uploads.mkdir(parents=True)
    destination_partial = uploads / ".clip.mp4.part"
    destination_partial.write_bytes(b"partial")
    kept_upload = uploads / "photo.jpg"
    kept_upload.write_bytes(b"jpg")
    recent_staging = ingest_dirs["incoming"] / ".abc.photo.jpg.part"
    recent_staging.write_bytes(b"uploading")
    old_staging = ingest_dirs["incoming"] / ".def.video.mp4.part"
    old_staging.write_bytes(b"abandoned")
    old_time = time.time() - STALE_PARTIAL_SECONDS - 60
    os.utime(old_staging, (old_time, old_time))

    service._remove_stale_partials()

    assert not destination_partial.exists()
    assert kept_upload.exists()
    assert recent_staging.exists()
    assert not old_staging.exists()


def test_get_jobs_returns_copies(mock_config_repo: MagicMock) -> None:
    service = make_service(mock_config_repo)
    service._set_job("a.jpg", INGEST_STATE_QUEUED)

    service.get_jobs()[0].state = INGEST_STATE_FAILED

    assert service.get_jobs()[0].state == INGEST_STATE_QUEUED


def test_media_ingest_service_start_stop(mock_config_repo: MagicMock) -> None:
    mock_config_repo.get_app_config_bool.return_value = False
    service = MediaIngestService(mock_config_repo, poll_interval=0.01)

    service.start()
    assert service._thread is not None
    assert service._thread.is_alive()

    service.stop()
    assert not service._is_running
    service._thread.join(timeout=1.0)
    assert not service._thread.is_alive()


def test_reserve_upload_path_stages_hidden_file_in_incoming_dir(
    mock_config_repo: MagicMock, ingest_dirs: dict[str, Path]
) -> None:
    service = make_service(mock_config_repo)

    staging_path = service.reserve_upload_path("IMG_0003.HEIC")

    assert os.path.dirname(staging_path) == str(ingest_dirs["incoming"])
    assert os.path.basename(staging_path).startswith(".")
    assert staging_path.endswith(".IMG_0003.HEIC.part")


def test_reserve_upload_path_accepts_long_names_within_limit(mock_config_repo: MagicMock) -> None:
    service = make_service(mock_config_repo)
    name = "a" * 196 + ".jpg"

    staging_path = service.reserve_upload_path(name)

    assert len(os.path.basename(staging_path).encode()) <= 255


def test_reserve_upload_path_strips_client_directories(mock_config_repo: MagicMock) -> None:
    service = make_service(mock_config_repo)

    staging_path = service.reserve_upload_path("..\\..\\etc/passwd.jpg")

    assert staging_path.endswith(".passwd.jpg.part")


@pytest.mark.parametrize(
    "filename",
    [
        "",
        "   ",
        ".hidden.jpg",
        "upload.jpg.part",
        "dir/",
        "bad\x00name.jpg",
        "line\nbreak.jpg",
        "a" * 197 + ".jpg",
    ],
)
def test_reserve_upload_path_rejects_unusable_names(
    mock_config_repo: MagicMock, filename: str
) -> None:
    service = make_service(mock_config_repo)

    with pytest.raises(ValueError, match="Invalid upload filename"):
        service.reserve_upload_path(filename)


def test_complete_upload_publishes_and_queues(
    mock_config_repo: MagicMock, ingest_dirs: dict[str, Path]
) -> None:
    service = make_service(mock_config_repo)
    staging_path = service.reserve_upload_path("clip.mov")
    Path(staging_path).write_bytes(b"video")

    final_path = service.complete_upload(staging_path)

    assert final_path == str(ingest_dirs["incoming"] / "clip.mov")
    assert Path(final_path).read_bytes() == b"video"
    assert not Path(staging_path).exists()
    assert service.get_jobs()[0].state == INGEST_STATE_QUEUED


def test_complete_upload_does_not_overwrite_pending_file(
    mock_config_repo: MagicMock, ingest_dirs: dict[str, Path]
) -> None:
    service = make_service(mock_config_repo)
    (ingest_dirs["incoming"] / "clip.mov").write_bytes(b"first")
    staging_path = service.reserve_upload_path("clip.mov")
    Path(staging_path).write_bytes(b"second")

    final_path = service.complete_upload(staging_path)

    assert final_path == str(ingest_dirs["incoming"] / "clip-1.mov")
    assert (ingest_dirs["incoming"] / "clip.mov").read_bytes() == b"first"


def test_is_enabled_reads_config(mock_config_repo: MagicMock) -> None:
    service = make_service(mock_config_repo)
    mock_config_repo.get_app_config_bool.return_value = False

    assert service.is_enabled() is False
    mock_config_repo.get_app_config_bool.assert_called_with("model.ingest_enabled", False)


def test_is_upload_auth_required_reads_config(mock_config_repo: MagicMock) -> None:
    service = make_service(mock_config_repo)
    mock_config_repo.get_app_config_bool.return_value = True

    assert service.is_upload_auth_required() is True
    mock_config_repo.get_app_config_bool.assert_called_with("model.ingest_upload_auth", False)


def media_changed(media_type: MediaType) -> CurrentMediaChangedEvent:
    item = MediaItem(
        id=1,
        filepath="/pics/item",
        filename="item",
        directory_id=1,
        file_size=1,
        last_modified=1,
        media_type=media_type,
    )
    return CurrentMediaChangedEvent(media_item=DisplayItem.single(item))


def test_video_hold_follows_current_media_and_pause_state(mock_config_repo: MagicMock) -> None:
    service = make_service(mock_config_repo)
    assert not service._video_active.is_set()

    service.on_current_media_changed(media_changed(MediaType.VIDEO))
    assert service._video_active.is_set()

    service.on_state_changed(StateEvent(state=State.PAUSED))
    assert not service._video_active.is_set()

    # Non-playback states such as stats updates leave the hold alone.
    service.on_state_changed(StateEvent(state=State.STATS_UPDATED))
    assert not service._video_active.is_set()

    service.on_state_changed(StateEvent(state=State.PLAYING))
    assert service._video_active.is_set()

    service.on_current_media_changed(media_changed(MediaType.IMAGE))
    assert not service._video_active.is_set()


def test_video_hold_ignores_media_without_a_type(mock_config_repo: MagicMock) -> None:
    service = make_service(mock_config_repo)

    service.on_current_media_changed(CurrentMediaChangedEvent(media_item=None))

    assert not service._video_active.is_set()


@patch("picframe.core.services.media_ingest.time.sleep")
@patch("picframe.core.services.media_ingest.subprocess.Popen")
def test_run_ffmpeg_pauses_while_video_plays_and_resumes_after(
    mock_popen: MagicMock, mock_sleep: MagicMock, mock_config_repo: MagicMock
) -> None:
    process = MagicMock()
    process.poll.side_effect = [None, None, None, 0, 0]
    process.returncode = 0
    mock_popen.side_effect = ffmpeg_popen(process)
    service = make_service(mock_config_repo, thermal_sensor=SequenceThermalSensor([50.0]))
    service.on_current_media_changed(media_changed(MediaType.VIDEO))
    states: list[str | None] = []

    def tick(_seconds: float) -> None:
        job = service.get_jobs()[0] if service.get_jobs() else None
        states.append(job.message if job else None)
        if len(states) == 2:
            service.on_current_media_changed(media_changed(MediaType.IMAGE))

    mock_sleep.side_effect = tick

    assert service._run_ffmpeg(["ffmpeg"], "clip.mp4") == (True, "")
    assert [call.args[0] for call in process.send_signal.call_args_list] == [
        signal.SIGSTOP,
        signal.SIGCONT,
    ]
    assert states[0] == PAUSE_REASON_VIDEO


@patch("picframe.core.services.media_ingest.time.sleep")
@patch("picframe.core.services.media_ingest.subprocess.Popen")
def test_run_ffmpeg_stays_paused_while_hot_after_video_ends(
    mock_popen: MagicMock, mock_sleep: MagicMock, mock_config_repo: MagicMock
) -> None:
    process = MagicMock()
    process.poll.side_effect = [None, None, None, None, 0, 0]
    process.returncode = 0
    mock_popen.side_effect = ffmpeg_popen(process)
    # Hot while the video plays, still above resume after it ends, then cool.
    sensor = SequenceThermalSensor([78.0, 70.0, 70.0, 60.0])
    service = make_service(mock_config_repo, thermal_sensor=sensor)
    service.on_current_media_changed(media_changed(MediaType.VIDEO))
    ticks = 0

    def tick(_seconds: float) -> None:
        nonlocal ticks
        ticks += 1
        if ticks == 1:
            service.on_current_media_changed(media_changed(MediaType.IMAGE))

    mock_sleep.side_effect = tick

    assert service._run_ffmpeg(["ffmpeg"], "clip.mp4") == (True, "")
    assert [call.args[0] for call in process.send_signal.call_args_list] == [
        signal.SIGSTOP,
        signal.SIGCONT,
    ]
    # Resumed only on the fourth reading, once the CPU had cooled to 60C.
    assert ticks == 4


@patch("picframe.core.services.media_ingest.time.sleep")
def test_wait_for_video_to_stop_blocks_until_video_ends(
    mock_sleep: MagicMock, mock_config_repo: MagicMock
) -> None:
    service = make_service(mock_config_repo)
    service.on_current_media_changed(media_changed(MediaType.VIDEO))

    def tick(_seconds: float) -> None:
        if mock_sleep.call_count == 3:
            service.on_state_changed(StateEvent(state=State.PAUSED))

    mock_sleep.side_effect = tick

    service._wait_for_video_to_stop("clip.mp4")

    assert mock_sleep.call_count == 3
    assert service.get_jobs()[0].state != INGEST_STATE_PAUSED


@patch("picframe.core.services.media_ingest.time.sleep")
def test_wait_for_video_to_stop_returns_at_once_without_video(
    mock_sleep: MagicMock, mock_config_repo: MagicMock
) -> None:
    service = make_service(mock_config_repo)

    service._wait_for_video_to_stop("clip.mp4")

    mock_sleep.assert_not_called()


def test_scan_incoming_lists_photos_before_videos(
    mock_config_repo: MagicMock, ingest_dirs: dict[str, Path]
) -> None:
    """A photo uploaded after a video is still filed first, so photos never
    wait behind a long transcode."""
    service = make_service(mock_config_repo)
    incoming = ingest_dirs["incoming"]
    files = ["old_clip.mov", "older_photo.jpg", "new_clip.mp4", "new_photo.HEIC"]
    for age, name in zip([400, 300, 200, 100], files, strict=True):
        path = incoming / name
        path.write_bytes(b"data")
        stamp = time.time() - age
        os.utime(path, (stamp, stamp))

    service._scan_incoming()

    assert service._scan_incoming() == [
        str(incoming / "older_photo.jpg"),
        str(incoming / "new_photo.HEIC"),
        str(incoming / "old_clip.mov"),
        str(incoming / "new_clip.mp4"),
    ]
