from __future__ import annotations

import re
from enum import Enum
from typing import Any

from pydantic import BaseModel, model_validator

from subshim import __version__
from subshim.core.dates import (
    FALLBACK_DATETIME as FALLBACK_DATETIME,
)
from subshim.core.dates import (
    iso_created as iso_created,
)
from subshim.core.dates import normalize_iso_datetime as normalize_iso_datetime
from subshim.core.dates import playlist_dates
from subshim.core.enrichment_consumer import read_enrichment_values
from subshim.core.models import Album, Artist, HiresInfo, Track, canonical_entity_id

_SONG_COVER_ART_HASH_RE = re.compile(
    r"^(?:(?P<prefix>.+):)?(?P<id>mf-.+)_[0-9a-f]{16}$"
)
UNKNOWN_NAME = "Unknown"


def resolved_name(
    name: object,
    title: object,
    entity_id: object,
) -> str:
    """Return a non-empty Subsonic ``name``: name, title, entity id, "Unknown"."""
    for candidate in (name, title, entity_id):
        if isinstance(candidate, str) and candidate.strip():
            return candidate
    return UNKNOWN_NAME


class SubsonicStatus(str, Enum):  # noqa: UP042 - StrEnum changes str() output
    OK = "ok"
    FAILED = "failed"


class SubsonicError(BaseModel):
    code: int
    message: str


class SubsonicResponseBase(BaseModel):
    openSubsonic: bool = True
    status: SubsonicStatus = SubsonicStatus.OK
    version: str = "1.16.1"
    type: str = "subshim"
    serverVersion: str = __version__
    error: SubsonicError | None = None

    def xml_content(self) -> dict[str, Any]:
        """Return the mapping rendered into XML (default: JSON model dump)."""
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)


class OpenSubsonicExtension(BaseModel):
    """An OpenSubsonic extension supported by this server."""

    name: str
    versions: list[int]


class OpenSubsonicExtensionsResponse(SubsonicResponseBase):
    openSubsonicExtensions: list[OpenSubsonicExtension]


class SubsonicErrorResponse(SubsonicResponseBase):
    status: SubsonicStatus = SubsonicStatus.FAILED
    error: SubsonicError


# --- Ping ---
class PingResponse(SubsonicResponseBase):
    pass


# --- License ---
class LicenseResponse(SubsonicResponseBase):
    license: LicenseInfo


class LicenseInfo(BaseModel):
    valid: bool = True
    email: str = "subshim@example.com"
    licenseExpires: str = "2099-12-31"
    trial: bool = False


# --- Music Folders ---
class MusicFoldersResponse(SubsonicResponseBase):
    musicFolders: MusicFolders


class MusicFolders(BaseModel):
    musicFolder: list[MusicFolder]


class MusicFolder(BaseModel):
    id: str
    name: str


# --- Indexes (Artists) ---
class IndexesResponse(SubsonicResponseBase):
    indexes: Indexes


class Indexes(BaseModel):
    lastModified: str
    ignoredArticles: str = ""
    index: list[IndexEntry]


class IndexEntry(BaseModel):
    name: str
    artist: list[ArtistEntry]


class _CreatedDateMixin(BaseModel):
    created: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _ensure_created(cls, data: Any) -> Any:
        if isinstance(data, dict):
            values = dict(data)
            values["created"] = iso_created(
                values.get("created"),
                values.get("year"),
                downloaded_at=(
                    values.get("downloaded_at") or values.get("downloadedAt")
                ),
                added_at=values.get("added_at") or values.get("addedAt"),
                changed=values.get("changed"),
            )
            return values
        return data


class _NameFallbackMixin(BaseModel):
    @model_validator(mode="before")
    @classmethod
    def _ensure_name(cls, data: Any) -> Any:
        if isinstance(data, dict):
            values = dict(data)
            values["name"] = resolved_name(
                values.get("name"),
                values.get("title"),
                values.get("id"),
            )
            return values
        return data


