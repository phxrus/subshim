"""TTL cleanup of the downloaded track cache."""

from __future__ import annotations

import errno
from datetime import UTC, datetime, timedelta
from pathlib import Path

import structlog

from subshim.core.config import get_settings
from subshim.core.storage import TrackIndex

logger = structlog.get_logger()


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
        self._remove_empty_dirs(downloads_dir)
        return removed

    def _remove_empty_dirs(self, downloads_dir: Path) -> None:
        if not downloads_dir.is_dir():
            return
        dirs: list[Path] = []
        self._collect_dirs(downloads_dir, dirs)
        for directory in reversed(dirs):
            self._remove_empty_dir(directory)

    def _collect_dirs(self, root: Path, dirs: list[Path]) -> None:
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
            self._collect_dirs(entry, dirs)

    def _remove_empty_dir(self, directory: Path) -> None:
        try:
            if directory.is_symlink():
                return
            directory.rmdir()
        except FileNotFoundError:
            return
        except OSError as exc:
            if (
                exc.errno in (errno.ENOTEMPTY, errno.EEXIST)
                or getattr(exc, "winerror", None) == 145
            ):
                return
            logger.warning(
                "download_dir_remove_failed",
                path=str(directory),
                error=str(exc),
            )
            return
        logger.info("download_dir_removed", path=str(directory))
