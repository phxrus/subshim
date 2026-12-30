from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from enum import Enum
from typing import Any, Self

from pydantic import BaseModel, Field


class Quality(str, Enum):  # noqa: UP042 - str mixin keeps Enum.__str__
    """Streaming/download quality."""

    LOW = "low"  # ~96 kbps
    MEDIUM = "medium"  # ~160-192 kbps
    HIGH = "high"  # ~320 kbps
    LOSSLESS = "lossless"  # FLAC/ALAC
    UNKNOWN = "unknown"


class TrackMetadata(BaseModel):
    """Track metadata for path templates and tags (14 fields plus service ones)."""

    title: str
    artist: str
    album: str | None = None
    album_artist: str | None = None
    duration_seconds: int | None = None
    track_number: int | None = None
    total_tracks: int | None = None
    disc_number: int | None = None
    total_discs: int | None = None
    year: int | None = None
    genre: str | None = None
    artist_genres: list[str] | None = None
    isrc: str | None = None
    explicit: bool | None = None
    cover_url: str | None = None
    # Additional (not part of the 14 main ones, but useful)
    composer: str | None = None
    lyricist: str | None = None
    conductor: str | None = None
    bpm: int | None = None
    mood: str | None = None
    comment: str | None = None
    # MusicBrainz / AcoustID
    musicbrainz_trackid: str | None = None
    musicbrainz_albumid: str | None = None
    musicbrainz_artistid: str | None = None
    musicbrainz_albumartistid: str | None = None
    acoustid_fingerprint: str | None = None
    acoustid_id: str | None = None
    # Provider-specific (free-form dict)
    extra: dict[str, Any] = Field(default_factory=dict)


class Track(TrackMetadata):
    """Full track model with identifiers."""

    id: str  # "<provider>:<external_id>"
    provider: str
    # Album/artist external ID at the provider (no prefix), for getStarred2 navigation
    album_id: str | None = None
    artist_id: str | None = None
    # Quality and codec (for downloaded/proxied tracks)
    bitrate: int | None = None
    codec: str | None = None
    downloaded_quality: Quality = Quality.UNKNOWN
    local_path: str | None = None
    content_hash: str | None = None
    file_size: int | None = None
    downloaded_at: str | None = None  # ISO8601


@dataclass(frozen=True, slots=True)
class HiresInfo:
    """Bit depth, sample rate, and channel count of a local audio file."""

    bit_depth: int | None = None
    sampling_rate: int | None = None
    channel_count: int | None = None


class Album(BaseModel):
    id: str
    provider: str
    title: str
    artist: str | None = None  # album artist
    artist_id: str | None = None  # "<provider>:<external_id>", if known
    year: int | None = None
    genre: str | None = None
    cover_url: str | None = None
    track_count: int = 0
    duration_seconds: int = 0
    created: str | None = None
    changed: str | None = None
    downloaded_at: str | None = None
    added_at: str | None = None
    tracks: list[Track] = []


class Artist(BaseModel):
    id: str
    provider: str
    name: str
    genres: list[str] | None = None
    cover_url: str | None = None
    album_count: int = 0
    track_count: int = 0
    albums: list[Album] = []
    roles: list[str] | None = None
    sort_name: str | None = None
    musicbrainz_id: str | None = None
    artist_image_url: str | None = None
    created: str | None = None
    changed: str | None = None
    downloaded_at: str | None = None
    added_at: str | None = None


def canonical_entity_id(value: str, kind: str) -> str:
    """Return ``<provider>:<kind>:<external>`` for a provider entity ID.

    Provider models use ``<provider>:<external_id>``; Subsonic clients receive
    opaque IDs of the form ``<provider>:<entity_type>:<external_id>``. An ID
    that already carries the ``kind:`` segment is returned unchanged.
    """
    provider_id, sep, rest = value.partition(":")
    if not sep:
        return value
    if rest.startswith(f"{kind}:"):
        return value
    return f"{provider_id}:{kind}:{rest}"


class Playlist(BaseModel):
    id: str
    provider: str
    name: str
    comment: str | None = None
    owner: str = ""
    public: bool = False
    song_count: int = 0
    duration_seconds: int = 0
    created: str | None = None
    changed: str | None = None
    downloaded_at: str | None = None
    added_at: str | None = None
    cover_url: str | None = None
    entries: list[Track] = []


class StreamHandle:
    """Async iterator for streaming bytes."""

    def __init__(
        self,
        iterator: AsyncIterator[bytes],
        content_type: str,
        content_length: int | None = None,
    ):
        self._iterator = iterator
        self.content_type = content_type
        self.content_length = content_length

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> bytes:
        return await self._iterator.__anext__()

    async def close(self) -> None:
        if hasattr(self._iterator, "aclose"):
            await self._iterator.aclose()


class Directory(BaseModel):
    """Result of getMusicDirectory."""

    id: str
    name: str
    parent: str | None = None
    artist: str | None = None
    cover_url: str | None = None
    album_count: int | None = None
    roles: list[str] | None = None
    sort_name: str | None = None
    musicbrainz_id: str | None = None
    artist_image_url: str | None = None
    year: int | None = None
    children: list[Track] = []
    subdirectories: list[Directory] = []
    degraded: bool = False
    """True if the provider did not respond and data is partly lost (degraded)."""


class ArtistIndex(BaseModel):
    """Artist index entry (getIndexes)."""

    name: str
    artists: list[Artist]


class LyricsLine(BaseModel):
    """A single line of synced or plain lyrics."""

    text: str
    start: int | None = None  # offset in milliseconds from the track start


class Lyrics(BaseModel):
    """Lyrics for a track."""

    synced: bool = False
    lines: list[LyricsLine] = []
