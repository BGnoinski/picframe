"""Tests for the cached JPEG thumbnails used by the Media page."""

import os
from pathlib import Path

import pytest
from PIL import Image

from picframe.core.utils.thumbnails import (
    MAX_THUMBNAIL_EDGE,
    MIN_THUMBNAIL_EDGE,
    ThumbnailCache,
    ThumbnailError,
)


def make_photo(path: Path, size: tuple[int, int] = (1600, 1200), orientation: int = 1) -> Path:
    image = Image.new("RGB", size, "red")
    exif = Image.Exif()
    if orientation != 1:
        exif[0x0112] = orientation
    image.save(path, format="JPEG", exif=exif)
    return path


def test_thumbnail_fits_requested_edge(tmp_path: Path) -> None:
    source = make_photo(tmp_path / "a.jpg")
    cache = ThumbnailCache(tmp_path / "thumbs")

    thumbnail = cache.thumbnail_for(source, 200)

    with Image.open(thumbnail) as image:
        assert image.format == "JPEG"
        assert image.size == (200, 150)


def test_thumbnail_applies_exif_rotation(tmp_path: Path) -> None:
    # Orientation 6: stored landscape, shown rotated a quarter turn (portrait).
    source = make_photo(tmp_path / "a.jpg", size=(1600, 1200), orientation=6)

    thumbnail = ThumbnailCache(tmp_path / "thumbs").thumbnail_for(source, 200)

    with Image.open(thumbnail) as image:
        assert image.size == (150, 200)


def test_thumbnail_is_reused_until_source_changes(tmp_path: Path) -> None:
    source = make_photo(tmp_path / "a.jpg")
    cache = ThumbnailCache(tmp_path / "thumbs")

    first = cache.thumbnail_for(source, 200)
    again = cache.thumbnail_for(source, 200)
    make_photo(source, size=(800, 800))
    stat = source.stat()
    os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    changed = cache.thumbnail_for(source, 200)

    assert again == first
    assert changed != first
    with Image.open(changed) as image:
        assert image.size == (200, 200)


def test_thumbnail_edge_is_clamped(tmp_path: Path) -> None:
    source = make_photo(tmp_path / "a.jpg", size=(4000, 3000))
    cache = ThumbnailCache(tmp_path / "thumbs")

    small = cache.thumbnail_for(source, 1)
    large = cache.thumbnail_for(source, 100_000)

    with Image.open(small) as image:
        assert max(image.size) == MIN_THUMBNAIL_EDGE
    with Image.open(large) as image:
        assert max(image.size) == MAX_THUMBNAIL_EDGE


def test_thumbnail_converts_png_with_alpha(tmp_path: Path) -> None:
    source = tmp_path / "a.png"
    Image.new("RGBA", (400, 400), (0, 0, 255, 128)).save(source)

    thumbnail = ThumbnailCache(tmp_path / "thumbs").thumbnail_for(source, 100)

    with Image.open(thumbnail) as image:
        assert image.mode == "RGB"


def test_missing_source_raises(tmp_path: Path) -> None:
    with pytest.raises(ThumbnailError):
        ThumbnailCache(tmp_path / "thumbs").thumbnail_for(tmp_path / "nope.jpg", 200)


def test_undecodable_source_raises_and_leaves_no_file(tmp_path: Path) -> None:
    source = tmp_path / "broken.jpg"
    source.write_bytes(b"not an image")
    cache_dir = tmp_path / "thumbs"

    with pytest.raises(ThumbnailError):
        ThumbnailCache(cache_dir).thumbnail_for(source, 200)

    assert not cache_dir.exists() or not any(cache_dir.iterdir())
