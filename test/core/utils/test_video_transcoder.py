"""Tests for the media ingest ffmpeg command builder."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from picframe.core.utils.video_transcoder import (
    TONE_MAP_FILTER,
    TranscodeTarget,
    build_ffmpeg_command,
)

requires_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe not installed",
)


def _filter_chain(command: list[str]) -> str:
    return command[command.index("-vf") + 1]


def test_build_command_hevc_with_tone_map() -> None:
    target = TranscodeTarget(codec="h265", max_width=1920, max_height=1080, tone_map=True)

    command = build_ffmpeg_command("/in/clip.mov", "/out/.clip.mp4.part", target)

    assert command[0] == "ffmpeg"
    assert "-noautorotate" in command
    assert command[command.index("-c:v") + 1] == "libx265"
    assert command[command.index("-tag:v") + 1] == "hvc1"
    assert command[command.index("-crf") + 1] == "26"
    assert _filter_chain(command).startswith(TONE_MAP_FILTER + ",format=yuv420p,scale=")
    assert command[-3:] == ["-f", "mp4", "/out/.clip.mp4.part"]


def test_build_command_h264_without_tone_map() -> None:
    target = TranscodeTarget(codec="h264", max_width=1920, max_height=1080)

    command = build_ffmpeg_command("/in/clip.mp4", "/out/clip.mp4", target)

    assert command[command.index("-c:v") + 1] == "libx264"
    assert command[command.index("-crf") + 1] == "23"
    assert "-tag:v" not in command
    assert "-x265-params" not in command
    assert "zscale" not in _filter_chain(command)


def test_build_command_scales_into_target_box() -> None:
    target = TranscodeTarget(codec="h264", max_width=1280, max_height=720)

    chain = _filter_chain(build_ffmpeg_command("/in/a.mp4", "/out/a.mp4", target))

    assert "scale=w='min(1280,iw)':h='min(720,ih)':force_original_aspect_ratio=decrease" in chain


def test_build_command_adds_fps_filter_only_when_limited() -> None:
    unlimited = TranscodeTarget(codec="h264", max_width=1920, max_height=1080)
    limited = TranscodeTarget(codec="h264", max_width=1920, max_height=1080, max_fps=30.0)

    assert "fps=" not in _filter_chain(build_ffmpeg_command("/a", "/b", unlimited))
    assert _filter_chain(build_ffmpeg_command("/a", "/b", limited)).endswith(",fps=30")


def test_build_command_preserves_container_metadata() -> None:
    target = TranscodeTarget(codec="h264", max_width=1920, max_height=1080)

    command = build_ffmpeg_command("/in/a.mov", "/out/a.mp4", target)

    assert command[command.index("-map_metadata") + 1] == "0"
    assert "use_metadata_tags" in command[command.index("-movflags") + 1]


def test_build_command_rejects_unknown_codec() -> None:
    target = TranscodeTarget(codec="av1", max_width=1920, max_height=1080)

    with pytest.raises(ValueError, match="av1"):
        build_ffmpeg_command("/in/a.mkv", "/out/a.mp4", target)


def _probe(path: Path) -> dict[str, object]:
    result = subprocess.run(
        ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", path],
        capture_output=True,
        text=True,
        check=True,
    )
    probe: dict[str, object] = json.loads(result.stdout)
    return probe


@requires_ffmpeg
def test_transcode_hlg_hevc_main10_to_sdr_keeps_rotation_and_metadata(tmp_path: Path) -> None:
    unrotated = tmp_path / "unrotated.mov"
    source = tmp_path / "IMG_0001.MOV"
    output = tmp_path / ".IMG_0001.mp4.part"
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=640x360:rate=30:duration=1",
            "-c:v",
            "libx265",
            "-preset",
            "ultrafast",
            "-x265-params",
            "log-level=error",
            "-pix_fmt",
            "yuv420p10le",
            "-color_primaries",
            "bt2020",
            "-color_trc",
            "arib-std-b67",
            "-colorspace",
            "bt2020nc",
            "-metadata",
            "creation_time=2026-06-01T12:34:56Z",
            "-metadata",
            "location=+48.4284-123.3656/",
            "-movflags",
            "use_metadata_tags",
            str(unrotated),
        ],
        check=True,
    )
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-display_rotation",
            "90",
            "-i",
            str(unrotated),
            "-c",
            "copy",
            "-map_metadata",
            "0",
            "-movflags",
            "use_metadata_tags",
            str(source),
        ],
        check=True,
    )

    target = TranscodeTarget(codec="h265", max_width=1920, max_height=1080, tone_map=True)
    subprocess.run(build_ffmpeg_command(str(source), str(output), target), check=True)

    probe = _probe(output)
    streams = probe["streams"]
    assert isinstance(streams, list)
    video = next(s for s in streams if s["codec_type"] == "video")
    assert video["codec_name"] == "hevc"
    assert video["pix_fmt"] == "yuv420p"
    assert video["color_transfer"] == "bt709"
    assert (video["width"], video["height"]) == (640, 360)
    assert [d.get("rotation") for d in video.get("side_data_list", [])] == [90]
    fmt = probe["format"]
    assert isinstance(fmt, dict)
    assert fmt["tags"]["creation_time"] == "2026-06-01T12:34:56Z"
    assert fmt["tags"]["location"] == "+48.4284-123.3656/"
