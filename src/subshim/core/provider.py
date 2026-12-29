from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import ClassVar

from subshim.core.circuit_breaker import (
    CircuitBreakerRegistry,
    get_circuit_breaker_registry,
)
from subshim.core.models import (
    Album,
    Artist,
    Lyrics,
    Playlist,
    Quality,
    StreamHandle,
    Track,
)
from subshim.core.singleflight import Singleflight

__all__ = [
    "MusicProvider",
    "PLUGIN_API_VERSION",
    "ProviderFeature",
    "CAPABILITY_METHOD_MAP",
    "ProviderRegistry",
    "SearchResult",
    "StreamHandle",
    "UnsupportedOperation",
    "listing_providers",
]

# Artist limit for the default get_all_artists implementation.
_ALL_ARTISTS_LIMIT = 10_000

# Plugin API version (Provides-Extra). Frozen contract plugin_api v1.0 as of
# subshim 0.4.0. The core constant stays `"1"`; the contract version "1.0" is
# declared in this module's docstring and docs/plugin-api/CHANGELOG.md, and the
# mapping "plugin_api v1.0 == PLUGIN_API_VERSION == \"1\"" is stated in
# docs/plugin-api/CHANGELOG.md. A community provider must declare an extra named
# ``subshim-plugin-api-<PLUGIN_API_VERSION>`` in its
# [project.optional-dependencies], otherwise it is skipped during discovery.
# Changing the accepted extra token breaks existing providers declaring
# subshim-plugin-api-1; any change requires an ADR + version bump per ADR-0016.
PLUGIN_API_VERSION = "1"


