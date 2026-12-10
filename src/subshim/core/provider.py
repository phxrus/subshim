from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import ClassVar

from subshim.core.models import Album, Artist, Playlist, Quality, StreamHandle, Track

__all__ = [
    "MusicProvider",
    "PLUGIN_API_VERSION",
    "ProviderFeature",
    "CAPABILITY_METHOD_MAP",
    "ProviderRegistry",
    "SearchResult",
    "StreamHandle",
]

# Лимит артистов для дефолтной реализации get_all_artists.
_ALL_ARTISTS_LIMIT = 10_000

# Версия API плагинов (Provides-Extra). Community-провайдер должен объявить
# extra с именем ``subshim-plugin-api-<PLUGIN_API_VERSION>`` в своих
# [project.optional-dependencies], иначе он пропускается при discovery.
PLUGIN_API_VERSION = "1"


class ProviderFeature(str, Enum):
    """Возможности, которые провайдер может declaring (объявлять).

    Каждое значение — имя метода, который должен быть реализован на
    экземпляре провайдера, если возможность объявлена.
    """

    SEARCH = "search"
    GET_TRACK = "get_track"
    GET_ALBUM = "get_album"
    GET_ARTIST = "get_artist"
    STREAM = "stream"
    COVER_ART = "cover_art"
    LIBRARY_TRACKS = "library_tracks"
    PLAYLISTS = "playlists"
    STARRED = "starred"
    RATINGS = "ratings"


# Соответствие возможности → имя метода на экземпляре провайдера.
# None означает, что пока ни один метод не реализует эту возможность.
CAPABILITY_METHOD_MAP: dict[ProviderFeature, str | None] = {
    ProviderFeature.SEARCH: "search",
    ProviderFeature.GET_TRACK: "get_track",
    ProviderFeature.GET_ALBUM: "get_album",
    ProviderFeature.GET_ARTIST: "get_artist",
    ProviderFeature.STREAM: "open_stream",
    ProviderFeature.COVER_ART: "get_cover",
    ProviderFeature.LIBRARY_TRACKS: "get_all_artists",
    ProviderFeature.PLAYLISTS: "get_playlists",
    ProviderFeature.STARRED: None,
    ProviderFeature.RATINGS: None,
}

# Лимит артистов для дефолтной реализации get_all_artists.
_ALL_ARTISTS_LIMIT = 10_000

# Версия API плагинов (Provides-Extra). Community-провайдер должен объявить
# extra с именем ``subshim-plugin-api-<PLUGIN_API_VERSION>`` в своих
# [project.optional-dependencies], иначе он пропускается при discovery.
PLUGIN_API_VERSION = "1"


@dataclass
class SearchResult:
    """Результат полного поиска (треки, артисты, альбомы)."""

    tracks: list[Track] = field(default_factory=list)
    artists: list[Artist] = field(default_factory=list)
    albums: list[Album] = field(default_factory=list)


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

    async def search_all(
        self,
        query: str,
        *,
        limit: int = 20,
        artist_count: int = 10,
        album_count: int = 10,
    ) -> SearchResult:
        """Полнотекстовый поиск с возвратом треков, артистов и альбомов.

        Базовая реализация вызывает search() и возвращает только треки.
        Провайдеры могут переопределить для эффективного единого запроса.
        """
        tracks = await self.search(query, limit=limit)
        return SearchResult(tracks=tracks)

    async def get_all_artists(self) -> list[Artist]:
        """Все артисты провайдера (для getIndexes).

        Базовая реализация — пустой запрос через search_all. Провайдер,
        у которого пустой запрос не работает, переопределяет метод.
        """
        result = await self.search_all("", artist_count=_ALL_ARTISTS_LIMIT)
        return result.artists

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

    async def create_playlist(
        self, name: str, *, song_ids: list[str] | None = None
    ) -> Playlist:
        """Создать плейлист; по умолчанию провайдер не поддерживает."""
        raise NotImplementedError

    async def update_playlist(
        self,
        playlist_id: str,
        *,
        name: str | None = None,
        comment: str | None = None,
        song_ids: list[str] | None = None,
    ) -> None:
        """Обновить плейлист; по умолчанию провайдер не поддерживает."""
        raise NotImplementedError

    async def delete_playlist(self, playlist_id: str) -> None:
        """Удалить плейлист; по умолчанию провайдер не поддерживает."""
        raise NotImplementedError

    async def get_cover(self, cover_id: str) -> bytes:
        """Получить обложку (artwork) по внешнему ID."""
        raise NotImplementedError

    @abstractmethod
    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        """Открыть поток для стриминга/скачивания.

        track_id — внешний ID трека.
        quality — желаемое качество (провайдер может игнорировать).
        Возвращает асинхронный итератор байтов + content-type/length.
        """

    async def close(self) -> None:
        """Закрыть соединения/ресурсы. Вызывается при выгрузке."""


class ProviderRegistry:
    """Реестр зарегистрированных провайдеров."""

    def __init__(self) -> None:
        self._providers: dict[str, MusicProvider] = {}
        self._default_id: str | None = None
        self._search_targets: dict[str, bool] = {}
        self._timeouts: dict[str, float | None] = {}

    def register(
        self,
        provider: MusicProvider,
        *,
        default: bool = False,
        search_target: bool = True,
        timeout: float | None = None,
    ) -> None:
        """Зарегистрировать провайдер.

        search_target — участвует ли провайдер в fan-out поиска;
        timeout — per-provider таймаут поиска в секундах (None — без таймаута).
        """
        if provider.id in self._providers:
            raise ValueError(f"Provider already registered: {provider.id}")
        self._providers[provider.id] = provider
        self._search_targets[provider.id] = search_target
        self._timeouts[provider.id] = timeout
        if default or self._default_id is None:
            self._default_id = provider.id

    def search_targets(self) -> list[MusicProvider]:
        """Провайдеры-таргеты поиска в порядке регистрации (= приоритет)."""
        return [
            provider
            for provider_id, provider in self._providers.items()
            if self._search_targets.get(provider_id, True)
        ]

    def timeout_for(self, provider_id: str) -> float | None:
        """Per-provider таймаут поиска в секундах, если задан."""
        return self._timeouts.get(provider_id)

    def get(self, provider_id: str) -> MusicProvider | None:
        """Получить провайдер по ID."""
        return self._providers.get(provider_id)

    def get_default(self) -> MusicProvider | None:
        """Получить провайдер по умолчанию."""
        if self._default_id is None:
            return None
        return self._providers.get(self._default_id)

    def all(self) -> list[MusicProvider]:
        """Все зарегистрированные провайдеры."""
        return list(self._providers.values())

    async def close_all(self) -> None:
        """Закрыть все провайдеры."""
        for p in self._providers.values():
            await p.close()
        self._providers.clear()
        self._search_targets.clear()
        self._timeouts.clear()
        self._default_id = None
