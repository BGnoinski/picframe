"""Tests for MediaLibraryService: listing media and the recycle bin."""

import json
from collections.abc import Generator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from picframe.core.repositories.sqlite_media import SQLiteMediaRepository
from picframe.core.services.media_library import (
    BIN_INDEX_NAME,
    REASON_NOT_FOUND,
    REASON_OUTSIDE_PICTURES,
    SECONDS_PER_DAY,
    MediaLibraryError,
    MediaLibraryService,
)

NOW = 1_700_000_000.0


class Clock:
    def __init__(self, now: float = NOW) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def media_repo() -> Generator[SQLiteMediaRepository, None, None]:
    repo = SQLiteMediaRepository(":memory:")
    yield repo
    repo.close()


@pytest.fixture
def pic_dir(tmp_path: Path) -> Path:
    path = tmp_path / "Pictures"
    path.mkdir()
    return path


@pytest.fixture
def bin_dir(tmp_path: Path) -> Path:
    return tmp_path / "DeletedPictures"


@pytest.fixture
def clock() -> Clock:
    return Clock()


def config_repo(pic_dir: Path, bin_dir: Path) -> MagicMock:
    values: dict[str, Any] = {
        "model.pic_dir": str(pic_dir),
        "model.deleted_pictures": str(bin_dir),
        "model.image_extensions": [".jpg", ".png"],
        "model.video_extensions": [".mp4", ".mov"],
    }
    repo = MagicMock()
    repo.get_app_config.side_effect = lambda key, default=None: values.get(key, default)
    return repo


@pytest.fixture
def service(
    media_repo: SQLiteMediaRepository, pic_dir: Path, bin_dir: Path, clock: Clock
) -> MediaLibraryService:
    return MediaLibraryService(config_repo(pic_dir, bin_dir), media_repo, clock=clock)


def add_file(
    media_repo: SQLiteMediaRepository,
    path: Path,
    media_type: str = "image",
    exif_datetime: float = 100.0,
) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"data-" + path.name.encode())
    return media_repo.add_media_item(
        {
            "filepath": str(path),
            "filename": path.name,
            "directory_id": 1,
            "media_type": media_type,
            "file_size": path.stat().st_size,
            "last_modified": 1.0,
            "exif_datetime": exif_datetime,
        }
    )


def read_index(bin_dir: Path) -> dict[str, Any]:
    return json.loads((bin_dir / BIN_INDEX_NAME).read_text())["entries"]


def test_list_items_returns_grid_fields_and_counts(
    service: MediaLibraryService, media_repo: SQLiteMediaRepository, pic_dir: Path
) -> None:
    photo_id = add_file(media_repo, pic_dir / "a.jpg", exif_datetime=200.0)
    add_file(media_repo, pic_dir / "b.mp4", media_type="video", exif_datetime=100.0)

    result = service.list_items()

    assert result["total"] == 2
    assert result["photo_count"] == 1
    assert result["video_count"] == 1
    first = result["items"][0]
    assert first["id"] == photo_id
    assert first["filename"] == "a.jpg"
    # The grid never needs the absolute path.
    assert "filepath" not in first


def test_list_items_total_follows_type_filter(
    service: MediaLibraryService, media_repo: SQLiteMediaRepository, pic_dir: Path
) -> None:
    add_file(media_repo, pic_dir / "a.jpg")
    add_file(media_repo, pic_dir / "b.jpg")
    add_file(media_repo, pic_dir / "c.mp4", media_type="video")

    result = service.list_items(media_type="video")

    assert result["total"] == 1
    assert [item["filename"] for item in result["items"]] == ["c.mp4"]


def test_trash_moves_file_records_origin_and_hides_it(
    service: MediaLibraryService,
    media_repo: SQLiteMediaRepository,
    pic_dir: Path,
    bin_dir: Path,
) -> None:
    source = pic_dir / "uploads" / "a.jpg"
    media_id = add_file(media_repo, source)

    result = service.trash([media_id])

    assert result == {"trashed": [media_id], "failed": []}
    assert not source.exists()
    assert (bin_dir / "a.jpg").read_bytes() == b"data-a.jpg"
    assert read_index(bin_dir)["a.jpg"]["original_path"] == str(source)
    assert read_index(bin_dir)["a.jpg"]["deleted_at"] == NOW
    assert service.list_items()["total"] == 0
    assert service.get_item(media_id) is None


