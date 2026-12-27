"""TTL and size-quota cleanup of the downloaded track cache."""

from __future__ import annotations

import errno
import os
import stat
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import structlog

from subshim.core.config import get_settings
from subshim.core.storage import TrackIndex

logger = structlog.get_logger()


def _normalized_path(path: Path) -> str:
    return os.path.normcase(os.path.abspath(os.fspath(path)))


def _collect_dirs(root: Path, dirs: list[Path]) -> None:
    try:
        entries = list(root.iterdir())
    except OSError as exc:
        logger.warning(
            "download_dir_cleanup_scan_failed",
            path=str(root),
            error=str(exc),
        )
        return
    for entry in entries:
        if entry.is_symlink() or not entry.is_dir():
            continue
        dirs.append(entry)
        _collect_dirs(entry, dirs)


def _remove_empty_dir(directory: Path) -> bool:
    try:
        if directory.is_symlink():
            return False
        directory.rmdir()
    except FileNotFoundError:
        return False
    except OSError as exc:
        if (
            exc.errno in (errno.ENOTEMPTY, errno.EEXIST)
            or getattr(exc, "winerror", None) == 145
        ):
            return False
        logger.warning(
            "download_dir_remove_failed",
            path=str(directory),
            error=str(exc),
        )
        return False
    logger.info("download_dir_removed", path=str(directory))
    return True


def _remove_empty_dirs(downloads_dir: Path) -> list[Path]:
    removed: list[Path] = []
    if not downloads_dir.is_dir():
        return removed
    dirs: list[Path] = []
    _collect_dirs(downloads_dir, dirs)
    for directory in reversed(dirs):
        if _remove_empty_dir(directory):
            removed.append(directory)
    return removed


class CacheSweeper:
    """Deletes expired tmp tracks: files and index records."""

    def __init__(self, storage: TrackIndex) -> None:
        self._storage = storage

    async def purge_expired(self, ttl_minutes: int) -> list[str]:
        """Delete tmp tracks older than ttl_minutes minutes.

        Files are deleted by local_path relative to downloads_dir; a missing
        file is not treated as an error. Tracks with state='persisted' are left alone.
        Now-empty directories under downloads_dir are removed bottom-up
        afterwards; downloads_dir itself is never removed.

        Returns:
            List of deleted local_path values.
        """
        cutoff = datetime.now(UTC) - timedelta(minutes=ttl_minutes)
        expired = await self._storage.list_expired_tmp(cutoff.isoformat())

        settings = get_settings()
        downloads_dir = Path(settings.download.downloads_dir)

        removed: list[str] = []
        for track in expired:
            (downloads_dir / track.local_path).unlink(missing_ok=True)
            await self._storage.delete(track.provider, track.external_id)
            removed.append(track.local_path)
        _remove_empty_dirs(downloads_dir)
        return removed


@dataclass(frozen=True)
class _QuotaFile:
    path: Path
    size: int
    mtime: float
    protected: bool


@dataclass
class QuotaResult:
    """Outcome of one download size-quota enforcement pass."""

    freed_bytes: int = 0
    removed_files: list[str] = field(default_factory=list)
    removed_dirs: list[str] = field(default_factory=list)
    total_bytes_before: int = 0
    total_bytes_after: int = 0


class DownloadQuotaSweeper:
    """Enforce a total-size quota under downloads_dir, oldest files first."""

    def __init__(
        self,
        downloads_dir: Path,
        max_total_bytes: int,
        *,
        is_protected: Callable[[Path], bool] | None = None,
        exclude_dir: Path | None = None,
    ) -> None:
        self._downloads_dir = downloads_dir
        self._max_total_bytes = max_total_bytes
        self._is_protected = is_protected
        self._exclude_dir = (
            _normalized_path(exclude_dir) if exclude_dir is not None else None
        )

    def enforce(self) -> QuotaResult:
        """Delete oldest unprotected regular files until total fits the quota.

        A quota of zero (or less) disables the check without scanning. Symlinks,
        directories and other non-regular entries are skipped and never
        followed. Protected paths count toward the total but are never
        deleted. Unlink errors are logged and skipped so the caller can
        continue.
        """
        result = QuotaResult()
        if self._max_total_bytes <= 0:
            return result
        if not self._downloads_dir.is_dir():
            return result
        if (
            self._exclude_dir is not None
            and _normalized_path(self._downloads_dir) == self._exclude_dir
        ):
            return result

        files: list[_QuotaFile] = []
        self._scan(self._downloads_dir, files)
        total = sum(item.size for item in files)
        result.total_bytes_before = total
        result.total_bytes_after = total
        if total <= self._max_total_bytes:
            return result

        candidates = sorted(
            (item for item in files if not item.protected),
            key=lambda item: (item.mtime, item.path.as_posix()),
        )
        for item in candidates:
            if total <= self._max_total_bytes:
                break
            path = item.path
            try:
                if path.is_symlink():
                    continue
                path.unlink()
            except FileNotFoundError:
                total = max(0, total - item.size)
                continue
            except OSError as exc:
                logger.warning(
                    "download_quota_remove_failed",
                    path=str(path),
                    error=str(exc),
                )
                continue
            total -= item.size
            result.freed_bytes += item.size
            result.removed_files.append(str(path))
            logger.info(
                "download_quota_file_removed",
                path=str(path),
                size_bytes=item.size,
            )

        result.total_bytes_after = total
        if result.removed_files:
            result.removed_dirs = [
                str(directory) for directory in _remove_empty_dirs(self._downloads_dir)
            ]
        logger.info(
            "download_quota_enforced",
            freed_bytes=result.freed_bytes,
            removed_files=len(result.removed_files),
            removed_dirs=len(result.removed_dirs),
            total_bytes_before=result.total_bytes_before,
            total_bytes_after=result.total_bytes_after,
            max_total_bytes=self._max_total_bytes,
        )
        return result

    def _scan(self, root: Path, files: list[_QuotaFile]) -> None:
        try:
            entries = list(root.iterdir())
        except OSError as exc:
            logger.warning(
                "download_quota_scan_failed",
                path=str(root),
                error=str(exc),
            )
            return
        for entry in entries:
            if (
                self._exclude_dir is not None
                and _normalized_path(entry) == self._exclude_dir
            ):
                continue
            try:
                st = entry.lstat()
            except FileNotFoundError:
                continue
            except OSError as exc:
                logger.warning(
                    "download_quota_scan_failed",
                    path=str(entry),
                    error=str(exc),
                )
                continue
            if stat.S_ISLNK(st.st_mode):
                continue
            if stat.S_ISDIR(st.st_mode):
                self._scan(entry, files)
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            protected = self._is_protected is not None and self._is_protected(entry)
            files.append(
                _QuotaFile(
                    path=entry,
                    size=st.st_size,
                    mtime=st.st_mtime,
                    protected=protected,
                )
            )
