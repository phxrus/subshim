from __future__ import annotations

import shutil
from pathlib import Path

import structlog

from subshim.core.config import get_settings
from subshim.core.models import Album, Artist, ArtistIndex, Directory, Track
from subshim.core.provider import MusicProvider, ProviderRegistry, SearchResult
from subshim.core.storage import TrackIndex, TrackMapping

logger = structlog.get_logger()


class LibraryService:
    """Сервис для работы с метаданными библиотеки.

    Координирует поиск, получение треков/альбомов/исполнителей через провайдеров.
    """

    def __init__(
        self,
        provider_registry: ProviderRegistry,
        storage: TrackIndex,
    ) -> None:
        self._registry = provider_registry
        self._storage = storage

    def _resolve_provider(self, track_id: str) -> tuple[MusicProvider, str]:
        """Извлекает провайдер и external_id из составного ID.

        track_id формат: "provider:external_id"
        """
        if ":" not in track_id:
            # Fallback: используем default провайдер
            provider = self._registry.get_default()
            if not provider:
                raise ValueError("No providers available")
            return provider, track_id

        provider_id, external_id = track_id.split(":", 1)
        provider = self._registry.get(provider_id)
        if not provider:
            raise ValueError(f"Provider not found: {provider_id}")
        return provider, external_id

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        """Полнотекстовый поиск по всем провайдерам (или default)."""
        provider = self._registry.get_default()
        if not provider:
            raise ValueError("No providers available")

        results = await provider.search(query, limit=limit)

        # Опционально: кэшируем результаты в storage
        # for track in results:
        #     await self._storage.cache_set(...)

        return results

    async def search_all(
        self,
        query: str,
        *,
        limit: int = 20,
        artist_count: int = 10,
        album_count: int = 10,
    ) -> SearchResult:
        """Полнотекстовый поиск с возвратом треков, артистов и альбомов."""
        provider = self._registry.get_default()
        if not provider:
            raise ValueError("No providers available")

        return await provider.search_all(
            query, limit=limit, artist_count=artist_count, album_count=album_count
        )

    async def get_track(self, track_id: str) -> Track | None:
        """Получить трек по составному ID."""
        provider, external_id = self._resolve_provider(track_id)

        # Сначала проверяем кэш в storage
        cached = await self._storage.get(provider.id, external_id)
        if cached:
            # Преобразуем TrackMapping в Track
            return self._mapping_to_track(cached, provider.id)

        # Не в кэше — идём к провайдеру
        track = await provider.get_track(external_id)
        return track

    async def get_album(self, album_id: str) -> Album | None:
        """Получить альбом по составному ID."""
        provider, external_id = self._resolve_provider(album_id)
        return await provider.get_album(external_id)

    async def get_artist(self, artist_id: str) -> Artist | None:
        """Получить исполнителя по составному ID."""
        provider, external_id = self._resolve_provider(artist_id)
        return await provider.get_artist(external_id)

    async def get_music_directory(self, dir_id: str) -> Directory | None:
        """Получить содержимое директории (альбома/исполнителя/корня)."""
        provider, external_id = self._resolve_provider(dir_id)

        # Определяем тип по префиксу external_id или контексту
        # Формат: "album:123", "artist:456", "root"
        if external_id.startswith("album:"):
            album = await provider.get_album(external_id[6:])
            if not album:
                return None
            return Directory(
                id=dir_id,
                name=album.title,
                children=album.tracks,
            )
        elif external_id.startswith("artist:"):
            artist = await provider.get_artist(external_id[7:])
            if not artist:
                return None
            # Для исполнителя возвращаем альбомы как поддиректории
            return Directory(
                id=dir_id,
                name=artist.name,
                subdirectories=[],  # albums будут загружены отдельно
            )
        elif external_id == "root":
            # Корневая директория — список исполнителей
            indexes = await self.get_indexes()
            return Directory(
                id=dir_id,
                name="Music",
                subdirectories=[
                    Directory(id=f"{provider.id}:artist:{a.name}", name=a.name)
                    for idx in indexes
                    for a in idx.artists
                ],
            )

        return None

    async def get_indexes(self) -> list[ArtistIndex]:
        """Индекс исполнителей (для getIndexes), сгруппированный по первой букве.

        Не-латинские буквы и цифры попадают в группу "#". Дубликаты по имени
        схлопываются. Ошибка провайдера логируется, возвращается пустой список.
        """
        provider = self._registry.get_default()
        if not provider:
            return []

        try:
            artists = await provider.get_all_artists()
        except Exception as exc:  # noqa: BLE001
            logger.warning("get_indexes_failed", provider=provider.id, error=str(exc))
            return []

        return self._group_artists(artists)

    @staticmethod
    def _group_artists(artists: list[Artist]) -> list[ArtistIndex]:
        """Сгруппировать артистов по первой букве имени (A-Z или "#")."""
        unique: dict[str, Artist] = {}
        for artist in artists:
            unique.setdefault(artist.name, artist)

        groups: dict[str, list[Artist]] = {}
        for artist in unique.values():
            first = artist.name.strip()[:1].upper()
            letter = first if first.isascii() and first.isalpha() else "#"
            groups.setdefault(letter, []).append(artist)

        indexes: list[ArtistIndex] = []
        for name in sorted(groups):
            group = sorted(groups[name], key=lambda a: a.name.casefold())
            indexes.append(ArtistIndex(name=name, artists=group))
        return indexes

    def _mapping_to_track(self, mapping: TrackMapping, provider_id: str) -> Track:
        """Конвертирует TrackMapping из storage в Track."""
        from subshim.core.models import Quality

        return Track(
            id=f"{provider_id}:{mapping.external_id}",
            provider=provider_id,
            title=mapping.title,
            artist=mapping.artist,
            album=mapping.album,
            album_artist=mapping.album_artist,
            duration_seconds=mapping.duration_seconds,
            track_number=mapping.track_number,
            disc_number=mapping.disc_number,
            year=mapping.year,
            genre=mapping.genre,
            artist_genres=[],
            isrc=mapping.isrc,
            explicit=mapping.explicit,
            cover_url=mapping.cover_url,
            bitrate=mapping.bitrate,
            codec=mapping.codec,
            downloaded_quality=Quality(mapping.downloaded_quality),
            local_path=mapping.local_path,
            content_hash=mapping.content_hash,
            file_size=mapping.file_size,
            downloaded_at=mapping.downloaded_at,
        )

    async def promote_if_needed(self, provider: str, external_id: str) -> None:
        """Перенести трек в постоянную папку, если он избранный или рейтинг >= порога.

        Нет записи / не state='tmp' / нет local_path — ничего не делать.
        Файл перемещается shutil.move (работает через разные диски).
        При отсутствии файла state остаётся 'tmp', не падает, лог warning.
        """
        settings = get_settings()
        record = await self._storage.get(provider, external_id)
        if record is None:
            return
        if record.state != "tmp":
            return
        if not record.local_path:
            return

        starred = bool(record.starred)
        rating = int(record.rating or 0)
        should_promote = starred or (
            rating > 0 and rating >= settings.promote_min_rating
        )
        if not should_promote:
            return

        downloads_dir = Path(settings.download.downloads_dir)
        persisted_dir = Path(settings.download.persisted_dir)
        src = downloads_dir / record.local_path
        dst = persisted_dir / record.local_path

        if not src.exists():
            logger.warning(
                "promote_file_missing",
                provider=provider,
                external_id=external_id,
                local_path=record.local_path,
            )
            return

        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))

        record.state = "persisted"
        await self._storage.upsert(record)
        logger.info("promoted", provider=provider, external_id=external_id, to=str(dst))