class ProviderFeature(str, Enum):  # noqa: UP042 - StrEnum changes str() output
    """Features a provider may declare.

    Each value is the name of a method that must be implemented on the
    provider instance when the feature is declared.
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
    WRITE = "write"
    DELETE = "delete"
    LYRICS = "lyrics"
    SEARCH_OFFSETS = "search_offsets"
    ALBUM_LIST_BY_YEAR = "album_list_by_year"
    SIMILAR_SONGS = "similar_songs"
    # Enricher-only features (ADR-0025). These have no entry in
    # CAPABILITY_METHOD_MAP, which is the MusicProvider map per ADR-0017, so a
    # MusicProvider that declares one of them still fails its existing load
    # check ("no mapped method"). Enricher providers declare them in
    # ENRICHER_CAPABILITY_MAP instead (src/subshim/core/enricher.py).
    ACOUSTID = "acoustid"
    BPM = "bpm"
    MOOD = "mood"
    GENRE = "genre"
    ISRC = "isrc"
    ARTIST_GENRES = "artist_genres"
    YEAR = "year"
    MUSICBRAINZ = "musicbrainz"


# Feature -> method names on the provider instance.
# An empty list means no method implements this feature yet.
CAPABILITY_METHOD_MAP: dict[ProviderFeature, list[str]] = {
    ProviderFeature.SEARCH: ["search"],
    ProviderFeature.GET_TRACK: ["get_track"],
    ProviderFeature.GET_ALBUM: ["get_album"],
    ProviderFeature.GET_ARTIST: ["get_artist"],
    ProviderFeature.STREAM: ["open_stream"],
    ProviderFeature.COVER_ART: ["get_cover"],
    ProviderFeature.LIBRARY_TRACKS: ["get_all_artists"],
    ProviderFeature.PLAYLISTS: ["get_playlists", "get_playlist"],
    ProviderFeature.STARRED: ["get_starred", "star", "unstar"],
    ProviderFeature.RATINGS: ["set_rating", "scrobble"],
    ProviderFeature.WRITE: ["write_track"],
    ProviderFeature.DELETE: ["delete_track"],
    ProviderFeature.LYRICS: ["get_lyrics"],
    ProviderFeature.SEARCH_OFFSETS: ["search_page"],
    ProviderFeature.ALBUM_LIST_BY_YEAR: ["get_album_list_by_year"],
    ProviderFeature.SIMILAR_SONGS: ["get_similar_songs"],
}


class UnsupportedOperation(NotImplementedError):
    """An optional provider method is not supported (a NotImplementedError)."""


@dataclass
class SearchResult:
    """Outcome of a full search (tracks, artists, albums)."""

    tracks: list[Track] = field(default_factory=list)
    artists: list[Artist] = field(default_factory=list)
    albums: list[Album] = field(default_factory=list)


class MusicProvider(ABC):
    """Base protocol for a music provider.

    Frozen as plugin_api v1.0 as of subshim 0.4.0 (see docs/plugin-api/CHANGELOG.md).
    Changes to this ABC require an ADR + version bump per ADR-0016 (checked by
    the upcoming 4.5.5 conformance check).

    All methods are async. An implementation must be thread-safe.
    Exceptions: let them bubble up - the Service layer handles them.
    """

    # Provider identifier (unique, used in track IDs)
    # Examples: "yandex", "subsonic_upstream", "local"
    id: ClassVar[str]

    # Human-readable name
    name: ClassVar[str]

    # Transport used to reach the service. ``None`` means the provider is
    # transportless: it has no network transport and no recorded responses, so
    # conformance network checks skip for it instead of calling a live service
    # with an empty config (see W2 in docs/provider-deviations.md).
    # Examples: ``"http"`` for an httpx-based upstream, ``"filesystem"`` for a
    # local folder provider, ``None`` for a remote provider without credentials.
    transport: ClassVar[str | None] = None

    @abstractmethod
    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        """Full-text search over tracks, albums and artists.

        Returns a list of tracks (as in Subsonic search3 -> song).
        The provider decides whether to hydrate results (fetch full objects).
        """

    async def search_all(
        self,
        query: str,
        *,
        limit: int = 20,
        artist_count: int = 10,
        album_count: int = 10,
    ) -> SearchResult:
        """Full-text search returning tracks, artists and albums.

        The base implementation calls search() and returns tracks only.
        Providers may override it for an efficient single request.
        """
        tracks = await self.search(query, limit=limit)
        return SearchResult(tracks=tracks)

    async def search_page(
        self,
        query: str,
        *,
        song_count: int = 20,
        song_offset: int = 0,
        artist_count: int = 10,
        artist_offset: int = 0,
        album_count: int = 10,
        album_offset: int = 0,
    ) -> SearchResult:
        """Page-aware full-text search.

        Returns up to song_count tracks starting at song_offset, up to
        artist_count artists starting at artist_offset and up to album_count
        albums starting at album_offset. The base implementation ignores the
        offsets and delegates to search_all(). Providers that do not declare
        ``SEARCH_OFFSETS`` keep the current search_all() behaviour. Declaring
        ``SEARCH_OFFSETS`` requires this method on the provider class itself
        (inheriting this default is not enough).
        """
        return await self.search_all(
            query,
            limit=song_count,
            artist_count=artist_count,
            album_count=album_count,
        )

    async def get_all_artists(self) -> list[Artist]:
        """All artists of the provider (for getIndexes).

        The base implementation uses an empty query through search_all. A
        provider whose empty query does not work overrides the method.
        """
        result = await self.search_all("", artist_count=_ALL_ARTISTS_LIMIT)
        return result.artists

    @abstractmethod
    async def get_track(self, track_id: str) -> Track | None:
        """Get a track by its external ID (without the provider prefix).

        track_id is the external_id, for example "12345" for Yandex.
        Returns a Track whose id is f"{self.id}:{track_id}".
        """

    @abstractmethod
    async def get_album(self, album_id: str) -> Album | None:
        """Get an album by its external ID."""

    @abstractmethod
    async def get_artist(self, artist_id: str) -> Artist | None:
        """Get an artist by its external ID."""

    async def get_album_list(
        self, list_type: str, *, size: int = 10, offset: int = 0
    ) -> list[Album]:
        """Get a list of albums (for example "recently added").

        Not supported by default - an empty list.
        """
        return []

    async def get_album_list_by_year(
        self,
        *,
        from_year: int | None = None,
        to_year: int | None = None,
        size: int = 10,
        offset: int = 0,
    ) -> list[Album]:
        """Album list filtered by release year (Subsonic byYear).

        from_year and to_year are inclusive; None means unbounded on that side.
        The base implementation ignores the year bounds and delegates to
        get_album_list("byYear", ...). Providers that do not declare
        ``ALBUM_LIST_BY_YEAR`` keep the current get_album_list() behaviour.
        Declaring ``ALBUM_LIST_BY_YEAR`` requires this method on the provider
        class itself (inheriting this default is not enough).
        """
        return await self.get_album_list("byYear", size=size, offset=offset)

    async def get_random_songs(
        self,
        *,
        size: int = 10,
        genre: str | None = None,
        from_year: int | None = None,
        to_year: int | None = None,
    ) -> list[Track]:
        """Random tracks; not supported by default."""
        return []

    async def get_songs_by_genre(
        self, genre: str, *, count: int = 10, offset: int = 0
    ) -> list[Track]:
        """Tracks of a genre; not supported by default."""
        return []

    async def get_similar_songs(self, item_id: str, *, count: int = 50) -> list[Track]:
        """Better tracks for a track/album/artist; not supported by default."""
        return []

    async def get_playlists(self) -> list[Playlist]:
        """Playlists; not supported by default."""
        return []

    async def get_playlist(self, playlist_id: str) -> Playlist | None:
        """Playlist by ID; not supported by default."""
        return None

    async def create_playlist(
        self, name: str, *, song_ids: list[str] | None = None
    ) -> Playlist:
        """Create a playlist; not supported by default."""
        raise NotImplementedError

    async def update_playlist(
        self,
        playlist_id: str,
        *,
        name: str | None = None,
        comment: str | None = None,
        song_ids: list[str] | None = None,
        song_indexes_to_add: list[int] | None = None,
        remove_song_ids: list[str] | None = None,
        remove_song_indexes: list[int] | None = None,
    ) -> None:
        """Update a playlist; not supported by default.

        ``song_ids`` and ``song_indexes_to_add`` are the songs to add by id
        and, optionally, their 0-based target positions. ``remove_song_ids``
        and ``remove_song_indexes`` remove songs by id and by 0-based
        position. The client parameter lists are passed in request order with
        duplicates preserved; when removals and additions share a request they
        are passed together in one ``update_playlist`` call.
        """
        raise NotImplementedError

    async def delete_playlist(self, playlist_id: str) -> None:
        """Delete a playlist; not supported by default."""
        raise NotImplementedError

    async def get_cover(self, cover_id: str) -> bytes | None:
        """Get the cover art (artwork) by its external ID.

        Returns ``None`` when the provider has no cover for ``cover_id``;
        the caller decides how to surface that (for example an HTTP 404).
        """
        return None

    async def get_lyrics(self, track_id: str) -> Lyrics | None:
        """Get the lyrics for a track by its external ID.

        Returns ``None`` when the provider has no lyrics for ``track_id``;
        the caller decides how to surface that (for example an HTTP 404).
        The default implementation knows of no lyrics and returns ``None``;
        override it when the provider serves a lyrics collection.
        Declaring ``LYRICS`` requires this method on the provider class
        itself (inheriting this default is not enough).
        """
        return None

    @abstractmethod
    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        """Open a stream for streaming/download.

        track_id - the external ID of the track.
        quality - the desired quality (the provider may ignore it).
        Returns an async iterator of bytes plus content-type/length.
        """

    async def write_track(self, track_id: str, data: bytes) -> None:
        """Replace a track's bytes atomically; not supported by default."""
        raise UnsupportedOperation(f"{self.id}: write_track() is not supported")

    async def delete_track(self, track_id: str) -> None:
        """Remove a track from the library, idempotently; not supported by default."""
        raise UnsupportedOperation(f"{self.id}: delete_track() is not supported")

    async def get_starred(self) -> list[Track]:
        """Tracks the user has starred/favourited at the provider.

        Returns the tracks the user has marked as favourites at the provider.
        The default implementation knows of no favourites and returns an empty
        list; override it when the provider serves a favourites collection.
        Declaring ``STARRED`` requires this method on the provider class
        itself (inheriting this default is not enough).

        This is a read, so an empty favourites collection never raises.
        """
        return []

    async def get_starred_all(self) -> SearchResult:
        """Starred tracks plus artists and albums when the provider serves them.

        The base implementation returns the tracks from :meth:`get_starred`
        with empty artist and album lists.
        """
        return SearchResult(tracks=await self.get_starred())

    async def star(self, track_id: str) -> None:
        """Add a track to the user's favourites.

        ``track_id`` is the external ID without the provider prefix, the same
        addressing convention as :meth:`get_track`.

        Idempotent: starring an already-starred track does not raise. The
        default implementation raises :class:`UnsupportedOperation`; override
        it when the provider can favourite tracks. Declaring ``STARRED``
        requires this method on the provider class itself.
        """
        raise UnsupportedOperation(f"{self.id}: star() is not supported")

    async def unstar(self, track_id: str) -> None:
        """Remove a track from the user's favourites.

        ``track_id`` is the external ID without the provider prefix, the same
        addressing convention as :meth:`get_track`.

        Idempotent: unstarring a track that is not starred does not raise. The
        default implementation raises :class:`UnsupportedOperation`; override
        it when the provider can unfavourite tracks. Declaring ``STARRED``
        requires this method on the provider class itself.
        """
        raise UnsupportedOperation(f"{self.id}: unstar() is not supported")

    async def star_album(self, album_id: str) -> None:
        """Add an album to the user's favourites.

        The default raises :class:`UnsupportedOperation`; override it when the
        provider can favourite albums.
        """
        raise UnsupportedOperation(f"{self.id}: star_album() is not supported")

    async def unstar_album(self, album_id: str) -> None:
        """Remove an album from the user's favourites.

        The default raises :class:`UnsupportedOperation`.
        """
        raise UnsupportedOperation(f"{self.id}: unstar_album() is not supported")

    async def star_artist(self, artist_id: str) -> None:
        """Add an artist to the user's favourites.

        The default raises :class:`UnsupportedOperation`.
        """
        raise UnsupportedOperation(f"{self.id}: star_artist() is not supported")

    async def unstar_artist(self, artist_id: str) -> None:
        """Remove an artist from the user's favourites.

        The default raises :class:`UnsupportedOperation`.
        """
        raise UnsupportedOperation(f"{self.id}: unstar_artist() is not supported")

    async def set_rating(self, track_id: str, rating: int) -> None:
        """Set the user's rating (0-5) for a track.

        The default raises :class:`UnsupportedOperation`.
        """
        raise UnsupportedOperation(f"{self.id}: set_rating() is not supported")

    async def scrobble(
        self, track_id: str, *, submission: bool = True, time: int | None = None
    ) -> None:
        """Report a play (or now-playing) to the provider.

        The default raises :class:`UnsupportedOperation`.
        """
        raise UnsupportedOperation(f"{self.id}: scrobble() is not supported")

    async def close(self) -> None:  # noqa: B027 - optional no-op hook by design
        """Close connections/resources. Called on shutdown."""