def test_trash_keeps_both_files_when_names_clash(
    service: MediaLibraryService,
    media_repo: SQLiteMediaRepository,
    pic_dir: Path,
    bin_dir: Path,
) -> None:
    first = add_file(media_repo, pic_dir / "one" / "a.jpg")
    second = add_file(media_repo, pic_dir / "two" / "a.jpg")

    service.trash([first])
    service.trash([second])

    assert sorted(p.name for p in bin_dir.iterdir() if not p.name.startswith(".")) == [
        "a (2).jpg",
        "a.jpg",
    ]
    assert read_index(bin_dir)["a (2).jpg"]["original_path"] == str(pic_dir / "two" / "a.jpg")


def test_trash_reports_unknown_and_already_deleted_ids(
    service: MediaLibraryService, media_repo: SQLiteMediaRepository, pic_dir: Path
) -> None:
    media_id = add_file(media_repo, pic_dir / "a.jpg")
    service.trash([media_id])

    result = service.trash([media_id, 9999])

    assert result["trashed"] == []
    assert result["failed"] == [
        {"id": media_id, "reason": REASON_NOT_FOUND},
        {"id": 9999, "reason": REASON_NOT_FOUND},
    ]


def test_trash_refuses_files_outside_pictures(
    service: MediaLibraryService, media_repo: SQLiteMediaRepository, tmp_path: Path
) -> None:
    outside = tmp_path / "elsewhere" / "a.jpg"
    media_id = add_file(media_repo, outside)

    result = service.trash([media_id])

    assert result["failed"] == [{"id": media_id, "reason": REASON_OUTSIDE_PICTURES}]
    assert outside.exists()


def test_trash_drops_record_when_file_already_gone(
    service: MediaLibraryService, media_repo: SQLiteMediaRepository, pic_dir: Path
) -> None:
    source = pic_dir / "a.jpg"
    media_id = add_file(media_repo, source)
    source.unlink()

    result = service.trash([media_id])

    assert result["trashed"] == [media_id]
    assert service.list_items()["total"] == 0


def test_trash_refuses_bin_inside_pictures(
    media_repo: SQLiteMediaRepository, pic_dir: Path, clock: Clock
) -> None:
    service = MediaLibraryService(config_repo(pic_dir, pic_dir / "bin"), media_repo, clock=clock)
    media_id = add_file(media_repo, pic_dir / "a.jpg")

    with pytest.raises(MediaLibraryError):
        service.trash([media_id])
    assert (pic_dir / "a.jpg").exists()


def test_list_bin_shows_indexed_and_unindexed_files(
    service: MediaLibraryService,
    media_repo: SQLiteMediaRepository,
    pic_dir: Path,
    bin_dir: Path,
) -> None:
    media_id = add_file(media_repo, pic_dir / "a.jpg")
    service.trash([media_id])
    # Moved here by the delete-current command: no index entry.
    (bin_dir / "old.mp4").write_bytes(b"video")

    result = service.list_bin()

    by_name = {item["name"]: item for item in result["items"]}
    assert set(by_name) == {"a.jpg", "old.mp4"}
    assert by_name["a.jpg"]["original_path"] == str(pic_dir / "a.jpg")
    assert by_name["a.jpg"]["expires_at"] == NOW + 30 * SECONDS_PER_DAY
    assert by_name["old.mp4"]["original_path"] is None
    assert by_name["old.mp4"]["media_type"] == "video"
    assert by_name["old.mp4"]["expires_at"] is None
    assert result["retention_days"] == 30


def test_list_bin_is_empty_when_folder_missing(service: MediaLibraryService) -> None:
    assert service.list_bin()["items"] == []


def test_restore_puts_file_back_where_it_was(
    service: MediaLibraryService,
    media_repo: SQLiteMediaRepository,
    pic_dir: Path,
    bin_dir: Path,
) -> None:
    source = pic_dir / "uploads" / "a.jpg"
    media_id = add_file(media_repo, source)
    service.trash([media_id])
    (pic_dir / "uploads").rmdir()

    result = service.restore(["a.jpg"])

    assert result == {"restored": ["a.jpg"], "failed": []}
    assert source.read_bytes() == b"data-a.jpg"
    assert not (bin_dir / "a.jpg").exists()
    assert "a.jpg" not in read_index(bin_dir)