class _PlaylistDatesMixin(BaseModel):
    created: str | None = None
    changed: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _ensure_dates(cls, data: Any) -> Any:
        if isinstance(data, dict):
            values = dict(data)
            created, changed = playlist_dates(
                values.get("created"),
                values.get("changed"),
                year=values.get("year"),
                downloaded_at=(
                    values.get("downloaded_at") or values.get("downloadedAt")
                ),
                added_at=values.get("added_at") or values.get("addedAt"),
            )
            values["created"] = created
            values["changed"] = changed
            return values
        return data


class ArtistEntry(_CreatedDateMixin):
    id: str
    name: str
    coverArt: str | None = None
    albumCount: int | None = None
    roles: list[str] | None = None
    sortName: str | None = None
    musicBrainzId: str | None = None
    artistImageUrl: str | None = None


# --- Music Directory ---
class DirectoryResponse(SubsonicResponseBase):
    directory: Directory


class Directory(BaseModel):
    id: str
    name: str
    parent: str | None = None
    coverArt: str | None = None
    albumCount: int | None = None
    roles: list[str] | None = None
    sortName: str | None = None
    musicBrainzId: str | None = None
    artistImageUrl: str | None = None
    child: list[ChildEntry] = []
    # For backward compatibility
    album: list[ChildEntry] = []
    song: list[ChildEntry] = []


class ChildEntry(_NameFallbackMixin):
    id: str
    title: str
    name: str = ""
    artist: str | None = None
    album: str | None = None
    duration: int | None = None
    track: int | None = None
    year: int | None = None
    genre: str | None = None
    coverArt: str | None = None
    size: int | None = None
    contentType: str | None = None
    suffix: str | None = None
    bitRate: int | None = None
    bitDepth: int | None = None
    samplingRate: int | None = None
    channelCount: int | None = None
    path: str | None = None
    isDir: bool = False
    parent: str | None = None
    albumId: str | None = None
    artistId: str | None = None
    type: str | None = None  # "music" | "podcast"
    playCount: int = 0
    created: str | None = None
    starred: str | None = None
    albumName: str | None = None
    artistName: str | None = None
    musicBrainzId: str | None = None
    isrc: str | None = None
    genres: list[str] | None = None


def normalize_song_cover_art(cover_art: str | None) -> str | None:
    """Return a song cover-art ID in the unified hashless ``mf-<id>`` form.

    Navidrome returns ``mf-<id>_<16-hex-hash>`` from some endpoints and
    ``mf-<id>`` from others. Only media-file IDs with the 16-lowercase-hex
    content-hash suffix are normalized; a provider qualifier prefix is kept.
    Every other ID passes through.
    """
    if cover_art is None:
        return None
    match = _SONG_COVER_ART_HASH_RE.fullmatch(cover_art)
    if match is None:
        return cover_art
    prefix = f"{match.group('prefix')}:" if match.group("prefix") else ""
    return f"{prefix}{match.group('id')}"