class ProviderRegistry:
    """Registry of registered providers."""

    def __init__(
        self,
        *,
        singleflight: Singleflight | None = None,
        breaker_registry: CircuitBreakerRegistry | None = None,
    ) -> None:
        self._providers: dict[str, MusicProvider] = {}
        self._default_id: str | None = None
        self._search_targets: dict[str, bool] = {}
        self._timeouts: dict[str, float | None] = {}
        self._upstream_hosts: dict[str, str] = {}
        self._breaker_registry = breaker_registry
        self.singleflight = singleflight if singleflight is not None else Singleflight()

    @property
    def breaker_registry(self) -> CircuitBreakerRegistry:
        """Circuit breaker registry for this provider registry."""
        explicit: CircuitBreakerRegistry | None = getattr(
            self, "_breaker_registry", None
        )
        if explicit is not None:
            return explicit
        return get_circuit_breaker_registry()

    def register(
        self,
        provider: MusicProvider,
        *,
        default: bool = False,
        search_target: bool = True,
        timeout: float | None = None,
        upstream_host: str = "",
    ) -> None:
        """Register a provider.

        search_target - whether the provider takes part in the search fan-out;
        timeout - the per-provider search timeout in seconds (None - no timeout);
        upstream_host - normalized configured breaker host ("" for local-only).
        """
        if provider.id in self._providers:
            raise ValueError(f"Provider already registered: {provider.id}")
        self._providers[provider.id] = provider
        self._search_targets[provider.id] = search_target
        self._timeouts[provider.id] = timeout
        self._upstream_hosts[provider.id] = upstream_host
        if default or self._default_id is None:
            self._default_id = provider.id

    def upstream_host_for(self, provider_id: str) -> str:
        """Return the configured normalized upstream host for a provider."""
        hosts: dict[str, str] = getattr(self, "_upstream_hosts", {})
        return hosts.get(provider_id, "")

    def search_targets(self) -> list[MusicProvider]:
        """Search-target providers in registration order (= priority)."""
        return [
            provider
            for provider_id, provider in self._providers.items()
            if self._search_targets.get(provider_id, True)
        ]

    def timeout_for(self, provider_id: str) -> float | None:
        """Per-provider search timeout in seconds, if one is set."""
        return self._timeouts.get(provider_id)

    def get(self, provider_id: str) -> MusicProvider | None:
        """Get a provider by ID."""
        return self._providers.get(provider_id)

    def get_default(self) -> MusicProvider | None:
        """Get the default provider."""
        if self._default_id is None:
            return None
        return self._providers.get(self._default_id)

    def all(self) -> list[MusicProvider]:
        """All registered providers."""
        return list(self._providers.values())

    async def close_all(self) -> None:
        """Close all providers.

        In-flight singleflight calls are cancelled first so pending provider
        lookups cannot outlive the providers being closed.
        """
        self.singleflight.shutdown()
        for p in self._providers.values():
            await p.close()
        provider_ids = set(self._providers)
        self._providers.clear()
        self._search_targets.clear()
        self._timeouts.clear()
        self._upstream_hosts.clear()
        self._default_id = None
        if provider_ids:
            self.breaker_registry.drop_providers(provider_ids)


def listing_providers(registry: ProviderRegistry, method: str) -> list[MusicProvider]:
    """Providers to query for a library listing endpoint.

    The default provider comes first; the remaining providers are appended
    only when they override *method*, so a provider without a native library
    (Yandex) does not shadow one that has it (subsonic upstream).
    """
    default = registry.get_default()
    ordered: list[MusicProvider] = []
    if default is not None:
        ordered.append(default)
    base = getattr(MusicProvider, method, None)
    for provider in registry.all():
        if provider is default:
            continue
        impl = getattr(type(provider), method, None)
        if (impl is not None and impl is not base) or method in getattr(
            provider, "__dict__", {}
        ):
            ordered.append(provider)
    return ordered
