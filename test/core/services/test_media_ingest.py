import os
import signal
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from picframe.core.renderers.gst_playback_policy import PlaybackPolicy, VideoStreamFacts
from picframe.core.services.media_ingest import (
    INGEST_ACTION_MOVE,
    INGEST_ACTION_REJECT,
    INGEST_ACTION_TRANSCODE,
    INGEST_STATE_DONE,
    INGEST_STATE_FAILED,
    INGEST_STATE_PAUSED,
    INGEST_STATE_QUEUED,
    MediaIngestPlanner,
    MediaIngestService,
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
    process.poll.side_effect = [None, None, None, 0]
    process.communicate.return_value = ("", "")
    process.returncode = 0
    mock_popen.return_value = process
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
    process.communicate.return_value = ("", "Unknown encoder 'libx265'\n")
    process.returncode = 1
    mock_popen.return_value = process
    service = make_service(mock_config_repo)

    assert service._run_ffmpeg(["ffmpeg"], "clip.mp4") == (False, "Unknown encoder 'libx265'")


@patch("picframe.core.services.media_ingest.subprocess.Popen", side_effect=FileNotFoundError)
def test_run_ffmpeg_reports_missing_ffmpeg(
    mock_popen: MagicMock, mock_config_repo: MagicMock
) -> None:
    service = make_service(mock_config_repo)

    assert service._run_ffmpeg(["ffmpeg"], "clip.mp4") == (False, "ffmpeg not found")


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
