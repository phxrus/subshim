from __future__ import annotations

import asyncio
import shutil
import time
from pathlib import Path

import structlog

from subshim.core.config import get_settings
from subshim.core.models import Album, Artist, ArtistIndex, Directory, Quality, Track
from subshim.core.provider import MusicProvider, ProviderRegistry, SearchResult
from subshim.core.storage import TrackIndex, TrackMapping
from subshim.services.dedupe import dedupe_tracks

logger = structlog.get_logger()


def mapping_to_track(mapping: TrackMapping, provider_id: str) -> Track:
    """Converts a TrackMapping from storage into a Track.

    Pure conversion with no service state; used by the CLI and by
    LibraryService._mapping_to_track.
    """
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


class ProviderUnavailableError(RuntimeError):
    """No search-target provider returned a result."""

    def __init__(self, provider_ids: list[str]) -> None:
        self.provider_ids = list(provider_ids)
        super().__init__("All search providers failed: " + ", ".join(self.provider_ids))


class LibraryService:
    """Service for working with library metadata.

    Coordinates search and track/album/artist retrieval across providers.
    """

    def __init__(
        self,
        provider_registry: ProviderRegistry,
        storage: TrackIndex,
    ) -> None:
        self._registry = provider_registry
        self._storage = storage

    def _resolve_provider(self, track_id: str) -> tuple[MusicProvider, str]:
        """Extracts the provider and external_id from a composite ID.

        track_id format: "provider:external_id"
        """
        if ":" not in track_id:
            # Fallback: use the default provider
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
        """Full-text search across all search-target providers in parallel.

        Results are concatenated in priority order (registration order),
        duplicate tracks are collapsed (the higher priority wins), then the
        first ``limit`` are returned. A failed provider is skipped with a warning.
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
        """Full-text search across all search-target providers in parallel.

        Tracks/artists/albums are merged in priority order and truncated
        to the respective limits. Duplicates are collapsed for tracks only
        (ADR 0007 §4); artists and albums are left untouched.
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
        """Search one provider with a timeout; error → warning and re-raise."""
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
        """search_all for one provider with a timeout; error → warning and re-raise."""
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
        """Report an error to the client only if every search-target provider failed."""
        if failures and len(failures) == total:
            raise ProviderUnavailableError(failures)

    async def get_track(self, track_id: str) -> Track | None:
        """Get a track by composite ID."""
        provider, external_id = self._resolve_provider(track_id)

        # Check the storage cache first
        cached = await self._storage.get(provider.id, external_id)
        if cached:
            # Convert TrackMapping to Track
            return self._mapping_to_track(cached, provider.id)

        # Not in the cache — go to the provider
        track = await provider.get_track(external_id)
        return track

    async def get_album(self, album_id: str) -> Album | None:
        """Get an album by composite ID."""
        provider, external_id = self._resolve_provider(album_id)
        return await provider.get_album(external_id)

    async def get_artist(self, artist_id: str) -> Artist | None:
        """Get an artist by composite ID."""
        provider, external_id = self._resolve_provider(artist_id)
        return await provider.get_artist(external_id)

    async def get_music_directory(self, dir_id: str) -> Directory | None:
        """Get the contents of a directory (album/artist/root)."""
        # A bare provider ID ("yandex", "subsonic_upstream") is its root;
        # that is how clients reach the music folder from getMusicFolders.
        bare_provider = self._registry.get(dir_id) if ":" not in dir_id else None
        if bare_provider is not None:
            provider, external_id = bare_provider, "root"
        else:
            provider, external_id = self._resolve_provider(dir_id)

        # Determine the type from the external_id prefix or context
        # Format: "album:123", "artist:456", "root"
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
            # Root directory — the list of this provider's artists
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
        """Composite directory ID for an artist from a possibly composite artist_id."""
        if not artist_id:
            return None
        external_id = artist_id.removeprefix(f"{provider_id}:")
        return f"{provider_id}:artist:{external_id}"

    async def _get_artist_albums(
        self, provider: MusicProvider, artist_external_id: str, artist_name: str
    ) -> tuple[list[Album], bool]:
        """Get an artist's albums through the provider.

        Uses get_album_list (no N+1 get_album per album) and filters
        by artist_id/artist name. If the provider does not support the primary
        sort type (e.g. local does not support "alphabeticalByName"), we try the
        other types. Providers that do not support get_album_list yield an empty
        list — that is a safe fallback.

        Degradation = no list_type responded successfully while at least one
        raised an exception. If at least one type returned a response (even an
        empty one), degraded=False.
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
        """Collect an artist's albums from paged get_album_list.

        Returns True if the data was fetched without errors,
        False if the provider failed.
        """
        offset = 0
        size = 500
        # Cap the number of pages so the walk cannot loop forever.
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
        """Artist index (for getIndexes), grouped by first letter.

        Non-Latin letters and digits go to the "#" group. Name duplicates are
        collapsed. Provider errors are logged and an empty list is returned.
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
        """Group artists by the first letter of the name (A-Z or "#")."""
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
        """Converts a TrackMapping from storage into a Track."""
        return mapping_to_track(mapping, provider_id)

    async def promote_if_needed(self, provider: str, external_id: str) -> None:
        """Move a track to the permanent folder if it is starred or rating >= threshold.

        No record / not state='tmp' / no local_path — do nothing.
        The file is moved with shutil.move (works across different disks).
        If the file is missing, state stays 'tmp', nothing crashes, a warning is logged.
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
