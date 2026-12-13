from __future__ import annotations

import asyncio
import shutil
import time
from pathlib import Path

import structlog

from subshim.core.config import get_settings
from subshim.core.models import Album, Artist, ArtistIndex, Directory, Track
from subshim.core.provider import MusicProvider, ProviderRegistry, SearchResult
from subshim.core.storage import TrackIndex, TrackMapping
from subshim.services.dedupe import dedupe_tracks

logger = structlog.get_logger()


class ProviderUnavailableError(RuntimeError):
    """Ни один search-target провайдер не отдал результат."""

    def __init__(self, provider_ids: list[str]) -> None:
        self.provider_ids = list(provider_ids)
        super().__init__("All search providers failed: " + ", ".join(self.provider_ids))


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
        """Полнотекстовый поиск по всем search-target провайдерам параллельно.

        Результаты конкатенируются в порядке приоритета (порядок регистрации),
        дубликаты треков схлопываются (побеждает высший приоритет), затем
        возвращаются первые ``limit``. Упавший провайдер пропускается с warning.
        """
        targets = self._registry.search_targets()
        if not targets:
            return []

        outcomes = await asyncio.gather(
            *(
                self._search_target(provider, query, limit=limit)
                for provider in targets
            ),
            return_exceptions=True,
        )

        tracks: list[Track] = []
        failures: list[str] = []
        for provider, outcome in zip(targets, outcomes, strict=True):
            if isinstance(outcome, BaseException):
                failures.append(provider.id)
                continue
            tracks.extend(outcome)
        self._raise_if_all_failed(failures, len(targets))

        return dedupe_tracks(tracks)[:limit]

    async def search_all(
        self,
        query: str,
        *,
        limit: int = 20,
        artist_count: int = 10,
        album_count: int = 10,
    ) -> SearchResult:
        """Полнотекстовый поиск по всем search-target провайдерам параллельно.

        Треки/артисты/альбомы объединяются в порядке приоритета и обрезаются
        до соответствующих лимитов. Дубликаты схлопываются только у треков
        (ADR 0007 §4); артисты и альбомы не трогаются.
        """
        targets = self._registry.search_targets()
        if not targets:
            return SearchResult()

        outcomes = await asyncio.gather(
            *(
                self._search_all_target(
                    provider,
                    query,
                    limit=limit,
                    artist_count=artist_count,
                    album_count=album_count,
                )
                for provider in targets
            ),
            return_exceptions=True,
        )

        merged = SearchResult()
        failures: list[str] = []
        for provider, outcome in zip(targets, outcomes, strict=True):
            if isinstance(outcome, BaseException):
                failures.append(provider.id)
                continue
            merged.tracks.extend(outcome.tracks)
            merged.artists.extend(outcome.artists)
            merged.albums.extend(outcome.albums)
        self._raise_if_all_failed(failures, len(targets))

        merged.tracks = dedupe_tracks(merged.tracks)[:limit]
        merged.artists = merged.artists[:artist_count]
        merged.albums = merged.albums[:album_count]
        return merged

    async def _search_target(
        self, provider: MusicProvider, query: str, *, limit: int
    ) -> list[Track]:
        """Поиск одного провайдера с таймаутом; ошибка → warning и проброс."""
        started = time.perf_counter()
        try:
            return await asyncio.wait_for(
                provider.search(query, limit=limit),
                timeout=self._registry.timeout_for(provider.id),
            )
        except Exception as exc:
            self._log_search_failure(provider.id, exc, started)
            raise

    async def _search_all_target(
        self,
        provider: MusicProvider,
        query: str,
        *,
        limit: int,
        artist_count: int,
        album_count: int,
    ) -> SearchResult:
        """search_all одного провайдера с таймаутом; ошибка → warning и проброс."""
        started = time.perf_counter()
        try:
            return await asyncio.wait_for(
                provider.search_all(
                    query,
                    limit=limit,
                    artist_count=artist_count,
                    album_count=album_count,
                ),
                timeout=self._registry.timeout_for(provider.id),
            )
        except Exception as exc:
            self._log_search_failure(provider.id, exc, started)
            raise

    @staticmethod
    def _log_search_failure(
        provider_id: str, exc: BaseException, started: float
    ) -> None:
        logger.warning(
            "search_provider_failed",
            provider=provider_id,
            error=str(exc) or type(exc).__name__,
            error_type=type(exc).__name__,
            duration_ms=round((time.perf_counter() - started) * 1000, 1),
        )

    @staticmethod
    def _raise_if_all_failed(failures: list[str], total: int) -> None:
        """Ошибка клиенту, только если упали все search-target провайдеры."""
        if failures and len(failures) == total:
            raise ProviderUnavailableError(failures)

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
        # Голый ID провайдера ("yandex", "subsonic_upstream") — это его корень;
        # так клиенты обращаются к музыкальной папке из getMusicFolders.
        bare_provider = self._registry.get(dir_id) if ":" not in dir_id else None
        if bare_provider is not None:
            provider, external_id = bare_provider, "root"
        else:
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
                parent=self._artist_dir_id(provider.id, album.artist_id),
                children=album.tracks,
            )
        elif external_id.startswith("artist:"):
            artist_external_id = external_id[7:]
            artist = await provider.get_artist(artist_external_id)
            if not artist:
                return None
            albums, degraded = await self._get_artist_albums(
                provider, artist_external_id, artist.name
            )
            return Directory(
                id=dir_id,
                name=artist.name,
                parent=f"{provider.id}:root",
                degraded=degraded,
                subdirectories=[
                    Directory(
                        id=album.id,
                        name=album.title,
                        parent=dir_id,
                        artist=album.artist or artist.name,
                        cover_url=album.cover_url,
                        year=album.year,
                    )
                    for album in albums
                ],
            )
        elif external_id == "root":
            # Корневая директория — список исполнителей этого провайдера
            indexes = await self.get_indexes(provider)
            return Directory(
                id=dir_id,
                name="Music",
                subdirectories=[
                    Directory(
                        id=self._artist_dir_id(provider.id, artist.id) or artist.id,
                        name=artist.name,
                        parent=dir_id,
                        artist=artist.name,
                        cover_url=artist.cover_url,
                    )
                    for idx in indexes
                    for artist in idx.artists
                ],
            )

        return None

    @staticmethod
    def _artist_dir_id(provider_id: str, artist_id: str | None) -> str | None:
        """Составной ID директории артиста из (возможно составного) artist_id."""
        if not artist_id:
            return None
        external_id = artist_id.removeprefix(f"{provider_id}:")
        return f"{provider_id}:artist:{external_id}"

    async def _get_artist_albums(
        self, provider: MusicProvider, artist_external_id: str, artist_name: str
    ) -> tuple[list[Album], bool]:
        """Получить альбомы артиста через провайдер.

        Использует get_album_list (без N+1 get_album на каждый альбом) и фильтрует
        по artist_id/имени артиста. Если провайдер не поддерживает основной тип
        сортировки (например, local не умеет "alphabeticalByName"), перебираем
        остальные типы. Не поддерживающие get_album_list провайдеры дают пустой
        список — это безопасный fallback.

        Деградация = ни один list_type не ответил успешно, а хотя бы один упал
        с исключением. Если хотя бы один тип вернул ответ (даже пустой), degraded=False.
        """
        seen: dict[str, Album] = {}
        list_types = (
            "alphabeticalByName",
            "newest",
            "frequent",
            "recent",
            "alphabeticalByArtist",
        )
        any_failed = False
        any_ok = False
        for list_type in list_types:
            ok = await self._collect_artist_albums(
                provider, list_type, artist_external_id, artist_name, seen
            )
            if not ok:
                any_failed = True
            else:
                any_ok = True
            if seen:
                break

        degraded = any_failed and not any_ok

        return (
            sorted(seen.values(), key=lambda a: ((a.year or 0), a.title.casefold())),
            degraded,
        )

    async def _collect_artist_albums(
        self,
        provider: MusicProvider,
        list_type: str,
        artist_external_id: str,
        artist_name: str,
        seen: dict[str, Album],
    ) -> bool:
        """Собрать альбомы артиста из постраничного get_album_list.

        Возвращает True, если данные получены без ошибок, False если провайдер упал.
        """
        offset = 0
        size = 500
        # Ограничиваем число страниц, чтобы не делать бесконечный обход.
        for _ in range(4):
            try:
                batch = await provider.get_album_list(
                    list_type, size=size, offset=offset
                )
            except Exception as exc:  # noqa: BLE001 - one provider's list failure must not abort indexing
                logger.warning(
                    "get_artist_albums_list_failed",
                    provider=provider.id,
                    list_type=list_type,
                    artist_id=artist_external_id,
                    error=str(exc),
                )
                return False
            if not batch:
                return True
            for album in batch:
                if self._album_belongs_to_artist(
                    album, artist_external_id, artist_name
                ):
                    seen.setdefault(album.id, album)
            offset += len(batch)
            if len(batch) < size:
                return True
        return True

    @staticmethod
    def _album_belongs_to_artist(
        album: Album, artist_external_id: str, artist_name: str
    ) -> bool:
        if album.artist_id:
            candidate = album.artist_id
            prefix = f"{album.provider}:"
            candidate = candidate.removeprefix(prefix)
            return candidate == artist_external_id
        if album.artist:
            return album.artist.casefold() == artist_name.casefold()
        return False

    async def get_indexes(
        self, provider: MusicProvider | None = None
    ) -> list[ArtistIndex]:
        """Индекс исполнителей (для getIndexes), сгруппированный по первой букве.

        Не-латинские буквы и цифры попадают в группу "#". Дубликаты по имени
        схлопываются. Ошибка провайдера логируется, возвращается пустой список.
        """
        provider = provider or self._registry.get_default()
        if not provider:
            return []

        try:
            artists = await provider.get_all_artists()
        except Exception as exc:  # noqa: BLE001 - one provider's index failure must not abort indexing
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
