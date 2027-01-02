from __future__ import annotations

import asyncio
import json
import shutil
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar, cast

import aiofiles
import structlog

from subshim.core.circuit_breaker import call_provider
from subshim.core.config import get_settings
from subshim.core.enrichment_consumer import ENRICHMENT_KEY, read_enrichment_values
from subshim.core.models import (
    Album,
    Artist,
    ArtistIndex,
    Directory,
    HiresInfo,
    Quality,
    Track,
    canonical_entity_id,
)
from subshim.core.provider import (
    MusicProvider,
    ProviderFeature,
    ProviderRegistry,
    SearchResult,
    UnsupportedOperation,
)
from subshim.core.singleflight import call_metadata, call_metadata_timed
from subshim.core.storage import (
    AlbumMapping,
    ArtistMapping,
    TrackIndex,
    TrackMapping,
)
from subshim.core.tagging import read_audio_info
from subshim.services.cover_sidecar import COVER_SIDECAR_NAMES, write_cover_sidecar
from subshim.services.dedupe import dedupe_tracks
from subshim.services.id_resolution import (
    ENTITY_KINDS,
    fallback_providers,
    resolve_provider_id,
    strip_track_kind_segment,
)

logger = structlog.get_logger()

GENRE_ALBUM_LIST_SIZE = 10000
_AGGREGATE_CACHE_PROVIDER = "__aggregate__"
_GENRE_CACHE_ENTITY_TYPE = "genres"
_GENRE_CACHE_EXTERNAL_ID = "all"
_ARTIST_CACHE_ENTITY_TYPE = "artists"
_ALBUM_ARTIST_CACHE_ENTITY_TYPE = "album_artists"
_ARTIST_CACHE_EXTERNAL_ID = "all"


@dataclass(frozen=True, slots=True)
class GenreSummary:
    """Aggregated genre counts derived from album metadata."""

    value: str
    song_count: int
    album_count: int


def aggregate_genres(albums: Iterable[Album]) -> list[GenreSummary]:
    """Group albums by casefolded genre and count songs/albums per genre.

    Albums without a genre are skipped. The display value is the first genre
    string seen for the group. Groups are sorted by albumCount descending,
    then value.casefold() ascending.
    """
    grouped: dict[str, GenreSummary] = {}
    for album in albums:
        genre = album.genre
        if genre is None or not genre.strip():
            continue
        key = genre.casefold()
        existing = grouped.get(key)
        if existing is None:
            grouped[key] = GenreSummary(
                value=genre,
                song_count=album.track_count,
                album_count=1,
            )
        else:
            grouped[key] = GenreSummary(
                value=existing.value,
                song_count=existing.song_count + album.track_count,
                album_count=existing.album_count + 1,
            )
    return sorted(
        grouped.values(),
        key=lambda summary: (-summary.album_count, summary.value.casefold()),
    )


