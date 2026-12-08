from __future__ import annotations

from abc import ABC, abstractmethod
from typing import ClassVar

from subshim.core.models import Album, Artist, Playlist, Quality, StreamHandle, Track

__all__ = ["MusicProvider", "ProviderRegistry", "StreamHandle"]


class MusicProvider(ABC):
    """Базовый протокол провайдера музыки.

    Все методы асинхронны. Реализация должна быть thread-safe.
    Исключения: пусть пузырятся вверх — Service слой обработает.
    """

    # Идентификатор провайдера (уникальный, используется в ID треков)
    # Примеры: "yandex", "subsonic_upstream", "local"
    id: ClassVar[str]

    # Человекочитаемое имя
    name: ClassVar[str]

    @abstractmethod
    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        """Полнотекстовый поиск треков, альбомов, исполнителей.

        Возвращает список треков (как в Subsonic search3 -> song).
        Провайдер сам решает, гидрировать ли результаты (дозапрашивать полные объекты).
        """

    @abstractmethod
    async def get_track(self, track_id: str) -> Track | None:
        """Получить трек по внешнему ID (без префикса провайдера).

        track_id — это external_id, например "12345" для Yandex.
        Возвращает Track с id = f"{self.id}:{track_id}".
        """

    @abstractmethod
    async def get_album(self, album_id: str) -> Album | None:
        """Получить альбом по внешнему ID."""

    @abstractmethod
    async def get_artist(self, artist_id: str) -> Artist | None:
        """Получить исполнителя по внешнему ID."""

    async def get_album_list(
        self, list_type: str, *, size: int = 10, offset: int = 0
    ) -> list[Album]:
        """Получить список альбомов (например, «недавно добавленные»).

        По умолчанию провайдер не поддерживает — пустой список.
        """
        return []

    async def get_random_songs(
        self,
        *,
        size: int = 10,
        genre: str | None = None,
        from_year: int | None = None,
        to_year: int | None = None,
    ) -> list[Track]:
        """Случайные треки; по умолчанию провайдер не поддерживает."""
        return []

    async def get_songs_by_genre(
        self, genre: str, *, count: int = 10, offset: int = 0
    ) -> list[Track]:
        """Треки жанра; по умолчанию провайдер не поддерживает."""
        return []

    async def get_playlists(self) -> list[Playlist]:
        """Плейлисты; по умолчанию провайдер не поддерживает."""
        return []

    async def get_playlist(self, playlist_id: str) -> Playlist | None:
        """Плейлист по ID; по умолчанию провайдер не поддерживает."""
        return None

    @abstractmethod
    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        """Открыть поток для воспроизведения.

        Возвращает StreamHandle (async iterator байтов).
        quality — желаемое качество (провайдер может игнорировать).
        """

    async def get_cover(self, cover_id: str) -> bytes:
        """Получить обложку по ID. По умолчанию — не поддерживается."""
        raise NotImplementedError(f"{self.id} does not support get_cover")

    async def close(self) -> None:
        """Очистка ресурсов (закрыть HTTP клиенты и т.д.)."""


class ProviderRegistry:
    """Реестр загруженных провайдеров."""

    def __init__(self) -> None:
        self._providers: dict[str, MusicProvider] = {}

    def register(self, provider: MusicProvider) -> None:
        if provider.id in self._providers:
            raise ValueError(f"Provider {provider.id} already registered")
        self._providers[provider.id] = provider

    def get(self, provider_id: str) -> MusicProvider | None:
        return self._providers.get(provider_id)

    def get_default(self) -> MusicProvider | None:
        # Возвращает первый (или помеченный default) провайдер
        return next(iter(self._providers.values()), None)

    def all(self) -> list[MusicProvider]:
        return list(self._providers.values())

    async def close_all(self) -> None:
        for p in self._providers.values():
            await p.close()
        self._providers.clear()
