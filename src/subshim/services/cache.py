"""TTL-очистка кэша скачанных треков."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from subshim.core.config import get_settings
from subshim.core.storage import TrackIndex


class CacheSweeper:
    """Удаляет просроченные tmp-треки: файлы и записи индекса."""

    def __init__(self, storage: TrackIndex) -> None:
        self._storage = storage

    async def purge_expired(self, ttl_minutes: int) -> list[str]:
        """Удалить tmp-треки старше ttl_minutes минут.

        Файлы удаляются по local_path относительно downloads_dir; отсутствующий
        файл не считается ошибкой. Треки со state='persisted' не трогаются.

        Returns:
            Список удалённых local_path.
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
