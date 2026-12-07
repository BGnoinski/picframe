"""
Media library: browse what is on the frame and move files to a recycle bin.

The recycle bin is the existing ``model.deleted_pictures`` folder (default
``~/DeletedPictures``), which the "delete current" command already moves files
into. This service adds an index file in that folder recording where each file
came from and when, so files can be restored to their original place and
removed for good once they have been in the bin for ``BIN_RETENTION_DAYS``.

Files that reached the bin some other way (the delete-current command, or
copied in by hand) have no index entry: they are listed and can be restored
(into the top of ``pic_dir``) or removed with "empty bin", but they are never
expired automatically, because nothing records when they arrived.

Moving a file out of ``pic_dir`` marks its cache row deleted straight away; the
media monitor also sees the move and does the same. Restoring moves the file
back, and the media monitor re-indexes it as a new file.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from picframe.core.models.media import MediaType
from picframe.core.repositories.interfaces import IConfigRepository, IMediaRepository

logger = logging.getLogger(__name__)

BIN_INDEX_NAME = ".picframe-bin.json"
BIN_INDEX_VERSION = 1
BIN_RETENTION_DAYS = 30
SECONDS_PER_DAY = 86400
DEFAULT_PIC_DIR = "~/Pictures"
DEFAULT_BIN_DIR = "~/DeletedPictures"
DEFAULT_IMAGE_EXTENSIONS = [".jpg", ".jpeg", ".png", ".heic", ".heif"]
DEFAULT_VIDEO_EXTENSIONS = [".mp4", ".mkv", ".flv", ".mov", ".avi", ".webm", ".hevc"]

# Fields of a media row the Media page grid needs. The detail view gets the
# whole row.
LIST_FIELDS = (
    "id",
    "filename",
    "media_type",
    "exif_datetime",
    "width",
    "height",
    "duration",
    "file_size",
)

# Why a requested file could not be moved to or restored from the bin.
REASON_NOT_FOUND = "not_found"
REASON_OUTSIDE_PICTURES = "outside_pictures"
REASON_BIN_INSIDE_PICTURES = "bin_inside_pictures"
REASON_MOVE_FAILED = "move_failed"


class MediaLibraryError(Exception):
    """Raised when the library cannot act at all, for example a bad bin folder."""


class MediaLibraryService:
    """List media on the frame and manage the recycle bin."""

    def __init__(
        self,
        config_repository: IConfigRepository,
        media_repository: IMediaRepository,
        clock: Callable[[], float] = time.time,
        retention_days: int = BIN_RETENTION_DAYS,
    ) -> None:
        self._config = config_repository
        self._media = media_repository
        self._clock = clock
        self._retention_seconds = max(1, int(retention_days)) * SECONDS_PER_DAY
        # One lock covers the bin folder and its index: moves, restores and
        # purges must not interleave or the index loses entries.
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # Configuration
    # ------------------------------------------------------------------

    def pic_dir(self) -> Path:
        value = self._config.get_app_config("model.pic_dir", DEFAULT_PIC_DIR)
        return Path(str(value or DEFAULT_PIC_DIR)).expanduser().resolve()

    def bin_dir(self) -> Path:
        value = self._config.get_app_config("model.deleted_pictures", DEFAULT_BIN_DIR)
        return Path(str(value or DEFAULT_BIN_DIR)).expanduser().resolve()

    def _extensions(self, key: str, default: list[str]) -> set[str]:
        value = self._config.get_app_config(key, default)
        if not isinstance(value, list | tuple):
            value = default
        return {str(ext).lower() for ext in value}

    def _media_type_for_name(self, name: str) -> str | None:
        ext = os.path.splitext(name)[1].lower()
        if ext in self._extensions("model.video_extensions", DEFAULT_VIDEO_EXTENSIONS):
            return MediaType.VIDEO.value
        if ext in self._extensions("model.image_extensions", DEFAULT_IMAGE_EXTENSIONS):
            return MediaType.IMAGE.value
        return None

    # ------------------------------------------------------------------
    # Browsing
    # ------------------------------------------------------------------

    def list_items(
        self,
        media_type: str | None = None,
        offset: int = 0,
        limit: int = 120,
    ) -> dict[str, Any]:
        """Return one page of media, newest first, with counts by type."""
        rows = self._media.list_library_items(media_type=media_type, offset=offset, limit=limit)
        counts = self._media.count_library_items()
        photos = int(counts.get(MediaType.IMAGE.value, 0))
        videos = int(counts.get(MediaType.VIDEO.value, 0))
        if media_type == MediaType.IMAGE.value:
            total = photos
        elif media_type == MediaType.VIDEO.value:
            total = videos
        else:
            total = photos + videos
        return {
            "items": [{field: row.get(field) for field in LIST_FIELDS} for row in rows],
            "total": total,
            "photo_count": photos,
            "video_count": videos,
        }

    def get_item(
        self, media_id: int, location_language: str | None = None
    ) -> dict[str, Any] | None:
        """Return the full cache row for one active media item."""
        row = self._media.get_media_item(media_id, location_language=location_language)
        if not row or row.get("is_deleted"):
            return None
        return row

    # ------------------------------------------------------------------
    # Recycle bin
    # ------------------------------------------------------------------

    def trash(self, media_ids: Iterable[int]) -> dict[str, Any]:
        """Move media files into the recycle bin.

        Returns a dict with ``trashed`` (the media ids now in the bin) and
        ``failed`` (a list of ``{"id", "reason"}``).
        """
        pic_dir = self.pic_dir()
        bin_dir = self.bin_dir()
        if _is_within(bin_dir, pic_dir):
            # A bin inside the pictures folder would be indexed and shown again.
            raise MediaLibraryError(REASON_BIN_INSIDE_PICTURES)

        trashed: list[int] = []
        failed: list[dict[str, Any]] = []
        with self._lock:
            self._purge_expired_locked(bin_dir)
            index = self._load_index(bin_dir)
            for media_id in _unique_ints(media_ids):
                row = self._media.get_media_item(media_id)
                if not row or row.get("is_deleted"):
                    failed.append({"id": media_id, "reason": REASON_NOT_FOUND})
                    continue
                source = Path(str(row.get("filepath") or "")).expanduser()
                try:
                    resolved = source.resolve()
                except OSError:
                    resolved = source
                if not _is_within(resolved, pic_dir):
                    logger.warning("Refusing to delete a file outside pic_dir: %s", source)
                    failed.append({"id": media_id, "reason": REASON_OUTSIDE_PICTURES})
                    continue
                if not source.is_file():
                    # Already gone from disk: drop it from the library and move on.
                    self._media.delete_media_item(media_id)
                    trashed.append(media_id)
                    continue
                try:
                    bin_dir.mkdir(parents=True, exist_ok=True)
                    destination = _unique_path(bin_dir / source.name)
                    shutil.move(str(source), str(destination))
                except OSError as exc:
                    logger.error("Could not move %s to the recycle bin: %s", source, exc)
                    failed.append({"id": media_id, "reason": REASON_MOVE_FAILED})
                    continue
                index[destination.name] = {
                    "original_path": str(source),
                    "deleted_at": self._clock(),
                    "media_type": row.get("media_type"),
                }
                self._media.delete_media_item(media_id)
                trashed.append(media_id)
                logger.info("Moved %s to the recycle bin", source)
            self._save_index(bin_dir, index)
        return {"trashed": trashed, "failed": failed}

    def list_bin(self) -> dict[str, Any]:
        """List files in the recycle bin, most recently deleted first."""
        bin_dir = self.bin_dir()
        with self._lock:
            self._purge_expired_locked(bin_dir)
            index = self._load_index(bin_dir)
            items: list[dict[str, Any]] = []
            for path in _bin_files(bin_dir):
                entry = index.get(path.name) or {}
                try:
                    stat = path.stat()
                except OSError:
                    continue
                deleted_at = _as_float(entry.get("deleted_at"))
                items.append(
                    {
                        "name": path.name,
                        "original_path": entry.get("original_path"),
                        "media_type": entry.get("media_type")
                        or self._media_type_for_name(path.name),
                        "file_size": stat.st_size,
                        # Without an index entry, the time the file last changed
                        # folder is the best guess at when it was deleted.
                        "deleted_at": deleted_at if deleted_at is not None else stat.st_ctime,
                        "expires_at": (
                            deleted_at + self._retention_seconds if deleted_at is not None else None
                        ),
                    }
                )
        items.sort(key=lambda item: item["deleted_at"], reverse=True)
        return {"items": items, "retention_days": self._retention_seconds // SECONDS_PER_DAY}

    def restore(self, names: Iterable[str]) -> dict[str, Any]:
        """Move files from the recycle bin back into the pictures folder.

        Returns a dict with ``restored`` (bin names moved back) and ``failed``
        (a list of ``{"name", "reason"}``).
        """
        pic_dir = self.pic_dir()
        bin_dir = self.bin_dir()
        restored: list[str] = []
        failed: list[dict[str, Any]] = []
        with self._lock:
            index = self._load_index(bin_dir)
            for name in _unique_strings(names):
                source = _bin_member(bin_dir, name)
                if source is None:
                    failed.append({"name": name, "reason": REASON_NOT_FOUND})
                    continue
                entry = index.get(name) or {}
                target = self._restore_target(pic_dir, name, entry.get("original_path"))
                try:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target = _unique_path(target)
                    shutil.move(str(source), str(target))
                except OSError as exc:
                    logger.error("Could not restore %s from the recycle bin: %s", name, exc)
                    failed.append({"name": name, "reason": REASON_MOVE_FAILED})
                    continue
                index.pop(name, None)
                restored.append(name)
                logger.info("Restored %s from the recycle bin to %s", name, target)
            self._save_index(bin_dir, index)
        return {"restored": restored, "failed": failed}

    def empty_bin(self) -> int:
        """Permanently delete everything in the recycle bin. Returns the count."""
        bin_dir = self.bin_dir()
        removed = 0
        with self._lock:
            index = self._load_index(bin_dir)
            for path in _bin_files(bin_dir):
                if _remove_file(path):
                    index.pop(path.name, None)
                    removed += 1
            self._save_index(bin_dir, index)
        if removed:
            logger.info("Emptied the recycle bin: %d file(s) removed", removed)
        return removed

    def purge_expired(self) -> int:
        """Permanently delete indexed bin files older than the retention period."""
        bin_dir = self.bin_dir()
        with self._lock:
            return self._purge_expired_locked(bin_dir)

    # ------------------------------------------------------------------
    # Internals (call with self._lock held)
    # ------------------------------------------------------------------

    def _purge_expired_locked(self, bin_dir: Path) -> int:
        index = self._load_index(bin_dir)
        if not index:
            return 0
        cutoff = self._clock() - self._retention_seconds
        removed = 0
        for name, entry in list(index.items()):
            deleted_at = _as_float(entry.get("deleted_at"))
            if deleted_at is None or deleted_at > cutoff:
                continue
            path = _bin_member(bin_dir, name)
            if path is None or _remove_file(path):
                index.pop(name, None)
                removed += 1
        if removed:
            self._save_index(bin_dir, index)
            logger.info(
                "Removed %d file(s) that were in the recycle bin for over %d days",
                removed,
                self._retention_seconds // SECONDS_PER_DAY,
            )
        return removed

    @staticmethod
    def _restore_target(pic_dir: Path, name: str, original_path: Any) -> Path:
        if original_path:
            candidate = Path(str(original_path)).expanduser()
            if _is_within(candidate.resolve(), pic_dir):
                return candidate
            logger.warning(
                "Recorded path %s is outside pic_dir; restoring %s to %s instead",
                candidate,
                name,
                pic_dir,
            )
        return pic_dir / name

    @staticmethod
    def _load_index(bin_dir: Path) -> dict[str, dict[str, Any]]:
        index_path = bin_dir / BIN_INDEX_NAME
        try:
            raw = json.loads(index_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            logger.warning("Ignoring unreadable recycle bin index %s: %s", index_path, exc)
            return {}
        entries = raw.get("entries") if isinstance(raw, dict) else None
        if not isinstance(entries, dict):
            return {}
        return {str(k): v for k, v in entries.items() if isinstance(v, dict)}

    @staticmethod
    def _save_index(bin_dir: Path, index: dict[str, dict[str, Any]]) -> None:
        index_path = bin_dir / BIN_INDEX_NAME
        if not index and not index_path.exists():
            return
        try:
            bin_dir.mkdir(parents=True, exist_ok=True)
            temp_path = index_path.with_name(f"{BIN_INDEX_NAME}.tmp")
            temp_path.write_text(
                json.dumps({"version": BIN_INDEX_VERSION, "entries": index}, indent=2),
                encoding="utf-8",
            )
            os.replace(temp_path, index_path)
        except OSError as exc:
            logger.error("Could not write the recycle bin index %s: %s", index_path, exc)


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _unique_path(path: Path) -> Path:
    """Return ``path``, or ``name (2).ext`` and so on if it is taken."""
    if not path.exists():
        return path
    stem, suffix = path.stem, path.suffix
    counter = 2
    while True:
        candidate = path.with_name(f"{stem} ({counter}){suffix}")
        if not candidate.exists():
            return candidate
        counter += 1


def _bin_files(bin_dir: Path) -> list[Path]:
    """Visible regular files directly in the bin folder (not the index)."""
    try:
        entries = list(bin_dir.iterdir())
    except FileNotFoundError:
        return []
    except OSError as exc:
        logger.error("Could not read the recycle bin %s: %s", bin_dir, exc)
        return []
    return sorted(p for p in entries if not p.name.startswith(".") and p.is_file())


def _bin_member(bin_dir: Path, name: str) -> Path | None:
    """Resolve a bin file by its plain name, refusing anything that escapes the bin."""
    if not name or name.startswith(".") or name != os.path.basename(name):
        return None
    path = bin_dir / name
    return path if path.is_file() else None


def _remove_file(path: Path) -> bool:
    try:
        path.unlink()
    except FileNotFoundError:
        return True
    except OSError as exc:
        logger.error("Could not remove %s from the recycle bin: %s", path, exc)
        return False
    return True


def _as_float(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _unique_ints(values: Iterable[Any]) -> list[int]:
    seen: list[int] = []
    for value in values:
        number = int(value)
        if number not in seen:
            seen.append(number)
    return seen


def _unique_strings(values: Iterable[Any]) -> list[str]:
    seen: list[str] = []
    for value in values:
        text = str(value)
        if text not in seen:
            seen.append(text)
    return seen
