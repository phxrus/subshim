from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any


@dataclass
class TrackMapping:
    """A record in the track index."""

    provider: str
    external_id: str
    local_path: str
    content_hash: str | None = None
    file_size: int | None = None
    title: str = ""
    artist: str = ""
    album: str | None = None
    album_artist: str | None = None
    album_id: str | None = None  # album external ID at the provider, no prefix
    artist_id: str | None = None  # artist external ID at the provider, no prefix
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
    extra: dict[str, Any] | None = None
    """JSON-compatible provider fields; persistence only (not part of content_hash)."""
    quality_checked_at: str | None = None
    """ISO 8601 UTC time of the last quality-upgrade check claim (ADR-0038)."""
    best_quality: str | None = None
    """Serialized best candidate descriptor: ``<codec>[:<bitrate>]``."""
    best_provider: str | None = None
    """Provider ID of the ``best_quality`` candidate."""
    quality_match: dict[str, Any] | None = None
    """Identity values and candidate used for the recorded match (JSON)."""

    @property
    def composite_id(self) -> str:
        return f"{self.provider}:{self.external_id}"


@dataclass
class AlbumMapping:
    """A starred album derived from tracks with starred=1."""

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
    """A starred artist derived from tracks with starred=1."""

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
    """Abstraction over the track index storage."""

    @abstractmethod
    async def initialize(self) -> None:
        """Initialization (create tables, apply migrations)."""

    @abstractmethod
    async def close(self) -> None:
        """Close the connections."""

    @abstractmethod
    async def get(self, provider: str, external_id: str) -> TrackMapping | None:
        """Get the mapping by provider and external ID."""

    @abstractmethod
    async def upsert(self, record: TrackMapping) -> None:
        """Insert or update a record."""

    @abstractmethod
    async def delete(self, provider: str, external_id: str) -> bool:
        """Delete a record. Return True if it was deleted."""

    @abstractmethod
    async def count(self) -> int:
        """Total number of records."""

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
        """Search the index (for cache/offline mode)."""

    @abstractmethod
    async def get_by_hash(self, content_hash: str) -> TrackMapping | None:
        """Find a track by its content hash (dedup)."""

    @abstractmethod
    async def get_recent(self, limit: int = 20) -> list[TrackMapping]:
        """Recently added."""

    @abstractmethod
    async def list_starred(
        self, *, limit: int = 100, offset: int = 0
    ) -> list[TrackMapping]:
        """Starred tracks (starred=1), newest first."""

    @abstractmethod
    async def get_starred_map(
        self, keys: list[tuple[str, str]]
    ) -> dict[tuple[str, str], str | None]:
        """For a set of keys (provider, external_id), return only those
        with starred=1. The value is updated_at. Empty list -> empty dict."""

    @abstractmethod
    async def list_starred_albums(
        self, *, limit: int = 100, offset: int = 0
    ) -> list[AlbumMapping]:
        """Starred albums (from tracks with starred=1), newest first."""

    @abstractmethod
    async def list_starred_artists(
        self, *, limit: int = 100, offset: int = 0
    ) -> list[ArtistMapping]:
        """Starred artists (from tracks with starred=1), newest first."""

    @abstractmethod
    async def list_expired_tmp(self, before_iso: str) -> list[TrackMapping]:
        """tmp tracks downloaded before before_iso (for the cache TTL sweep)."""

    # Methods for albums/artists (aggregates)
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
        """Update/create an album."""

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
        """Update/create an artist."""

    # Metadata cache
    @abstractmethod
    async def cache_get(
        self, provider: str, entity_type: str, external_id: str
    ) -> str | None:
        """Get the cached JSON (payload)."""

    @abstractmethod
    async def cache_set(
        self,
        provider: str,
        entity_type: str,
        external_id: str,
        payload: str,
        ttl_seconds: int,
    ) -> None:
        """Write to the cache with a TTL."""

    @abstractmethod
    async def cache_cleanup_expired(self) -> int:
        """Delete expired cache entries. Return the number deleted."""

    # Cover cache
    @abstractmethod
    async def cover_get(self, url_hash: str) -> str | None:
        """Get the local path of a cover by its URL hash."""

    @abstractmethod
    async def cover_set(
        self, url_hash: str, url: str, local_path: str, content_type: str, size: int
    ) -> None:
        """Record information about a cover."""

    @abstractmethod
    async def cover_update_accessed(self, url_hash: str) -> None:
        """Update the last access time (for LRU cleanup)."""

    @abstractmethod
    async def cover_delete(self, url_hash: str) -> bool:
        """Delete an entry from the cover cache. Return True if it was deleted."""

    @abstractmethod
    async def cover_total_size(self) -> int:
        """Total size of the cached covers (SUM(file_size))."""

    @abstractmethod
    async def cover_evict_lru(self, limit: int) -> list[str]:
        """Delete up to `limit` entries with the lowest accessed_at.

        Returns:
            Local paths of the deleted entries.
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
        """Update starred/rating on an existing record.

        No record - not an error, it does nothing.
        """

    @abstractmethod
    async def record_play(
        self, provider: str, external_id: str, played_at: str
    ) -> None:
        """Increment the play counter on an existing record.

        No record - not an error, it does nothing.
        """

    @abstractmethod
    async def star_track(self, provider: str, external_id: str) -> None:
        """Star a track.

        No record - create a placeholder (state='known', local_path='').
        Record exists - only set starred=1, without touching path/state.
        """

    async def claim_quality_check(
        self,
        provider: str,
        external_id: str,
        *,
        now: str,
        cutoff: str,
    ) -> bool:
        """Atomically claim a stale quality check; default backends opt out."""
        return False

    async def update_quality_result(
        self,
        provider: str,
        external_id: str,
        *,
        best_quality: str | None,
        best_provider: str | None,
        quality_match: dict[str, Any] | None,
    ) -> None:
        """Store the best candidate found by a check; default backend no-op."""
        return None

    async def update_quality_after_replace(
        self,
        provider: str,
        external_id: str,
        *,
        content_hash: str | None,
        file_size: int | None,
        bitrate: int | None,
        codec: str | None,
        quality_checked_at: str,
        best_quality: str | None,
        best_provider: str | None,
        quality_match: dict[str, Any] | None,
    ) -> None:
        """Refresh file facts and quality state after replacement."""
        return None

    async def reset_quality_state(self, provider: str, external_id: str) -> None:
        """Clear the four quality columns after a fresh download."""
        return None
