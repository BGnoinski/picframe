"""
Video transcoding helpers for media ingest.

This module builds the ffmpeg command used to convert an uploaded video into a
stream the current device can play through its hardware decode path: 8-bit
SDR H.264 or HEVC in an MP4 container, scaled to fit the decode envelope.
"""

from dataclasses import dataclass

ENCODER_BY_CODEC = {
    "h264": "libx264",
    "h265": "libx265",
}

# HLG and PQ transfer characteristics as reported by ffprobe.
HDR_TRANSFERS = frozenset({"arib-std-b67", "smpte2084"})

# Linearize, convert BT.2020 primaries to BT.709, tone map, then return to
# limited-range BT.709 so the output presents like any other SDR video.
TONE_MAP_FILTER = (
    "zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
    "tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv"
)


@dataclass(frozen=True)
class TranscodeTarget:
    """Output constraints for a single transcode job."""

    codec: str
    max_width: int
    max_height: int
    max_fps: float | None = None
    tone_map: bool = False


def build_ffmpeg_command(source: str, destination: str, target: TranscodeTarget) -> list[str]:
    """
    Build the ffmpeg argument list for a transcode job.

    The source keeps its coded orientation (``-noautorotate``) so rotation is
    carried as container metadata and the coded frame stays inside the
    hardware decode envelope. Container metadata such as ``creation_time`` and
    ``location`` is preserved for the media indexer.

    Args:
        source: The input video path.
        destination: The output path. Written as MP4 regardless of extension
            so callers can use a temporary name.
        target: The output codec and size constraints.

    Returns:
        list[str]: The ffmpeg command line.

    Raises:
        ValueError: If the target codec has no configured encoder.
    """
    encoder = ENCODER_BY_CODEC.get(target.codec)
    if encoder is None:
        raise ValueError(f"No encoder configured for codec '{target.codec}'")

    filters = []
    if target.tone_map:
        filters.append(TONE_MAP_FILTER)
    filters.append("format=yuv420p")
    # Fit inside the target box without ever upscaling a smaller source.
    filters.append(
        f"scale=w='min({target.max_width},iw)':h='min({target.max_height},ih)'"
        ":force_original_aspect_ratio=decrease:force_divisible_by=2"
    )
    if target.max_fps is not None:
        filters.append(f"fps={target.max_fps:g}")

    command = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostats",
        "-nostdin",
        "-y",
        "-noautorotate",
        "-i",
        source,
        "-map",
        "0:v:0",
        "-map",
        "0:a:0?",
        "-map_metadata",
        "0",
        "-vf",
        ",".join(filters),
        "-c:v",
        encoder,
        "-preset",
        "fast",
        "-crf",
        "23" if target.codec == "h264" else "26",
    ]
    if target.codec == "h265":
        # hvc1 tagging is what QuickTime-family demuxers expect for HEVC in MP4.
        command += ["-x265-params", "log-level=error", "-tag:v", "hvc1"]
    command += [
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-movflags",
        "+faststart+use_metadata_tags",
        "-f",
        "mp4",
        destination,
    ]
    return command
