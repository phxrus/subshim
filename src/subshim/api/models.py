from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel


class SubsonicStatus(str, Enum):  # noqa: UP042 - StrEnum changes str() output
    OK = "ok"
    FAILED = "failed"


class SubsonicError(BaseModel):
    code: int
    message: str


class SubsonicResponseBase(BaseModel):
    status: SubsonicStatus = SubsonicStatus.OK
    version: str = "1.16.1"
    type: str = "subshim"
    serverVersion: str = "0.1.0"
    error: SubsonicError | None = None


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
    index: list[IndexEntry]


class IndexEntry(BaseModel):
    name: str
    artist: list[ArtistEntry]


class ArtistEntry(BaseModel):
    id: str
    name: str


# --- Music Directory ---
class DirectoryResponse(SubsonicResponseBase):
    directory: Directory


class Directory(BaseModel):
    id: str
    name: str
    parent: str | None = None
    child: list[ChildEntry] = []
    # For backward compatibility
    album: list[ChildEntry] = []
    song: list[ChildEntry] = []


class ChildEntry(BaseModel):
    id: str
    title: str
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


# --- Album ---
class AlbumResponse(SubsonicResponseBase):
    album: AlbumDetail


class AlbumDetail(BaseModel):
    id: str
    name: str
    coverArt: str | None = None
    artist: str | None = None
    artistId: str | None = None
    songCount: int = 0
    duration: int = 0
    created: str | None = None
    starred: str | None = None
    year: int | None = None
    genre: str | None = None
    song: list[ChildEntry] = []


# --- Artist ---
class ArtistResponse(SubsonicResponseBase):
    artist: ArtistDetail


class ArtistDetail(BaseModel):
    id: str
    name: str
    coverArt: str | None = None
    artistId: str | None = None
    albumCount: int = 0
    album: list[AlbumEntry] = []


class AlbumEntry(BaseModel):
    id: str
    name: str
    coverArt: str | None = None
    artist: str
    artistId: str
    songCount: int = 0
    duration: int = 0
    year: int | None = None
    genre: str | None = None


# --- Search3 (OpenSubsonic) ---
class Search3Response(SubsonicResponseBase):
    searchResult3: SearchResult3


class SearchResult3(BaseModel):
    artist: list[ArtistEntry] = []
    album: list[AlbumEntry] = []
    song: list[ChildEntry] = []


# --- Album List ---
class AlbumListResponse(SubsonicResponseBase):
    albumList: AlbumList


class AlbumList(BaseModel):
    album: list[AlbumEntry] = []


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


class PlaylistEntry(BaseModel):
    id: str
    name: str
    comment: str | None = None
    owner: str
    public: bool = False
    songCount: int = 0
    duration: int = 0
    created: str | None = None
    changed: str | None = None
    coverArt: str | None = None
    allowedUser: list[str] = []


class PlaylistResponse(SubsonicResponseBase):
    playlist: PlaylistDetail


class PlaylistDetail(BaseModel):
    id: str
    name: str
    comment: str | None = None
    owner: str
    public: bool = False
    songCount: int = 0
    duration: int = 0
    created: str | None = None
    changed: str | None = None
    coverArt: str | None = None
    entry: list[ChildEntry] = []


# --- Helpers for formatting the response ---
def to_subsonic_response(data: Any, format: str = "json") -> dict[str, Any]:
    """Convert a Pydantic model into a dict for the Subsonic response."""
    if hasattr(data, "model_dump"):
        return data.model_dump(mode="json", by_alias=True)  # type: ignore[no-any-return]
    return {}
