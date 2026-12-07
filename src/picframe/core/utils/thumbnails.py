"""
Small cached JPEG thumbnails for the web Media page.

Thumbnails are written once per source file version (path, size and mtime are
in the cache key), so a changed file gets a fresh thumbnail and stale ones are
simply never read again. Generation is limited to a couple at a time so a phone
scrolling the grid cannot starve video playback on the frame.
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
from pathlib import Path

from PIL import Image, ImageOps

try:
    from pi_heif import register_heif_opener

    register_heif_opener()
except ImportError:  # pragma: no cover - HEIC support is optional
    pass

logger = logging.getLogger(__name__)

DEFAULT_THUMBNAIL_EDGE = 400
MIN_THUMBNAIL_EDGE = 64
MAX_THUMBNAIL_EDGE = 1024
JPEG_QUALITY = 80
MAX_CONCURRENT_RENDERS = 2


class ThumbnailError(Exception):
    """Raised when a thumbnail cannot be made from the source file."""


class ThumbnailCache:
    """Make and cache JPEG thumbnails in ``cache_dir``."""

    def __init__(self, cache_dir: str | os.PathLike[str]) -> None:
        self._cache_dir = Path(cache_dir).expanduser()
        self._render_slots = threading.BoundedSemaphore(MAX_CONCURRENT_RENDERS)

    @property
    def cache_dir(self) -> Path:
        return self._cache_dir

    def thumbnail_for(self, source: str | os.PathLike[str], edge: int) -> Path:
        """Return the path of a thumbnail no larger than ``edge`` on its long side.

        Raises:
            ThumbnailError: if the source is missing or cannot be decoded.
        """
        source_path = Path(source)
        edge = max(MIN_THUMBNAIL_EDGE, min(MAX_THUMBNAIL_EDGE, int(edge)))
        try:
            stat = source_path.stat()
        except OSError as exc:
            raise ThumbnailError(f"Source not found: {source_path}") from exc

        target = self._cache_dir / f"{_cache_key(source_path, stat, edge)}.jpg"
        if target.is_file():
            return target

        with self._render_slots:
            # Another request may have made it while this one waited.
            if target.is_file():
                return target
            self._render(source_path, target, edge)
        return target

    def _render(self, source: Path, target: Path, edge: int) -> None:
        try:
            with Image.open(source) as opened:
                # JPEG decoders can downscale while decoding, which is far
                # faster than decoding a 12 MP photo and shrinking it.
                opened.draft("RGB", (edge * 2, edge * 2))
                image = ImageOps.exif_transpose(opened)
                image.thumbnail((edge, edge), Image.Resampling.LANCZOS)
                if image.mode != "RGB":
                    image = image.convert("RGB")
                self._cache_dir.mkdir(parents=True, exist_ok=True)
                temp = target.with_name(f".{target.name}.{threading.get_ident()}.tmp")
                image.save(temp, format="JPEG", quality=JPEG_QUALITY, optimize=True)
                os.replace(temp, target)
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            logger.warning("Could not make a thumbnail for %s: %s", source, exc)
            raise ThumbnailError(str(exc)) from exc


def _cache_key(source: Path, stat: os.stat_result, edge: int) -> str:
    raw = f"{source}|{stat.st_size}|{stat.st_mtime_ns}|{edge}"
    return hashlib.sha1(raw.encode("utf-8"), usedforsecurity=False).hexdigest()
