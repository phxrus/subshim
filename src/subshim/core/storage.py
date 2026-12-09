from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass
class TrackMapping:
    """Запись в индексе треков."""

    provider: str
    external_id: str
    local_path: str
    content_hash: str | None = None
    file_size: int | None = None
    title: str = ""
    artist: str = ""
    album: str | None = None
    album_artist: str | None = None
    album_id: str | None = None  # external ID альбома у провайдера, без префикса
    artist_id: str | None = None  # external ID артиста у провайдера, без префикса
    duration_seconds: int | None = None
    track_number: int | None = None
    disc_number: int | None = None
    year: int | None = None
    genre: str | None = None
    artist_genres: str | None = None  # JSON
    isrc: str | None = None
    explicit: bool | None = None
    cover_url: str | None = None
    downloaded_quality: str = "unknown"
    bitrate: int | None = None
    codec: str | None = None
    downloaded_at: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    state: str = "tmp"
    starred: bool = False
    rating: int = 0
    play_count: int = 0
    last_played: str | None = None

    @property
    def composite_id(self) -> str:
        return f"{self.provider}:{self.external_id}"


@dataclass
class AlbumMapping:
    """Избранный альбом, выведенный из треков со starred=1."""

    provider: str
    external_id: str
    title: str
    artist: str | None = None
    artist_id: str | None = None
    year: int | None = None
    genre: str | None = None
    cover_url: str | None = None
    track_count: int = 0
    duration_seconds: int | None = None
    created_at: str | None = None
    updated_at: str | None = None


@dataclass
class ArtistMapping:
    """Избранный исполнитель, выведенный из треков со starred=1."""

    provider: str
    external_id: str
    name: str
    genres: str | None = None
    cover_url: str | None = None
    album_count: int = 0
    track_count: int = 0
    created_at: str | None = None
    updated_at: str | None = None


class TrackIndex(ABC):
    """Абстракция над хранилищем индекса треков."""

    @abstractmethod
    async def initialize(self) -> None:
        """Инициализация (создать таблицы, применить миграции)."""

    @abstractmethod
    async def close(self) -> None:
        """Закрыть соединения."""

    @abstractmethod
    async def get(self, provider: str, external_id: str) -> TrackMapping | None:
        """Получить маппинг по провайдеру и внешнему ID."""

    @abstractmethod
    async def upsert(self, record: TrackMapping) -> None:
        """Вставить или обновить запись."""

    @abstractmethod
    async def delete(self, provider: str, external_id: str) -> bool:
        """Удалить запись. Вернуть True, если была удалена."""

    @abstractmethod
    async def count(self) -> int:
        """Общее количество записей."""

    @abstractmethod
    async def search(
        self,
        *,
        query: str | None = None,
        provider: str | None = None,
        artist: str | None = None,
        album: str | None = None,
        genre: str | None = None,
        year: int | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[TrackMapping]:
        """Поиск по индексу (для кэша/офлайн режима)."""

    @abstractmethod
    async def get_by_hash(self, content_hash: str) -> TrackMapping | None:
        """Найти трек по хешу контента (дедуп)."""

    @abstractmethod
    async def get_recent(self, limit: int = 20) -> list[TrackMapping]:
        """Недавно добавленные."""

    @abstractmethod
    async def list_starred(
        self, *, limit: int = 100, offset: int = 0
    ) -> list[TrackMapping]:
        """Избранные треки (starred=1), новые сверху."""

    @abstractmethod
    async def get_starred_map(
        self, keys: list[tuple[str, str]]
    ) -> dict[tuple[str, str], str | None]:
        """Для набора ключей (provider, external_id) вернуть только те, у
        которых starred=1. Значение — updated_at. Пустой список -> пустой dict."""

    @abstractmethod
    async def list_starred_albums(
        self, *, limit: int = 100, offset: int = 0
    ) -> list[AlbumMapping]:
        """Избранные альбомы (по трекам со starred=1), новые сверху."""

    @abstractmethod
    async def list_starred_artists(
        self, *, limit: int = 100, offset: int = 0
    ) -> list[ArtistMapping]:
        """Избранные исполнители (по трекам со starred=1), новые сверху."""

    @abstractmethod
    async def list_expired_tmp(self, before_iso: str) -> list[TrackMapping]:
        """tmp-треки, скачанные раньше before_iso (для TTL-очистки кэша)."""

    # Методы для альбомов/исполнителей (агрегаты)
    @abstractmethod
    async def upsert_album(
        self,
        provider: str,
        external_id: str,
        title: str,
        artist: str | None,
        year: int | None,
        genre: str | None,
        cover_url: str | None,
        track_count: int,
        duration_seconds: int,
    ) -> None:
        """Обновить/создать альбом."""

    @abstractmethod
    async def upsert_artist(
        self,
        provider: str,
        external_id: str,
        name: str,
        genres: str | None,
        cover_url: str | None,
        album_count: int,
        track_count: int,
    ) -> None:
        """Обновить/создать исполнителя."""

    # Кэш метаданных
    @abstractmethod
    async def cache_get(
        self, provider: str, entity_type: str, external_id: str
    ) -> str | None:
        """Получить закэшированный JSON (payload)."""

    @abstractmethod
    async def cache_set(
        self,
        provider: str,
        entity_type: str,
        external_id: str,
        payload: str,
        ttl_seconds: int,
    ) -> None:
        """Записать в кэш с TTL."""

    @abstractmethod
    async def cache_cleanup_expired(self) -> int:
        """Удалить просроченные записи кэша. Вернуть количество удалённых."""

    # Кэш обложек
    @abstractmethod
    async def cover_get(self, url_hash: str) -> str | None:
        """Получить локальный путь к обложке по хешу URL."""

    @abstractmethod
    async def cover_set(
        self, url_hash: str, url: str, local_path: str, content_type: str, size: int
    ) -> None:
        """Записать информацию об обложке."""

    @abstractmethod
    async def cover_update_accessed(self, url_hash: str) -> None:
        """Обновить время последнего доступа (для LRU cleanup)."""

    @abstractmethod
    async def cover_delete(self, url_hash: str) -> bool:
        """Удалить запись из кэша обложек. Вернуть True, если была удалена."""

    @abstractmethod
    async def cover_total_size(self) -> int:
        """Суммарный размер обложек в кэше (SUM(file_size))."""

    @abstractmethod
    async def cover_evict_lru(self, limit: int) -> list[str]:
        """Удалить до `limit` записей с наименьшим accessed_at.

        Returns:
            Локальные пути удалённых записей.
        """

    @abstractmethod
    async def update_flags(
        self,
        provider: str,
        external_id: str,
        *,
        starred: bool | None = None,
        rating: int | None = None,
    ) -> None:
        """Обновить starred/rating у существующей записи.

        Нет записи — не ошибка, ничего не делает.
        """

    @abstractmethod
    async def record_play(
        self, provider: str, external_id: str, played_at: str
    ) -> None:
        """Увеличить счётчик прослушиваний у существующей записи.

        Нет записи — не ошибка, ничего не делает.
        """

    @abstractmethod
    async def star_track(self, provider: str, external_id: str) -> None:
        """Отметить трек избранным.

        Нет записи — создать placeholder (state='known', local_path='').
        Есть запись — только поднять starred=1, не трогая путь/состояние.
        """