def child_entry_from_track(
    track: Track,
    *,
    parent: str | None = None,
    starred: str | None = None,
    hires: HiresInfo | None = None,
    expose_provider_identifiers: bool = False,
) -> ChildEntry:
    """Map an internal track to a Subsonic ``ChildEntry``."""
    enrichment = read_enrichment_values(track.extra)
    musicbrainz_id: str | None = None
    isrc: str | None = None
    genres: list[str] | None = None
    if enrichment.has_subsonic_values:
        musicbrainz_id = _optional_text(track.musicbrainz_trackid) or (
            enrichment.musicbrainz_trackid
        )
        isrc = _optional_text(track.isrc) or enrichment.isrc
        explicit_genres = _clean_genres(track.artist_genres)
        genres = (
            list(explicit_genres) if explicit_genres else list(enrichment.artist_genres)
        )
        if not genres:
            genres = None
    elif expose_provider_identifiers:
        musicbrainz_id = _optional_text(track.musicbrainz_trackid)
        isrc = _optional_text(track.isrc)
    return ChildEntry(
        id=track.id,
        title=track.title,
        artist=track.artist,
        album=track.album,
        duration=track.duration_seconds,
        track=track.track_number,
        year=track.year,
        genre=track.genre,
        coverArt=normalize_song_cover_art(track.cover_url),
        size=track.file_size,
        contentType=track.codec,
        suffix=track.codec,
        bitRate=track.bitrate,
        bitDepth=hires.bit_depth if hires else None,
        samplingRate=hires.sampling_rate if hires else None,
        channelCount=hires.channel_count if hires else None,
        path=track.local_path,
        isDir=False,
        parent=parent,
        albumId=(
            canonical_entity_id(f"{track.provider}:{track.album_id}", "album")
            if track.album_id
            else None
        ),
        artistId=(
            canonical_entity_id(f"{track.provider}:{track.artist_id}", "artist")
            if track.artist_id
            else None
        ),
        starred=starred,
        musicBrainzId=musicbrainz_id,
        isrc=isrc,
        genres=genres,
    )