def test_restore_does_not_overwrite_a_new_file_with_the_same_name(
    service: MediaLibraryService,
    media_repo: SQLiteMediaRepository,
    pic_dir: Path,
) -> None:
    media_id = add_file(media_repo, pic_dir / "a.jpg")
    service.trash([media_id])
    (pic_dir / "a.jpg").write_bytes(b"newer")

    service.restore(["a.jpg"])

    assert (pic_dir / "a.jpg").read_bytes() == b"newer"
    assert (pic_dir / "a (2).jpg").read_bytes() == b"data-a.jpg"


def test_restore_unindexed_file_goes_to_top_of_pictures(
    service: MediaLibraryService, pic_dir: Path, bin_dir: Path
) -> None:
    bin_dir.mkdir()
    (bin_dir / "old.jpg").write_bytes(b"x")

    service.restore(["old.jpg"])

    assert (pic_dir / "old.jpg").read_bytes() == b"x"


@pytest.mark.parametrize("name", ["../escape.jpg", BIN_INDEX_NAME, "missing.jpg", ""])
def test_restore_rejects_names_that_are_not_bin_files(
    service: MediaLibraryService, bin_dir: Path, tmp_path: Path, name: str
) -> None:
    bin_dir.mkdir()
    (tmp_path / "escape.jpg").write_bytes(b"x")
    (bin_dir / BIN_INDEX_NAME).write_text('{"version": 1, "entries": {}}')

    result = service.restore([name])

    assert result["restored"] == []
    assert result["failed"] == [{"name": name, "reason": REASON_NOT_FOUND}]
    assert (tmp_path / "escape.jpg").exists()


def test_restore_ignores_recorded_path_outside_pictures(
    service: MediaLibraryService, pic_dir: Path, bin_dir: Path, tmp_path: Path
) -> None:
    bin_dir.mkdir()
    (bin_dir / "a.jpg").write_bytes(b"x")
    index = {"a.jpg": {"original_path": str(tmp_path / "etc" / "a.jpg"), "deleted_at": NOW}}
    (bin_dir / BIN_INDEX_NAME).write_text(json.dumps({"version": 1, "entries": index}))

    service.restore(["a.jpg"])

    assert (pic_dir / "a.jpg").exists()
    assert not (tmp_path / "etc").exists()


def test_empty_bin_removes_every_file(
    service: MediaLibraryService,
    media_repo: SQLiteMediaRepository,
    pic_dir: Path,
    bin_dir: Path,
) -> None:
    service.trash([add_file(media_repo, pic_dir / "a.jpg")])
    (bin_dir / "old.mp4").write_bytes(b"video")

    assert service.empty_bin() == 2
    assert service.list_bin()["items"] == []
    assert read_index(bin_dir) == {}


def test_purge_expired_removes_only_indexed_files_past_retention(
    service: MediaLibraryService,
    media_repo: SQLiteMediaRepository,
    pic_dir: Path,
    bin_dir: Path,
    clock: Clock,
) -> None:
    service.trash([add_file(media_repo, pic_dir / "old.jpg")])
    clock.now = NOW + 20 * SECONDS_PER_DAY
    service.trash([add_file(media_repo, pic_dir / "recent.jpg")])
    (bin_dir / "unindexed.jpg").write_bytes(b"x")

    clock.now = NOW + 31 * SECONDS_PER_DAY
    removed = service.purge_expired()

    assert removed == 1
    assert not (bin_dir / "old.jpg").exists()
    assert (bin_dir / "recent.jpg").exists()
    assert (bin_dir / "unindexed.jpg").exists()
    assert set(read_index(bin_dir)) == {"recent.jpg"}


def test_listing_the_bin_purges_expired_files(
    service: MediaLibraryService,
    media_repo: SQLiteMediaRepository,
    pic_dir: Path,
    clock: Clock,
) -> None:
    service.trash([add_file(media_repo, pic_dir / "old.jpg")])
    clock.now = NOW + 31 * SECONDS_PER_DAY

    assert service.list_bin()["items"] == []


def test_unreadable_index_is_ignored(service: MediaLibraryService, bin_dir: Path) -> None:
    bin_dir.mkdir()
    (bin_dir / BIN_INDEX_NAME).write_text("not json")
    (bin_dir / "a.jpg").write_bytes(b"x")

    items = service.list_bin()["items"]

    assert [item["name"] for item in items] == ["a.jpg"]
    assert items[0]["original_path"] is None