def _encode_genre_cache(genres: list[GenreSummary]) -> str:
    """Serialize aggregated genres for the metadata cache."""
    return json.dumps(
        [
            {
                "value": genre.value,
                "song_count": genre.song_count,
                "album_count": genre.album_count,
            }
            for genre in genres
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _decode_genre_cache(payload: str) -> list[GenreSummary] | None:
    """Decode a cached genre payload; malformed payloads return None."""
    try:
        raw = json.loads(payload)
    except ValueError:
        return None
    if not isinstance(raw, list):
        return None
    genres: list[GenreSummary] = []
    for item in raw:
        if not isinstance(item, dict):
            return None
        value = item.get("value")
        song_count = item.get("song_count")
        album_count = item.get("album_count")
        if (
            not isinstance(value, str)
            or not isinstance(song_count, int)
            or isinstance(song_count, bool)
            or not isinstance(album_count, int)
            or isinstance(album_count, bool)
        ):
            return None
        genres.append(
            GenreSummary(
                value=value,
                song_count=song_count,
                album_count=album_count,
            )
        )
    return genres


def _encode_artist_cache(indexes: list[ArtistIndex]) -> str:
    """Serialize aggregated artist indexes for the metadata cache."""
    return json.dumps(
        [
            {
                "name": index.name,
                "artists": [
                    artist.model_dump(mode="json", exclude_defaults=True)
                    for artist in index.artists
                ],
            }
            for index in indexes
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _decode_artist_cache(payload: str) -> list[ArtistIndex] | None:
    """Decode a cached artist-index payload; malformed payloads return None."""
    try:
        raw = json.loads(payload)
    except ValueError:
        return None
    if not isinstance(raw, list):
        return None
    indexes: list[ArtistIndex] = []
    for item in raw:
        if not isinstance(item, dict):
            return None
        name = item.get("name")
        artists_raw = item.get("artists")
        if not isinstance(name, str) or not isinstance(artists_raw, list):
            return None
        artists: list[Artist] = []
        for artist_raw in artists_raw:
            if not isinstance(artist_raw, dict):
                return None
            try:
                artist = Artist.model_validate(artist_raw, strict=True)
            except ValueError:
                return None
            artists.append(artist)
        indexes.append(ArtistIndex(name=name, artists=artists))
    return indexes


def _qualify_cover(provider_id: str, cover_url: str | None) -> str | None:
    """Prefix a bare upstream cover ID with its provider so it routes back."""
    if not cover_url or ":" in cover_url or "/" in cover_url:
        return cover_url
    return f"{provider_id}:{cover_url}"


def _valid_persisted_enrichment(
    extra: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Return ``extra["enrichment"]`` when the consumer contract accepts it."""
    if not isinstance(extra, dict):
        return None
    values = read_enrichment_values(extra)
    if not values.has_subsonic_values:
        return None
    enrichment = extra.get(ENRICHMENT_KEY)
    return enrichment if isinstance(enrichment, dict) else None


def mapping_to_track(mapping: TrackMapping, provider_id: str) -> Track:
    """Converts a TrackMapping from storage into a Track.

    Pure conversion with no service state; used by the CLI and by
    LibraryService._mapping_to_track.
    """
    try:
        downloaded_quality = Quality(mapping.downloaded_quality or "")
    except ValueError:
        downloaded_quality = Quality.UNKNOWN
    return Track(
        id=f"{provider_id}:{mapping.external_id}",
        provider=provider_id,
        title=mapping.title,
        artist=mapping.artist,
        album=mapping.album,
        album_id=mapping.album_id,
        album_artist=mapping.album_artist,
        artist_id=mapping.artist_id,
        duration_seconds=mapping.duration_seconds,
        track_number=mapping.track_number,
        disc_number=mapping.disc_number,
        year=mapping.year,
        genre=mapping.genre,
        artist_genres=[],
        isrc=mapping.isrc,
        explicit=mapping.explicit,
        cover_url=_qualify_cover(mapping.provider, mapping.cover_url),
        bitrate=mapping.bitrate,
        codec=mapping.codec,
        downloaded_quality=downloaded_quality,
        local_path=mapping.local_path,
        content_hash=mapping.content_hash,
        file_size=mapping.file_size,
        downloaded_at=mapping.downloaded_at,
        extra=mapping.extra or {},
    )


_T = TypeVar("_T")
_SEARCH_RETRY_ATTEMPTS = 2
_SEARCH_RETRY_DELAY_SECONDS = 0.1


def _round_robin_interleave[T](lists: list[list[T]]) -> list[T]:
    """Interleave participant lists round-robin in participant order.

    Takes the first item from every participant in participant order, then the
    second item from every participant, and so on, preserving each
    participant's internal item order.
    """
    interleaved: list[T] = []
    longest = max((len(items) for items in lists), default=0)
    for index in range(longest):
        for items in lists:
            if index < len(items):
                interleaved.append(items[index])
    return interleaved


def _dedupe_track_lists(lists: list[list[Track]]) -> list[list[Track]]:
    """Run ``dedupe_tracks`` in participant order, keeping provenance.

    The first occurrence of each duplicate group wins, so a higher-priority
    participant keeps its ID, while each participant's surviving tracks stay
    in their original order for round-robin interleaving.
    """
    kept: list[Track] = []
    surviving: list[list[Track]] = []
    for tracks in lists:
        updated = dedupe_tracks([*kept, *tracks])
        surviving.append(updated[len(kept) :])
        kept = updated
    return surviving


def _is_retryable_search_error(exc: BaseException) -> bool:
    """Return whether a search failure is a transient connection/DNS error."""
    if isinstance(exc, TimeoutError):
        return False
    # The service layer must not import httpx (architecture check), so detect
    # httpx transport errors structurally via the exception MRO.
    mro_names = {cls.__name__ for cls in type(exc).__mro__}
    if "TimeoutException" in mro_names:
        return False
    return isinstance(exc, OSError) or "TransportError" in mro_names


class ProviderUnavailableError(RuntimeError):
    """Every aggregation participant failed."""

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

    def _resolve_provider_info(self, track_id: str) -> tuple[MusicProvider, str, bool]:
        """Resolve an ID and report whether it is a bare upstream ID."""
        provider, external_id, is_bare = resolve_provider_id(
            track_id, self._registry, strip_track_kind=True
        )
        logger.debug(
            "provider_resolved",
            requested_id=track_id,
            provider=provider.id,
            default=is_bare,
        )
        return provider, external_id, is_bare

    def _resolve_provider(self, track_id: str) -> tuple[MusicProvider, str]:
        """Extract the provider and external_id from a composite or bare ID.

        A canonical ``song:``/``track:`` kind segment is stripped from the
        external ID. Bare IDs route to the default provider here; callers that
        should try fallback providers use :meth:`_resolve_provider_info`.
        """
        provider, external_id, _is_bare = self._resolve_provider_info(track_id)
        return provider, external_id

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        """Full-text search across all aggregation participants in parallel.

        Results are interleaved round-robin across participants in participant
        order (participant 1's first result, participant 2's first result, ...,
        then each participant's second result). Duplicate tracks are collapsed
        first-occurrence-wins in participant order, then the first ``limit``
        are returned. A single participant returns its own order unchanged. A
        failed provider is skipped with a warning. Participants follow
        ADR-0034: every ``search_target`` provider plus the default provider
        always included in configuration order.
        """
        targets = self._aggregation_participants()
        if not targets:
            return []

        outcomes = await asyncio.gather(
            *(
                self._search_target(provider, query, limit=limit)
                for provider in targets
            ),
            return_exceptions=True,
        )

        track_lists: list[list[Track]] = []
        failures: list[str] = []
        for provider, outcome in zip(targets, outcomes, strict=True):
            if isinstance(outcome, BaseException):
                failures.append(provider.id)
                continue
            track_lists.append(outcome)
        self._raise_if_all_failed(failures, len(targets))

        # A single search-target provider returns its own order unchanged.
        if len(targets) > 1:
            track_lists = _dedupe_track_lists(track_lists)
        tracks = _round_robin_interleave(track_lists)
        return await self._overlay_stored_facts(tracks[:limit])

    async def search_all(
        self,
        query: str,
        *,
        limit: int = 20,
        artist_count: int = 10,
        album_count: int = 10,
        song_offset: int = 0,
        artist_offset: int = 0,
        album_offset: int = 0,
        music_folder_ids: Iterable[str] | None = None,
    ) -> SearchResult:
        """Full-text search across all aggregation participants in parallel.

        Tracks/artists/albums are interleaved round-robin across participants
        in participant order and then truncated to the respective limits.
        Duplicates are collapsed for tracks only (ADR 0007 §4), with the first
        occurrence in participant order winning; artists and albums are left
        untouched. A single participant returns its own order unchanged.
        Offsets are forwarded only to providers declaring ``SEARCH_OFFSETS``;
        other providers keep the legacy ``search_all`` call and ignore offsets.
        Participants follow ADR-0034: every ``search_target`` provider plus the
        default provider always included in configuration order.
        When ``music_folder_ids`` is provided, only matching registered
        providers participate (music folder ids are provider ids).
        """
        targets = self._aggregation_participants(music_folder_ids)
        if not targets:
            return SearchResult()

        search_started = time.perf_counter()
        provider_durations: dict[str, float] = {}

        async def _timed_search_all_target(provider: MusicProvider) -> SearchResult:
            started = time.perf_counter()
            try:
                return await self._search_all_target(
                    provider,
                    query,
                    limit=limit,
                    artist_count=artist_count,
                    album_count=album_count,
                    song_offset=song_offset,
                    artist_offset=artist_offset,
                    album_offset=album_offset,
                )
            finally:
                provider_durations[provider.id] = round(
                    (time.perf_counter() - started) * 1000, 1
                )

        outcomes = await asyncio.gather(
            *(_timed_search_all_target(provider) for provider in targets),
            return_exceptions=True,
        )

        track_lists: list[list[Track]] = []
        artist_lists: list[list[Artist]] = []
        album_lists: list[list[Album]] = []
        failures: list[str] = []
        providers: dict[str, dict[str, float | int]] = {}
        for provider, outcome in zip(targets, outcomes, strict=True):
            if isinstance(outcome, BaseException):
                failures.append(provider.id)
                results = 0
            else:
                track_lists.append(outcome.tracks)
                artist_lists.append(outcome.artists)
                album_lists.append(outcome.albums)
                results = (
                    len(outcome.tracks) + len(outcome.artists) + len(outcome.albums)
                )
            providers[provider.id] = {
                "duration_ms": provider_durations[provider.id],
                "results": results,
            }
        logger.debug(
            "search_all_completed",
            duration_ms=round((time.perf_counter() - search_started) * 1000, 1),
            providers=providers,
        )
        self._raise_if_all_failed(failures, len(targets))

        # A single search-target provider returns its own order unchanged.
        if len(targets) > 1:
            track_lists = _dedupe_track_lists(track_lists)
        merged = SearchResult(
            tracks=_round_robin_interleave(track_lists)[:limit],
            artists=_round_robin_interleave(artist_lists)[:artist_count],
            albums=_round_robin_interleave(album_lists)[:album_count],
        )
        merged.tracks = await self._overlay_stored_facts(merged.tracks)
        return merged

    async def _overlay_stored_facts(self, tracks: list[Track]) -> list[Track]:
        """Overlay stored local-file facts and persisted enrichment.

        Search results and track serialization must report the real
        ``file_size``/``bitrate``/``codec`` recorded for a downloaded track,
        not the provider's nominal upload claim. Persisted enrichment on the
        stored mapping is attached to ``Track.extra["enrichment"]`` when valid,
        preserving unrelated extra keys.
        """
        overlaid: list[Track] = []
        for track in tracks:
            provider_id, sep, external_id = track.id.partition(":")
            if not sep:
                overlaid.append(track)
                continue
            mapping = await self._storage.get(provider_id, external_id)
            if mapping is None:
                overlaid.append(track)
                continue
            updates: dict[str, object] = {}
            if mapping.local_path:
                if mapping.file_size is not None:
                    updates["file_size"] = mapping.file_size
                if mapping.bitrate is not None:
                    updates["bitrate"] = mapping.bitrate
                if mapping.codec:
                    updates["codec"] = mapping.codec
            enrichment = _valid_persisted_enrichment(mapping.extra)
            if enrichment is not None:
                extra = dict(track.extra)
                extra[ENRICHMENT_KEY] = enrichment
                updates["extra"] = extra
            overlaid.append(track.model_copy(update=updates) if updates else track)
        return overlaid

    async def get_hires_info(self, tracks: Iterable[Track]) -> dict[str, HiresInfo]:
        """Read optional hi-res fields for local/cached tracks by track ID."""
        unique = {track.id: track for track in tracks}
        if not unique:
            return {}
        entries = await asyncio.gather(
            *(self._hires_for_track(track) for track in unique.values())
        )
        return {
            track_id: info
            for track_id, info in zip(unique, entries, strict=True)
            if info is not None
        }

    async def _hires_for_track(self, track: Track) -> HiresInfo | None:
        path = await self._resolve_hires_path(track)
        if path is None:
            return None
        info = await asyncio.to_thread(read_audio_info, path)
        if info is None:
            return None
        if (
            info.bit_depth is None
            and info.sampling_rate is None
            and info.channel_count is None
        ):
            return None
        return HiresInfo(
            bit_depth=info.bit_depth,
            sampling_rate=info.sampling_rate,
            channel_count=info.channel_count,
        )

    async def _resolve_hires_path(self, track: Track) -> Path | None:
        if track.local_path:
            path = self._resolve_download_path(track.local_path)
            if path is not None:
                return path
        provider_id, sep, external_id = track.id.partition(":")
        if not sep:
            provider_id = track.provider
            external_id = track.id
        provider = self._registry.get(provider_id)
        resolver = getattr(provider, "resolve_audio_path", None)
        if isinstance(provider, MusicProvider) and callable(resolver):
            try:
                resolved = resolver(track.id)
            except Exception as exc:  # noqa: BLE001 - enrichment must not break responses
                logger.debug(
                    "hires_path_resolve_failed",
                    provider=provider_id,
                    track_id=track.id,
                    error=str(exc),
                )
                resolved = None
            if isinstance(resolved, Path) and resolved.is_file():
                return resolved
        mapping = await self._storage.get(provider_id, external_id)
        if mapping is None or not mapping.local_path:
            return None
        return self._resolve_download_path(mapping.local_path)

    @staticmethod
    def _resolve_download_path(local_path: str) -> Path | None:
        settings = get_settings()
        for base in (
            settings.download.persisted_dir,
            settings.download.downloads_dir,
        ):
            candidate = Path(base) / local_path
            if candidate.is_file():
                return candidate
        return None

    async def _search_target(
        self, provider: MusicProvider, query: str, *, limit: int
    ) -> list[Track]:
        """Search one provider with a timeout; error → warning and re-raise."""
        started = time.perf_counter()
        timeout = self._registry.timeout_for(provider.id)
        return await self._run_search_with_retry(
            provider,
            started,
            lambda: cast(
                Awaitable[list[Track]],
                call_metadata_timed(
                    self._registry,
                    provider,
                    "search",
                    query,
                    timeout=timeout,
                    limit=limit,
                ),
            ),
            empty_result=[],
        )

    async def _search_all_target(
        self,
        provider: MusicProvider,
        query: str,
        *,
        limit: int,
        artist_count: int,
        album_count: int,
        song_offset: int = 0,
        artist_offset: int = 0,
        album_offset: int = 0,
    ) -> SearchResult:
        """search_all for one provider with a timeout; error → warning and re-raise."""
        started = time.perf_counter()
        timeout = self._registry.timeout_for(provider.id)
        if self._declares(provider, ProviderFeature.SEARCH_OFFSETS, "search_page"):
            return await self._run_search_with_retry(
                provider,
                started,
                lambda: cast(
                    Awaitable[SearchResult],
                    call_metadata_timed(
                        self._registry,
                        provider,
                        "search_page",
                        query,
                        timeout=timeout,
                        song_count=limit,
                        song_offset=song_offset,
                        artist_count=artist_count,
                        artist_offset=artist_offset,
                        album_count=album_count,
                        album_offset=album_offset,
                    ),
                ),
                empty_result=SearchResult(),
            )
        return await self._run_search_with_retry(
            provider,
            started,
            lambda: cast(
                Awaitable[SearchResult],
                call_metadata_timed(
                    self._registry,
                    provider,
                    "search_all",
                    query,
                    timeout=timeout,
                    limit=limit,
                    artist_count=artist_count,
                    album_count=album_count,
                ),
            ),
            empty_result=SearchResult(),
        )

    async def _run_search_with_retry(
        self,
        provider: MusicProvider,
        started: float,
        attempt_fn: Callable[[], Awaitable[_T]],
        *,
        empty_result: _T,
    ) -> _T:
        """Run one provider search attempt, retrying once on transient errors."""
        for attempt in range(1, _SEARCH_RETRY_ATTEMPTS + 1):
            try:
                return await attempt_fn()
            except NotImplementedError:
                # A provider without search support contributes an empty result
                # rather than being treated as a failure (ADR-0034 section 3).
                return empty_result
            except Exception as exc:
                if attempt < _SEARCH_RETRY_ATTEMPTS and (
                    _is_retryable_search_error(exc)
                ):
                    logger.debug(
                        "search_provider_retry",
                        provider=provider.id,
                        error=str(exc) or type(exc).__name__,
                        error_type=type(exc).__name__,
                        attempt=attempt,
                    )
                    await asyncio.sleep(_SEARCH_RETRY_DELAY_SECONDS)
                    continue
                self._log_search_failure(provider.id, exc, started)
                raise
        raise AssertionError("unreachable")  # pragma: no cover

    @staticmethod
    def _declares(
        provider: MusicProvider, feature: ProviderFeature, method: str
    ) -> bool:
        """Return whether *provider* declares *feature* and defines *method*."""
        capabilities: object = getattr(provider, "capabilities", frozenset())
        if not isinstance(capabilities, Iterable) or feature not in capabilities:
            return False
        base_method = getattr(MusicProvider, method, None)
        provider_method = getattr(type(provider), method, None)
        if provider_method is not None and provider_method is not base_method:
            return True
        return method in getattr(provider, "__dict__", {})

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
        """Report an error to the client only if every participant failed."""
        if failures and len(failures) == total:
            raise ProviderUnavailableError(failures)

    async def _get_track_from(
        self, provider: MusicProvider, external_id: str
    ) -> Track | None:
        """Fetch one track from a specific provider (storage cache first)."""
        started = time.perf_counter()
        found = False
        try:
            cached = await self._storage.get(provider.id, external_id)
            if cached:
                logger.debug(
                    "cache_hit",
                    provider=provider.id,
                    external_id=external_id,
                    cache="metadata",
                )
                # Convert TrackMapping to Track
                found = True
                return self._mapping_to_track(cached, provider.id)

            logger.debug(
                "cache_miss",
                provider=provider.id,
                external_id=external_id,
                cache="metadata",
            )
            # Not in the cache — go to the provider
            track = cast(
                Track | None,
                await call_metadata(self._registry, provider, "get_track", external_id),
            )
            found = track is not None
            return track
        finally:
            logger.debug(
                "get_track_completed",
                provider=provider.id,
                external_id=external_id,
                found=found,
                duration_ms=round((time.perf_counter() - started) * 1000, 1),
            )

    async def get_track(self, track_id: str) -> Track | None:
        """Get a track by composite ID or bare upstream ID.

        Prefixed IDs route only to the named provider. Bare IDs probe the
        default provider first, then the remaining providers in registration
        order; the first match wins. If no provider resolves a bare ID, the
        endpoint's normal "Song not found" result is returned.
        """
        provider, external_id, is_bare = self._resolve_provider_info(track_id)
        if not is_bare:
            return await self._get_track_from(provider, external_id)

        candidates = [provider, *fallback_providers(self._registry, provider)]
        for candidate in candidates:
            try:
                track = await self._get_track_from(candidate, external_id)
            except Exception as exc:  # noqa: BLE001 - bare IDs probe every provider
                logger.debug(
                    "bare_id_probe_failed",
                    requested_id=track_id,
                    provider=candidate.id,
                    operation="get_track",
                    error=str(exc),
                )
                continue
            if track is not None:
                if candidate is not provider:
                    logger.debug(
                        "provider_resolved",
                        requested_id=track_id,
                        provider=candidate.id,
                        default=False,
                        fallback=True,
                    )
                return track
        return None

    async def find_track_by_artist_title(self, artist: str, title: str) -> Track | None:
        """Find a stored library track matching artist/title with a local path.

        Exact case-insensitive match on artist and title; returns the first
        match that has a ``local_path`` (so a ``.lrc`` sidecar can exist next
        to it). Never calls a provider — storage only.
        """
        if not artist or not title:
            return None
        mappings = await self._storage.search(artist=artist, query=title, limit=50)
        artist_fold = artist.casefold()
        title_fold = title.casefold()
        for mapping in mappings:
            if (
                mapping.artist.casefold() == artist_fold
                and mapping.title.casefold() == title_fold
                and mapping.local_path
            ):
                return self._mapping_to_track(mapping, mapping.provider)
        return None

    async def get_album(self, album_id: str) -> Album | None:
        """Get an album by composite ID."""
        provider, external_id = self._resolve_provider(album_id)
        return cast(
            Album | None,
            await call_metadata(
                self._registry,
                provider,
                "get_album",
                self._strip_entity_prefix(external_id, "album"),
            ),
        )

    async def get_artist(self, artist_id: str) -> Artist | None:
        """Get an artist by composite ID."""
        provider, external_id = self._resolve_provider(artist_id)
        return cast(
            Artist | None,
            await call_metadata(
                self._registry,
                provider,
                "get_artist",
                self._strip_entity_prefix(external_id, "artist"),
            ),
        )

    @staticmethod
    def _strip_entity_prefix(external_id: str, kind: str) -> str:
        prefix = f"{kind}:"
        return (
            external_id[len(prefix) :]
            if external_id.startswith(prefix)
            else external_id
        )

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
        if external_id.startswith("folder:"):
            return await self._folder_directory(provider, dir_id, external_id[7:])
        if external_id.startswith("album:"):
            return await self._album_directory(provider, dir_id, external_id[6:])
        if external_id.startswith("artist:"):
            return await self._artist_directory(provider, dir_id, external_id[7:])
        if external_id == "root":
            return await self._root_directory(provider, dir_id)

        # Untyped IDs ("provider:external_id") are accepted for clients that
        # still hold raw upstream IDs (for example from a relayed getArtists).
        album = await self._lookup_untyped_album(provider, external_id)
        if album is not None:
            return self._album_result(provider, dir_id, album)
        artist = await self._lookup_untyped_artist(provider, external_id)
        if artist is not None:
            return await self._artist_result(provider, dir_id, external_id, artist)
        return None

    async def _album_directory(
        self, provider: MusicProvider, dir_id: str, external_id: str
    ) -> Directory | None:
        album = cast(
            Album | None,
            await call_metadata(self._registry, provider, "get_album", external_id),
        )
        if not album:
            return None
        return self._album_result(provider, dir_id, album)

    def _album_result(
        self, provider: MusicProvider, dir_id: str, album: Album
    ) -> Directory:
        return Directory(
            id=dir_id,
            name=album.title,
            parent=self._artist_dir_id(provider.id, album.artist_id),
            children=album.tracks,
        )

    async def _artist_directory(
        self, provider: MusicProvider, dir_id: str, external_id: str
    ) -> Directory | None:
        artist = cast(
            Artist | None,
            await call_metadata(self._registry, provider, "get_artist", external_id),
        )
        if not artist:
            return None
        return await self._artist_result(provider, dir_id, external_id, artist)

    async def _artist_result(
        self,
        provider: MusicProvider,
        dir_id: str,
        external_id: str,
        artist: Artist,
    ) -> Directory:
        if artist.albums:
            albums = sorted(
                artist.albums, key=lambda a: ((a.year or 0), a.title.casefold())
            )
            degraded = False
        else:
            albums, degraded = await self._get_artist_albums(
                provider, external_id, artist.name
            )
        return Directory(
            id=dir_id,
            name=artist.name,
            parent=f"{provider.id}:root",
            cover_url=artist.cover_url,
            album_count=artist.album_count,
            roles=artist.roles,
            sort_name=artist.sort_name,
            musicbrainz_id=artist.musicbrainz_id,
            artist_image_url=artist.artist_image_url,
            degraded=degraded,
            subdirectories=[
                Directory(
                    id=self._album_dir_id(album.id),
                    name=album.title,
                    parent=dir_id,
                    artist=album.artist or artist.name,
                    cover_url=album.cover_url,
                    year=album.year,
                )
                for album in albums
            ],
        )

    async def _folder_directory(
        self, provider: MusicProvider, dir_id: str, node: str
    ) -> Directory | None:
        """Resolve a provider-driven virtual folder node."""
        getter = getattr(provider, "get_folder", None)
        if not callable(getter):
            return None
        try:
            data = await getter(node)
        except Exception as exc:  # noqa: BLE001 - a broken node is an empty folder
            logger.warning(
                "folder_lookup_failed",
                provider=provider.id,
                node=node,
                error=str(exc),
            )
            return None
        if not data:
            return None
        subdirectories = [
            Directory(
                id=f"{provider.id}:folder:{folder.get('id')}",
                name=str(folder.get("name") or folder.get("id")),
                parent=dir_id,
            )
            for folder in data.get("folders") or []
            if isinstance(folder, dict) and folder.get("id")
        ]
        for album in data.get("albums") or []:
            subdirectories.append(
                Directory(
                    id=self._album_dir_id(album.id),
                    name=album.title,
                    parent=dir_id,
                    artist=album.artist,
                    cover_url=album.cover_url,
                    year=album.year,
                )
            )
        return Directory(
            id=dir_id,
            name=str(data.get("name") or node),
            subdirectories=subdirectories,
            children=list(data.get("tracks") or []),
        )

    async def _root_directory(self, provider: MusicProvider, dir_id: str) -> Directory:
        if callable(getattr(provider, "get_folder", None)):
            folder = await self._folder_directory(provider, dir_id, "root")
            if folder is not None:
                return folder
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

    async def _lookup_untyped_album(
        self, provider: MusicProvider, external_id: str
    ) -> Album | None:
        try:
            album = cast(
                Album | None,
                await call_metadata(self._registry, provider, "get_album", external_id),
            )
        except Exception as exc:  # noqa: BLE001 - not-found falls back to artist lookup
            if getattr(exc, "code", None) != 70:
                raise
            logger.debug(
                "get_music_directory_untyped_album_missed",
                provider=provider.id,
                directory_id=external_id,
            )
            return None
        if album is None or not self._entity_matches(
            album.id, provider.id, "album", external_id
        ):
            return None
        return album

    async def _lookup_untyped_artist(
        self, provider: MusicProvider, external_id: str
    ) -> Artist | None:
        try:
            artist = cast(
                Artist | None,
                await call_metadata(
                    self._registry, provider, "get_artist", external_id
                ),
            )
        except Exception as exc:  # noqa: BLE001 - not-found falls back to None
            if getattr(exc, "code", None) != 70:
                raise
            logger.debug(
                "get_music_directory_untyped_artist_missed",
                provider=provider.id,
                directory_id=external_id,
            )
            return None
        if artist is None or not self._entity_matches(
            artist.id, provider.id, "artist", external_id
        ):
            return None
        return artist

    @staticmethod
    def _entity_matches(
        entity_id: object, provider_id: str, kind: str, external_id: str
    ) -> bool:
        if not isinstance(entity_id, str):
            return False
        value = entity_id.removeprefix(f"{provider_id}:")
        prefix = f"{kind}:"
        if value.startswith(prefix):
            value = value[len(prefix) :]
        return value == external_id

    @staticmethod
    def _artist_dir_id(provider_id: str, artist_id: str | None) -> str | None:
        """Composite directory ID for an artist from a possibly composite artist_id."""
        if not artist_id:
            return None
        value = (
            artist_id
            if artist_id.startswith(f"{provider_id}:")
            else f"{provider_id}:{artist_id}"
        )
        return canonical_entity_id(value, "artist")

    @staticmethod
    def _album_dir_id(album_id: str) -> str:
        """Composite directory ID for an album."""
        return canonical_entity_id(album_id, "album")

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
                batch = cast(
                    list[Album],
                    await call_metadata(
                        self._registry,
                        provider,
                        "get_album_list",
                        list_type,
                        size=size,
                        offset=offset,
                    ),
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
        self,
        provider: MusicProvider | None = None,
        *,
        music_folder_ids: Iterable[str] | None = None,
    ) -> list[ArtistIndex]:
        """Artist index (for getIndexes), grouped by first letter.

        Non-Latin letters and digits go to the "#" group. Name duplicates are
        collapsed. When no provider is passed, artists are aggregated across
        all artist-listing providers. Provider errors are logged and an empty
        list is returned.
        When ``music_folder_ids`` is provided, only matching registered
        providers (music folder ids are provider ids) contribute.
        """
        if music_folder_ids is not None:
            wanted = set(music_folder_ids)
            if wanted:
                providers = [p for p in self._registry.all() if p.id in wanted]
                if not providers:
                    return []
                return self._group_artists(
                    await self._collect_provider_artists(providers)
                )

        if provider is not None:
            providers = [provider]
        else:
            providers = self._artist_participants()
        if not providers:
            return []
        return self._group_artists(await self._collect_provider_artists(providers))

    async def _collect_provider_artists(
        self, providers: Iterable[MusicProvider]
    ) -> list[Artist]:
        artist_lists = await asyncio.gather(
            *(self._get_provider_index(provider) for provider in providers)
        )
        return [artist for artists in artist_lists for artist in artists]

    async def _get_provider_index(self, provider: MusicProvider) -> list[Artist]:
        try:
            return cast(
                list[Artist],
                await call_metadata(self._registry, provider, "get_all_artists"),
            )
        except Exception as exc:  # noqa: BLE001 - one provider's index failure must not abort indexing
            logger.warning("get_indexes_failed", provider=provider.id, error=str(exc))
            return []

    def _artist_participants(
        self, music_folder_ids: Iterable[str] | None = None
    ) -> list[MusicProvider]:
        """Deprecated alias for :meth:`_aggregation_participants`."""
        return self._aggregation_participants(music_folder_ids)

    def _aggregation_participants(
        self, music_folder_ids: Iterable[str] | None = None
    ) -> list[MusicProvider]:
        """Providers that contribute to aggregated endpoints (ADR-0034).

        Enabled and loaded ``search_target`` providers in registration order,
        plus the default provider always included in its registration order
        position. With no search-target provider this falls back to
        default-only; with no loaded provider it is empty.
        Used by getArtists/getAlbumArtists, search/search2/search3 and
        getAlbumList/getAlbumList2.
        When ``music_folder_ids`` is provided, the participants are restricted
        to the registered providers whose id is in that set.
        """
        providers = self._registry.all()
        if not providers:
            return []
        if music_folder_ids is not None:
            wanted = set(music_folder_ids)
            if wanted:
                return [provider for provider in providers if provider.id in wanted]
        search_ids = {provider.id for provider in self._registry.search_targets()}
        default = self._registry.get_default()
        default_id = default.id if default is not None else None
        return [
            provider
            for provider in providers
            if provider.id in search_ids or provider.id == default_id
        ]

    async def get_album_list(
        self,
        list_type: str,
        *,
        size: int = 10,
        offset: int = 0,
        from_year: int | None = None,
        to_year: int | None = None,
        music_folder_ids: Iterable[str] | None = None,
    ) -> list[Album]:
        """Aggregate getAlbumList/getAlbumList2 entries across participants.

        Participants follow ADR-0034: enabled and loaded ``search_target``
        providers in registration order plus the default provider always
        included in its configuration-order position. The same ``size`` and
        ``offset`` are forwarded to every participant. Results are deduplicated
        by exact canonical album id (first occurrence in participant order
        wins), then interleaved round-robin across participants in participant
        order, and truncated to ``size`` after interleaving. A single
        participant keeps its own order unchanged. With no loaded provider the
        result is empty.
        When ``music_folder_ids`` is provided, only matching registered
        providers participate (music folder ids are provider ids).
        """
        albums, _ = await self._get_album_list_with_failures(
            list_type,
            size=size,
            offset=offset,
            from_year=from_year,
            to_year=to_year,
            music_folder_ids=music_folder_ids,
        )
        return albums

    async def _get_album_list_with_failures(
        self,
        list_type: str,
        *,
        size: int = 10,
        offset: int = 0,
        from_year: int | None = None,
        to_year: int | None = None,
        music_folder_ids: Iterable[str] | None = None,
    ) -> tuple[list[Album], list[str]]:
        """Aggregate album lists and report failed participant ids."""
        participants = self._aggregation_participants(music_folder_ids)
        if not participants:
            return [], []

        outcomes = await asyncio.gather(
            *(
                self._fetch_album_list(
                    provider,
                    list_type,
                    size=size,
                    offset=offset,
                    from_year=from_year,
                    to_year=to_year,
                )
                for provider in participants
            ),
            return_exceptions=True,
        )

        album_lists: list[list[Album]] = []
        seen: set[str] = set()
        failures: list[str] = []
        for provider, outcome in zip(participants, outcomes, strict=True):
            if isinstance(outcome, BaseException):
                failures.append(provider.id)
                continue
            unique: list[Album] = []
            for album in outcome:
                canonical_id = canonical_entity_id(album.id, "album")
                if canonical_id in seen:
                    continue
                seen.add(canonical_id)
                unique.append(album)
            album_lists.append(unique)

        self._raise_if_all_failed(failures, len(participants))
        albums = _round_robin_interleave(album_lists)
        return albums[: max(size, 0)], failures

    async def get_genres(self) -> list[GenreSummary]:
        """Aggregated genres (getGenres) derived from the album list.

        Collects albums through the existing aggregated album-list path
        (alphabeticalByName, large size) and groups them by casefolded genre.
        Results from a fully successful aggregation (no provider failures) are
        cached in the storage metadata cache for ``storage.metadata_cache_ttl``
        seconds (a non-positive TTL disables the cache). Partial failures are
        not cached so the next call retries. Repeated calls and warm restarts
        within the TTL avoid the provider fan-out; a cold miss remains bound by
        provider latency.
        """
        ttl_seconds = get_settings().storage.metadata_cache_ttl
        if ttl_seconds > 0:
            cached = await self._storage.cache_get(
                _AGGREGATE_CACHE_PROVIDER,
                _GENRE_CACHE_ENTITY_TYPE,
                _GENRE_CACHE_EXTERNAL_ID,
            )
            if cached is not None:
                genres = _decode_genre_cache(cached)
                if genres is not None:
                    return genres
                logger.debug("get_genres_cache_invalid")
        albums, failures = await self._get_album_list_with_failures(
            "alphabeticalByName", size=GENRE_ALBUM_LIST_SIZE, offset=0
        )
        genres = aggregate_genres(albums)
        if ttl_seconds > 0 and not failures:
            await self._storage.cache_set(
                _AGGREGATE_CACHE_PROVIDER,
                _GENRE_CACHE_ENTITY_TYPE,
                _GENRE_CACHE_EXTERNAL_ID,
                _encode_genre_cache(genres),
                ttl_seconds,
            )
        return genres

    async def get_albums_by_genre(
        self,
        genre: str | None,
        *,
        size: int = 10,
        offset: int = 0,
        music_folder_ids: Iterable[str] | None = None,
    ) -> list[Album]:
        """Albums whose genre matches case-insensitively (byGenre list type).

        Uses the same aggregated alphabeticalByName album list as get_genres,
        preserving title order, then applies offset/size slicing. A missing or
        blank genre returns an empty list.
        """
        if genre is None or not genre.strip():
            return []
        albums = await self.get_album_list(
            "alphabeticalByName",
            size=GENRE_ALBUM_LIST_SIZE,
            offset=0,
            music_folder_ids=music_folder_ids,
        )
        wanted = genre.casefold()
        matched = [
            album
            for album in albums
            if album.genre is not None and album.genre.casefold() == wanted
        ]
        start = max(offset, 0)
        end = start + max(size, 0)
        return matched[start:end]

    async def _fetch_album_list(
        self,
        provider: MusicProvider,
        list_type: str,
        *,
        size: int,
        offset: int,
        from_year: int | None,
        to_year: int | None,
    ) -> list[Album]:
        timeout = self._registry.timeout_for(provider.id)
        try:
            if list_type == "byYear" and self._declares(
                provider, ProviderFeature.ALBUM_LIST_BY_YEAR, "get_album_list_by_year"
            ):
                albums = cast(
                    list[Album],
                    await call_metadata_timed(
                        self._registry,
                        provider,
                        "get_album_list_by_year",
                        timeout=timeout,
                        from_year=from_year,
                        to_year=to_year,
                        size=size,
                        offset=offset,
                    ),
                )
            else:
                albums = cast(
                    list[Album],
                    await call_metadata_timed(
                        self._registry,
                        provider,
                        "get_album_list",
                        list_type,
                        timeout=timeout,
                        size=size,
                        offset=offset,
                    ),
                )
        except NotImplementedError:
            # A provider without album listing support is an empty result, not
            # a failure (ADR-0034 section 3).
            return []
        except Exception as exc:  # noqa: BLE001 - one provider's failure is skipped
            logger.warning(
                "get_album_list_provider_failed",
                provider=provider.id,
                list_type=list_type,
                error=str(exc) or type(exc).__name__,
                error_type=type(exc).__name__,
            )
            raise
        return albums

    async def get_artists(
        self, *, music_folder_ids: Iterable[str] | None = None
    ) -> list[ArtistIndex]:
        """Aggregated ID3 artist index (getArtists), grouped by first letter.

        Uses the shared cross-provider aggregation helper (ADR-0034).
        """
        return await self._aggregated_artists(
            album_artists=False, music_folder_ids=music_folder_ids
        )

    async def get_album_artists(
        self, *, music_folder_ids: Iterable[str] | None = None
    ) -> list[ArtistIndex]:
        """Aggregated ID3 album artist index (getAlbumArtists).

        Applies the albumartist role filter per provider before the
        cross-provider merge. Providers that supply no ``roles`` metadata keep
        their full list (ADR-0033 section 5 deviation).
        """
        return await self._aggregated_artists(
            album_artists=True, music_folder_ids=music_folder_ids
        )

    async def _aggregated_artists(
        self, *, album_artists: bool, music_folder_ids: Iterable[str] | None = None
    ) -> list[ArtistIndex]:
        """Aggregate artist indexes across participants with failure isolation.

        Unfiltered results from a fully successful aggregation (no provider
        failures) are cached in the SQLite metadata cache for
        ``storage.metadata_cache_ttl`` seconds. A non-positive TTL disables the
        cache; partial failures are returned but not cached so the next call
        retries, and all-provider failure still raises. Invalidation is
        TTL-based because artist data comes from provider APIs (upstream library
        changes); no local mutation endpoint changes artist lists.
        """
        participants = self._aggregation_participants(music_folder_ids)
        if not participants:
            return []
        cache_entity_type = (
            _ALBUM_ARTIST_CACHE_ENTITY_TYPE
            if album_artists
            else _ARTIST_CACHE_ENTITY_TYPE
        )
        cacheable = music_folder_ids is None
        ttl_seconds = get_settings().storage.metadata_cache_ttl
        if cacheable and ttl_seconds > 0:
            cached = await self._storage.cache_get(
                _AGGREGATE_CACHE_PROVIDER,
                cache_entity_type,
                _ARTIST_CACHE_EXTERNAL_ID,
            )
            if cached is not None:
                indexes = _decode_artist_cache(cached)
                if indexes is not None:
                    return indexes
                logger.debug("get_artists_cache_invalid")

        outcomes = await asyncio.gather(
            *(
                self._fetch_artist_list(provider, album_artists=album_artists)
                for provider in participants
            ),
            return_exceptions=True,
        )

        merged: list[Artist] = []
        seen: set[str] = set()
        failures: list[str] = []
        for provider, outcome in zip(participants, outcomes, strict=True):
            if isinstance(outcome, BaseException):
                failures.append(provider.id)
                continue
            for artist in outcome:
                canonical_id = canonical_entity_id(artist.id, "artist")
                if canonical_id in seen:
                    continue
                seen.add(canonical_id)
                merged.append(artist)

        self._raise_if_all_failed(failures, len(participants))
        indexes = self._group_aggregated_artists(merged)
        if cacheable and ttl_seconds > 0 and not failures:
            await self._storage.cache_set(
                _AGGREGATE_CACHE_PROVIDER,
                cache_entity_type,
                _ARTIST_CACHE_EXTERNAL_ID,
                _encode_artist_cache(indexes),
                ttl_seconds,
            )
        return indexes

    async def _fetch_artist_list(
        self, provider: MusicProvider, *, album_artists: bool
    ) -> list[Artist]:
        timeout = self._registry.timeout_for(provider.id)
        try:
            artists = cast(
                list[Artist],
                await call_metadata_timed(
                    self._registry,
                    provider,
                    "get_all_artists",
                    timeout=timeout,
                ),
            )
        except NotImplementedError:
            # A provider without artist listing support contributes an empty
            # list rather than being treated as a failure (ADR-0034 section 3).
            return []
        except Exception as exc:  # noqa: BLE001 - one provider's failure is skipped
            logger.warning(
                "get_artists_provider_failed",
                provider=provider.id,
                error=str(exc) or type(exc).__name__,
                error_type=type(exc).__name__,
            )
            raise

        if not album_artists:
            return artists
        return [
            artist
            for artist in artists
            if not artist.roles
            or any(role.casefold() == "albumartist" for role in artist.roles)
        ]

    @staticmethod
    def _group_aggregated_artists(artists: list[Artist]) -> list[ArtistIndex]:
        """Group aggregated artists by first letter with ADR-0034 ordering."""
        groups: dict[str, list[Artist]] = {}
        for artist in artists:
            first = artist.name.strip()[:1].upper()
            letter = first if first.isascii() and first.isalpha() else "#"
            groups.setdefault(letter, []).append(artist)

        indexes: list[ArtistIndex] = []
        for name in sorted(groups):
            group = sorted(
                groups[name],
                key=lambda a: (
                    a.name.casefold(),
                    canonical_entity_id(a.id, "artist"),
                ),
            )
            indexes.append(ArtistIndex(name=name, artists=group))
        return indexes

    async def get_library_last_modified(
        self, provider: MusicProvider | None = None
    ) -> str | None:
        """Return the selected provider's optional last-modified timestamp.

        Consumes the internal optional ``get_library_last_modified`` hook
        defensively with ``getattr``; the hook is not part of the
        ``MusicProvider`` ABC or plugin_api v1.0. Missing hooks and hook
        failures fall back to ``None`` with a warning.
        """
        provider = provider or self._registry.get_default()
        if provider is None:
            return None
        hook = getattr(provider, "get_library_last_modified", None)
        if not callable(hook):
            return None
        try:
            value = cast(
                object,
                await call_metadata(
                    self._registry, provider, "get_library_last_modified"
                ),
            )
        except Exception as exc:  # noqa: BLE001 - scan metadata must not fail indexes
            logger.warning(
                "get_library_last_modified_failed",
                provider=provider.id,
                error=str(exc),
            )
            return None
        return value if isinstance(value, str) and value else None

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

    @staticmethod
    def _has_capability(
        provider: MusicProvider | None, feature: ProviderFeature
    ) -> bool:
        if provider is None:
            return False
        capabilities: object = getattr(provider, "capabilities", frozenset())
        if not isinstance(capabilities, frozenset):
            return False
        return feature in capabilities

    def _resolve_provider_optional(
        self, item_id: str
    ) -> tuple[MusicProvider | None, str, str]:
        """Resolve a composite ID, allowing providers absent from the registry.

        Absent providers keep the local-flags behaviour (no capability).
        """
        if ":" in item_id:
            provider_id, external_id = item_id.split(":", 1)
            return self._registry.get(provider_id), provider_id, external_id
        provider = self._registry.get_default()
        if provider is None:
            raise ValueError("No providers available")
        return provider, provider.id, item_id

    def _resolve_collection(
        self, collection_id: str, kind: str
    ) -> tuple[MusicProvider | None, str]:
        provider, _provider_id, external_id = self._resolve_provider_optional(
            collection_id
        )
        prefix = f"{kind}:"
        if external_id.startswith(prefix):
            external_id = external_id[len(prefix) :]
        return provider, external_id

    async def star_track(self, track_id: str) -> None:
        """Star a track upstream when supported, then in the local flags table."""
        provider, provider_id, external_id = self._resolve_provider_optional(track_id)
        if provider is not None and self._has_capability(
            provider, ProviderFeature.STARRED
        ):
            await call_provider(self._registry, provider, "star", external_id)
        await self._storage.star_track(provider_id, external_id)
        await self.promote_if_needed(provider_id, external_id)

    async def unstar_track(self, track_id: str) -> None:
        """Unstar a track upstream when supported, then locally."""
        provider, provider_id, external_id = self._resolve_provider_optional(track_id)
        if provider is not None and self._has_capability(
            provider, ProviderFeature.STARRED
        ):
            await call_provider(self._registry, provider, "unstar", external_id)
        await self._storage.update_flags(provider_id, external_id, starred=False)

    async def star_album(self, album_id: str) -> None:
        """Star an album upstream; never write an album id into tracks/flags."""
        provider, external_id = self._resolve_collection(album_id, "album")
        if provider is None or not self._has_capability(
            provider, ProviderFeature.STARRED
        ):
            return
        try:
            await call_provider(self._registry, provider, "star_album", external_id)
        except UnsupportedOperation:
            logger.info("star_album_unsupported", provider=provider.id)

    async def unstar_album(self, album_id: str) -> None:
        """Unstar an album upstream; never write an album id into tracks/flags."""
        provider, external_id = self._resolve_collection(album_id, "album")
        if provider is None or not self._has_capability(
            provider, ProviderFeature.STARRED
        ):
            return
        try:
            await call_provider(self._registry, provider, "unstar_album", external_id)
        except UnsupportedOperation:
            logger.info("unstar_album_unsupported", provider=provider.id)

    async def star_artist(self, artist_id: str) -> None:
        """Star an artist upstream; never write an artist id into tracks/flags."""
        provider, external_id = self._resolve_collection(artist_id, "artist")
        if provider is None or not self._has_capability(
            provider, ProviderFeature.STARRED
        ):
            return
        try:
            await call_provider(self._registry, provider, "star_artist", external_id)
        except UnsupportedOperation:
            logger.info("star_artist_unsupported", provider=provider.id)

    async def unstar_artist(self, artist_id: str) -> None:
        """Unstar an artist upstream; never write an artist id into tracks/flags."""
        provider, external_id = self._resolve_collection(artist_id, "artist")
        if provider is None or not self._has_capability(
            provider, ProviderFeature.STARRED
        ):
            return
        try:
            await call_provider(self._registry, provider, "unstar_artist", external_id)
        except UnsupportedOperation:
            logger.info("unstar_artist_unsupported", provider=provider.id)

    async def set_rating(self, track_id: str, rating: int) -> None:
        """Set a rating upstream when supported, then in the local flags table."""
        provider, provider_id, external_id = self._resolve_provider_optional(track_id)
        if provider is not None and self._has_capability(
            provider, ProviderFeature.RATINGS
        ):
            await call_provider(
                self._registry, provider, "set_rating", external_id, rating
            )
        await self._storage.update_flags(provider_id, external_id, rating=rating)
        await self.promote_if_needed(provider_id, external_id)

    async def scrobble(
        self,
        track_id: str,
        *,
        played_at: str,
        submission: bool = True,
        time: int | None = None,
    ) -> None:
        """Proxy a scrobble when supported and record the play locally."""
        provider, provider_id, external_id = await self._resolve_scrobble_target(
            track_id
        )
        if provider is not None and self._has_capability(
            provider, ProviderFeature.RATINGS
        ):
            await call_provider(
                self._registry,
                provider,
                "scrobble",
                external_id,
                submission=submission,
                time=time,
            )
        await self._storage.record_play(provider_id, external_id, played_at)

    async def _resolve_scrobble_target(
        self, track_id: str
    ) -> tuple[MusicProvider | None, str, str]:
        """Resolve a scrobble ID using the same bare-ID rule as getSong.

        Prefixed IDs keep their exact provider (or absent-provider local
        behaviour) with a ``song:``/``track:`` kind stripped. Bare IDs probe
        providers in deterministic order; an unresolved bare ID stays lenient
        and records against the default provider.
        """
        if ":" in track_id:
            prefix, remainder = track_id.split(":", 1)
            provider = self._registry.get(prefix)
            if provider is not None or prefix not in ENTITY_KINDS:
                return provider, prefix, strip_track_kind_segment(remainder)

        external_id = strip_track_kind_segment(track_id)
        default = self._registry.get_default()
        if default is None:
            prefix, remainder = track_id.split(":", 1)
            return None, prefix, strip_track_kind_segment(remainder)
        candidates = [default, *fallback_providers(self._registry, default)]
        for candidate in candidates:
            try:
                track = await self._get_track_from(candidate, external_id)
            except Exception as exc:  # noqa: BLE001 - scrobble is always lenient
                logger.debug(
                    "bare_id_probe_failed",
                    requested_id=track_id,
                    provider=candidate.id,
                    operation="get_track",
                    error=str(exc),
                )
                continue
            if track is not None:
                return candidate, candidate.id, external_id
        return default, default.id, external_id

    @staticmethod
    def _local_album(mapping: AlbumMapping) -> Album:
        return Album(
            id=f"{mapping.provider}:album:{mapping.external_id}",
            provider=mapping.provider,
            title=mapping.title,
            artist=mapping.artist,
            artist_id=(
                f"{mapping.provider}:artist:{mapping.artist_id}"
                if mapping.artist_id
                else None
            ),
            year=mapping.year,
            genre=mapping.genre,
            cover_url=_qualify_cover(mapping.provider, mapping.cover_url),
            track_count=mapping.track_count,
            duration_seconds=mapping.duration_seconds or 0,
            created=mapping.created_at,
            changed=mapping.updated_at,
        )

    @staticmethod
    def _local_artist(mapping: ArtistMapping) -> Artist:
        return Artist(
            id=f"{mapping.provider}:artist:{mapping.external_id}",
            provider=mapping.provider,
            name=mapping.name,
            cover_url=_qualify_cover(mapping.provider, mapping.cover_url),
            album_count=mapping.album_count,
            track_count=mapping.track_count,
            created=mapping.created_at,
            changed=mapping.updated_at,
        )

    def _upstream_album(self, provider_id: str, album: Album) -> Album:
        artist_id = (
            canonical_entity_id(album.artist_id, "artist")
            if album.artist_id is not None
            else None
        )
        return album.model_copy(
            update={
                "id": canonical_entity_id(album.id, "album"),
                "artist_id": artist_id,
            }
        )

    def _upstream_artist(self, provider_id: str, artist: Artist) -> Artist:
        return artist.model_copy(
            update={"id": canonical_entity_id(artist.id, "artist")}
        )

    async def _fetch_starred(self, provider: MusicProvider) -> SearchResult:
        return cast(
            SearchResult,
            await call_metadata(self._registry, provider, "get_starred_all"),
        )

    async def get_starred(self) -> SearchResult:
        """Starred tracks/albums/artists from upstream providers plus local flags.

        STARRED providers are queried in parallel; results are merged in
        registry order with first-occurrence-wins deduplication. A failed
        provider is skipped with a warning, and local flags are always included
        even when every provider fails.
        """
        result = SearchResult()
        seen_tracks: set[str] = set()
        seen_albums: set[str] = set()
        seen_artists: set[str] = set()

        providers = [
            provider
            for provider in self._registry.all()
            if self._has_capability(provider, ProviderFeature.STARRED)
        ]
        outcomes = await asyncio.gather(
            *(self._fetch_starred(provider) for provider in providers),
            return_exceptions=True,
        )
        for provider, outcome in zip(providers, outcomes, strict=True):
            if isinstance(outcome, BaseException):
                logger.warning(
                    "get_starred_provider_failed",
                    provider=provider.id,
                    error=str(outcome) or type(outcome).__name__,
                )
                continue
            for track in outcome.tracks:
                if track.id not in seen_tracks:
                    seen_tracks.add(track.id)
                    result.tracks.append(track)
            for album in outcome.albums:
                normalized = self._upstream_album(provider.id, album)
                if normalized.id not in seen_albums:
                    seen_albums.add(normalized.id)
                    result.albums.append(normalized)
            for artist in outcome.artists:
                normalized_artist = self._upstream_artist(provider.id, artist)
                if normalized_artist.id not in seen_artists:
                    seen_artists.add(normalized_artist.id)
                    result.artists.append(normalized_artist)

        for mapping in await self._storage.list_starred():
            track = mapping_to_track(mapping, mapping.provider)
            if track.id not in seen_tracks:
                seen_tracks.add(track.id)
                result.tracks.append(track)
        for album_mapping in await self._storage.list_starred_albums():
            album = self._local_album(album_mapping)
            if album.id not in seen_albums:
                seen_albums.add(album.id)
                result.albums.append(album)
        for artist_mapping in await self._storage.list_starred_artists():
            local_artist = self._local_artist(artist_mapping)
            if local_artist.id not in seen_artists:
                seen_artists.add(local_artist.id)
                result.artists.append(local_artist)
        return result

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
            # Builds before patch29 promoted only the audio file, leaving the
            # .lrc sidecar behind in downloads_dir. Heal it on the next
            # star/rating call for that track.
            if record.state == "persisted" and record.local_path:
                _settings = get_settings()
                _src_lrc = (
                    Path(_settings.download.downloads_dir) / record.local_path
                ).with_suffix(".lrc")
                if _src_lrc.exists():
                    _dst_lrc = (
                        Path(_settings.download.persisted_dir) / record.local_path
                    ).with_suffix(".lrc")
                    try:
                        _dst_lrc.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(_src_lrc), str(_dst_lrc))
                        logger.info(
                            "promote_lyrics_moved_late",
                            provider=provider,
                            external_id=external_id,
                            to=str(_dst_lrc),
                        )
                    except OSError as exc:
                        logger.warning(
                            "promote_lyrics_move_failed",
                            provider=provider,
                            external_id=external_id,
                            error=str(exc),
                        )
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

        # The .lrc sidecar is written next to the audio file; move it too.
        src_lrc = src.with_suffix(".lrc")
        if src_lrc.exists():
            try:
                shutil.move(str(src_lrc), str(dst.with_suffix(".lrc")))
            except OSError as exc:
                logger.warning(
                    "promote_lyrics_move_failed",
                    provider=provider,
                    external_id=external_id,
                    error=str(exc),
                )

        record.state = "persisted"
        await self._storage.upsert(record)
        if settings.tagging.write_cover_sidecar:
            await self._write_promotion_cover_sidecar(
                provider, external_id, record.cover_url, src.parent, dst
            )
        logger.info("promoted", provider=provider, external_id=external_id, to=str(dst))

    async def _write_promotion_cover_sidecar(
        self,
        provider_id: str,
        external_id: str,
        cover_url: str | None,
        source_dir: Path,
        dst: Path,
    ) -> None:
        """Write the album cover sidecar next to a promoted file (best-effort)."""
        try:
            tagging = get_settings().tagging
            data = await self._promotion_cover_bytes(
                provider_id, external_id, cover_url, source_dir
            )
            await write_cover_sidecar(
                dst,
                data,
                cover_max_size=tagging.cover_max_size,
                provider=provider_id,
                external_id=external_id,
            )
        except Exception as exc:  # noqa: BLE001 - cover sidecars never fail promotion
            logger.warning(
                "cover_sidecar_write_failed",
                provider=provider_id,
                external_id=external_id,
                path=str(dst),
                error=str(exc) or type(exc).__name__,
            )

    async def _promotion_cover_bytes(
        self,
        provider_id: str,
        external_id: str,
        cover_url: str | None,
        source_dir: Path,
    ) -> bytes | None:
        """Reuse the downloads cover sidecar, or fetch the cover from the provider."""
        for name in COVER_SIDECAR_NAMES:
            candidate = source_dir / name
            if not candidate.is_symlink() and candidate.is_file():
                async with aiofiles.open(candidate, "rb") as handle:
                    return await handle.read()

        provider = self._registry.get(provider_id)
        if provider is None:
            return None
        cover_ref = (cover_url or external_id).removeprefix(f"{provider_id}:")
        kind, sep, raw_id = cover_ref.partition(":")
        if sep and kind in {"artist", "album", "song", "track"}:
            raw_id = raw_id.removeprefix(f"{provider_id}:")
            method = {
                "artist": "get_artist",
                "album": "get_album",
                "song": "get_track",
                "track": "get_track",
            }[kind]
            entity = await call_provider(self._registry, provider, method, raw_id)
            resolved = cast(str | None, entity.cover_url if entity else None)
            if not resolved:
                return None
            cover_ref = resolved.removeprefix(f"{provider_id}:")
        return cast(
            bytes | None,
            await call_provider(self._registry, provider, "get_cover", cover_ref),
        )
