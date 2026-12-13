"""TTL cleanup of the downloaded track cache."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from subshim.core.config import get_settings
from subshim.core.storage import TrackIndex


class CacheSweeper:
    """Deletes expired tmp tracks: files and index records."""

    def __init__(self, storage: TrackIndex) -> None:
        self._storage = storage

    async def purge_expired(self, ttl_minutes: int) -> list[str]:
        """Delete tmp tracks older than ttl_minutes minutes.

        Files are deleted by local_path relative to downloads_dir; a missing
        file is not treated as an error. Tracks with state='persisted' are left alone.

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
        return removed
