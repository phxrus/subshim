from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator
from pathlib import Path

import aiofiles

from subshim.core.config import get_settings
from subshim.core.models import Quality, StreamHandle
from subshim.core.provider import MusicProvider, ProviderRegistry
from subshim.core.storage import TrackIndex


class StreamService:
    """Сервис для стриминга и скачивания треков."""

    def __init__(
        self,
        provider_registry: ProviderRegistry,
        storage: TrackIndex,
    ) -> None:
        self._registry = provider_registry
        self._storage = storage

    def _resolve_provider(self, track_id: str) -> tuple[MusicProvider, str]:
        if ":" not in track_id:
            provider = self._registry.get_default()
            if not provider:
                raise ValueError("No providers available")
            return provider, track_id
        provider_id, external_id = track_id.split(":", 1)
        provider = self._registry.get(provider_id)
        if not provider:
            raise ValueError(f"Provider not found: {provider_id}")
        return provider, external_id

    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        """Открыть поток для воспроизведения.

        Поведение:
        1. Проверяем, есть ли файл локально (в storage)
        2. Если есть — отдаём из файла (Range requests поддерживаются)
        3. Если нет — проксируем от провайдера (MVP)
        4. В будущем: фоновое скачивание + отдача из файла
        """
        provider, external_id = self._resolve_provider(track_id)

        # Проверяем локальный кэш
        mapping = await self._storage.get(provider.id, external_id)
        if mapping and mapping.local_path:
            # Файл есть локально — отдаём из файла
            return await self._open_local_file(mapping.local_path)

        # Файла нет — проксируем от провайдера
        return await provider.open_stream(external_id, quality=quality)

    async def _open_local_file(self, local_path: str) -> StreamHandle:
        """Открыть локальный файл для стриминга с поддержкой Range."""
        settings = get_settings()
        full_path = Path(settings.storage.sqlite_path).parent / "downloads" / local_path

        if not full_path.exists():
            raise FileNotFoundError(f"Local file not found: {full_path}")

        # Определяем content-type по расширению
        suffix = full_path.suffix.lower()
        content_type_map = {
            ".flac": "audio/flac",
            ".mp3": "audio/mpeg",
            ".m4a": "audio/mp4",
            ".ogg": "audio/ogg",
            ".opus": "audio/opus",
            ".wav": "audio/wav",
        }
        content_type = content_type_map.get(suffix, "application/octet-stream")
        content_length = full_path.stat().st_size

        async def file_iterator() -> AsyncIterator[bytes]:
            async with aiofiles.open(full_path, "rb") as f:
                while chunk := await f.read(8192):
                    yield chunk

        return StreamHandle(file_iterator(), content_type, content_length)

    async def get_cover(self, cover_id: str) -> bytes:
        """Получить обложку по ID."""
        provider, external_id = self._resolve_provider(cover_id)

        # Проверяем кэш обложек
        url_hash = hashlib.sha256(external_id.encode()).hexdigest()[:32]
        cached_path = await self._storage.cover_get(url_hash)
        if cached_path:
            async with aiofiles.open(cached_path, "rb") as f:
                return await f.read()

        # Нет в кэше — просим у провайдера
        cover_bytes = await provider.get_cover(external_id)

        # Сохраняем в кэш (planned)
        # await self._storage.cover_set(...)

        return cover_bytes

    async def download_track(
        self, track_id: str, *, quality: Quality | None = None
    ) -> str:
        """Скачать трек и сохранить локально (planned, background).

        Returns:
            local_path — относительный путь к сохранённому файлу.
        """
        # TODO: реализовать в Task 3 (фоновое скачивание)
        raise NotImplementedError("Background download not implemented yet")