def _optional_text(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _clean_genres(values: list[str] | None) -> tuple[str, ...]:
    if not values:
        return ()
    return tuple(
        text for value in values if (text := _optional_text(value)) is not None
    )


def artist_entry_from_artist(artist: Artist) -> ArtistEntry:
    """Map an internal artist to a Subsonic ``ArtistEntry``."""
    return ArtistEntry(
        id=canonical_entity_id(artist.id, "artist"),
        name=artist.name,
        coverArt=artist.cover_url,
        albumCount=artist.album_count,
        roles=artist.roles,
        sortName=artist.sort_name,
        musicBrainzId=artist.musicbrainz_id,
        artistImageUrl=artist.artist_image_url,
        created=iso_created(
            artist.created,
            downloaded_at=artist.downloaded_at,
            added_at=artist.added_at,
            changed=artist.changed,
        ),
    )


# --- Album ---
class AlbumResponse(SubsonicResponseBase):
    album: AlbumDetail


class AlbumDetail(_CreatedDateMixin, _NameFallbackMixin):
    id: str
    name: str
    coverArt: str | None = None
    artist: str | None = None
    artistId: str | None = None
    songCount: int = 0
    duration: int = 0
    starred: str | None = None
    year: int | None = None
    genre: str | None = None
    song: list[ChildEntry] = []


# --- Artist ---
class ArtistResponse(SubsonicResponseBase):
    artist: ArtistDetail


class ArtistDetail(_CreatedDateMixin):
    id: str
    name: str
    coverArt: str | None = None
    artistId: str | None = None
    albumCount: int = 0
    roles: list[str] | None = None
    sortName: str | None = None
    musicBrainzId: str | None = None
    artistImageUrl: str | None = None
    album: list[AlbumEntry] = []


class AlbumArtistEntry(BaseModel):
    """Minimal ArtistID3 reference for an album's ``artists`` list."""

    id: str
    name: str


class AlbumEntry(_CreatedDateMixin, _NameFallbackMixin):
    id: str
    name: str
    album: str = ""
    title: str = ""
    coverArt: str | None = None
    artist: str
    artistId: str
    parent: str | None = None
    isDir: bool = True
    isVideo: bool = False
    songCount: int = 0
    duration: int = 0
    year: int | None = None
    genre: str | None = None
    artists: list[AlbumArtistEntry] = []
    song: list[ChildEntry] = []


def album_entry_from_album(album: Album) -> AlbumEntry:
    """Map an internal album to a Subsonic ``AlbumEntry``."""
    artist_id = (
        canonical_entity_id(album.artist_id, "artist") if album.artist_id else ""
    )
    artists = (
        [AlbumArtistEntry(id=artist_id, name=album.artist)]
        if artist_id and album.artist
        else []
    )
    return AlbumEntry(
        id=canonical_entity_id(album.id, "album"),
        name=album.title,
        album=album.title,
        title=album.title,
        coverArt=album.cover_url,
        artist=album.artist or "",
        artistId=artist_id,
        parent=artist_id or None,
        isDir=True,
        isVideo=False,
        songCount=album.track_count,
        duration=album.duration_seconds,
        year=album.year,
        genre=album.genre,
        artists=artists,
        created=iso_created(
            album.created,
            album.year,
            downloaded_at=album.downloaded_at,
            added_at=album.added_at,
            changed=album.changed,
        ),
    )


# --- Search3 (OpenSubsonic) ---
class Search3Response(SubsonicResponseBase):
    searchResult3: SearchResult3


class SearchResult3(BaseModel):
    artist: list[ArtistEntry] = []
    album: list[AlbumEntry] = []
    song: list[ChildEntry] = []


class Search2Response(SubsonicResponseBase):
    searchResult2: SearchResult3


class SearchResponse(SubsonicResponseBase):
    searchResult: SearchResult3


# --- getSong ---
class SongResponse(SubsonicResponseBase):
    song: ChildEntry


# --- Album List ---
class AlbumListResponse(SubsonicResponseBase):
    albumList: AlbumList


class AlbumList2Response(SubsonicResponseBase):
    albumList2: AlbumList


class AlbumList(BaseModel):
    album: list[AlbumEntry] = []


# --- Genres (OpenSubsonic getGenres) ---
class GenresResponse(SubsonicResponseBase):
    genres: Genres


class Genres(BaseModel):
    genre: list[GenreEntry] = []


class GenreEntry(BaseModel):
    value: str
    songCount: int = 0
    albumCount: int = 0


# --- Artists (ID3 index) ---
class ArtistsResponse(SubsonicResponseBase):
    artists: Indexes


# --- Album artists (ID3 index) ---
class AlbumArtists(BaseModel):
    ignoredArticles: str = ""
    index: list[IndexEntry]


class AlbumArtistsResponse(SubsonicResponseBase):
    albumArtists: AlbumArtists


# --- Random Songs ---
class RandomSongsResponse(SubsonicResponseBase):
    randomSongs: RandomSongs


class RandomSongs(BaseModel):
    song: list[ChildEntry] = []


# --- Songs by Genre ---
class SongsByGenreResponse(SubsonicResponseBase):
    songsByGenre: SongsByGenre


class SongsByGenre(BaseModel):
    song: list[ChildEntry] = []


# --- Similar Songs ---
class SimilarSongs(BaseModel):
    song: list[ChildEntry] = []


class SimilarSongsResponse(SubsonicResponseBase):
    similarSongs: SimilarSongs


class SimilarSongs2Response(SubsonicResponseBase):
    similarSongs2: SimilarSongs


# --- Starred ---
class Starred2Response(SubsonicResponseBase):
    starred2: Starred2


class Starred2(BaseModel):
    song: list[ChildEntry] = []
    artist: list[ArtistEntry] = []
    album: list[AlbumEntry] = []


class StarredResponse(SubsonicResponseBase):
    starred: Starred


class Starred(BaseModel):
    artist: list[ArtistEntry] = []
    album: list[AlbumEntry] = []
    song: list[ChildEntry] = []


# --- Playlists (stub) ---
class PlaylistsResponse(SubsonicResponseBase):
    playlists: Playlists


class Playlists(BaseModel):
    playlist: list[PlaylistEntry] = []


class PlaylistEntry(_PlaylistDatesMixin):
    id: str
    name: str
    comment: str | None = None
    owner: str
    public: bool = False
    songCount: int = 0
    duration: int = 0
    coverArt: str | None = None
    allowedUser: list[str] = []


class PlaylistResponse(SubsonicResponseBase):
    playlist: PlaylistDetail


class PlaylistDetail(_PlaylistDatesMixin):
    id: str
    name: str
    comment: str | None = None
    owner: str
    public: bool = False
    songCount: int = 0
    duration: int = 0
    coverArt: str | None = None
    entry: list[ChildEntry] = []
