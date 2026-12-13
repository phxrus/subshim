"""Browse endpoints: indexes, music directory, album, artist."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, Response

from subshim.api import routes
from subshim.api.auth import get_current_client
from subshim.api.models import (
    AlbumDetail,
    AlbumResponse,
    ArtistDetail,
    ArtistEntry,
    ArtistResponse,
    ChildEntry,
    Directory,
    DirectoryResponse,
    IndexEntry,
    Indexes,
    IndexesResponse,
    SubsonicError,
    SubsonicErrorResponse,
)
from subshim.core.models import Track

router: APIRouter = APIRouter()


async def _starred_map(tracks: list[Track]) -> dict[str, str | None]:
    """A single batched starred check for all tracks in the list.

    Returns a dict track_id -> updated_at | None. Unstarred tracks are None.
    """
    storage = routes.get_storage()
    keys: list[tuple[str, str]] = []
    track_keys: list[tuple[str, tuple[str, str]]] = []
    for t in tracks:
        key = routes._resolve_track_id(t.id, storage)
        keys.append(key)
        track_keys.append((t.id, key))
    starred_map = await storage.get_starred_map(keys)
    return {track_id: starred_map.get(key) for track_id, key in track_keys}


# --- Indexes (Artists) ---
@router.get("/getIndexes")
@router.get("/getIndexes.view")
async def get_indexes(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    ifModifiedSince: str | None = Query(None),
) -> Response:
    library = routes.get_library()
    indexes_data = await library.get_indexes()
    index_entries = []
    for idx in indexes_data:
        index_entries.append(
            IndexEntry(
                name=idx.name,
                artist=[ArtistEntry(id=a.id, name=a.name) for a in idx.artists],
            )
        )
    return routes.render_response(
        IndexesResponse(
            indexes=Indexes(lastModified="2026-01-01T00:00:00Z", index=index_entries)
        ),
        f,
    )


# --- Music Directory ---
@router.get("/getMusicDirectory")
@router.get("/getMusicDirectory.view")
async def get_music_directory(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    id: str = Query(...),
) -> Response:
    library = routes.get_library()
    directory = await library.get_music_directory(id)
    if not directory:
        return routes.render_response(
            SubsonicErrorResponse(
                error=SubsonicError(code=70, message="Directory not found")
            ),
            f,
        )
    if directory.degraded:
        return routes.render_response(
            SubsonicErrorResponse(
                error=SubsonicError(
                    code=0, message="Upstream provider error: album list unavailable"
                )
            ),
            f,
        )

    children: list[ChildEntry] = []
    for subdir in directory.subdirectories:
        children.append(
            ChildEntry(
                id=subdir.id,
                title=subdir.name,
                artist=subdir.artist,
                album=subdir.name if ":album:" in subdir.id else None,
                year=subdir.year,
                coverArt=subdir.cover_url,
                isDir=True,
                parent=directory.id,
                albumId=subdir.id if ":album:" in subdir.id else None,
                artistId=subdir.id if ":artist:" in subdir.id else None,
            )
        )

    starred = await _starred_map(directory.children)
    for track in directory.children:
        children.append(
            ChildEntry(
                id=track.id,
                title=track.title,
                artist=track.artist,
                album=track.album,
                duration=track.duration_seconds,
                track=track.track_number,
                year=track.year,
                genre=track.genre,
                coverArt=track.cover_url,
                size=track.file_size,
                contentType=track.codec,
                suffix=track.codec,
                bitRate=track.bitrate,
                path=track.local_path,
                isDir=False,
                parent=directory.id,
                starred=starred.get(track.id),
            )
        )

    return routes.render_response(
        DirectoryResponse(
            directory=Directory(
                id=directory.id,
                name=directory.name,
                parent=directory.parent,
                child=children,
            )
        ),
        f,
    )


# --- Album ---
@router.get("/getAlbum")
@router.get("/getAlbum.view")
async def get_album(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    id: str = Query(...),
) -> Response:
    library = routes.get_library()
    album = await library.get_album(id)
    if not album:
        return routes.render_response(
            SubsonicErrorResponse(
                error=SubsonicError(code=70, message="Album not found")
            ),
            f,
        )

    songs = []
    starred = await _starred_map(album.tracks)
    for track in album.tracks:
        songs.append(
            ChildEntry(
                id=track.id,
                title=track.title,
                artist=track.artist,
                album=track.album,
                duration=track.duration_seconds,
                track=track.track_number,
                year=track.year,
                genre=track.genre,
                coverArt=track.cover_url,
                size=track.file_size,
                contentType=track.codec,
                suffix=track.codec,
                bitRate=track.bitrate,
                path=track.local_path,
                starred=starred.get(track.id),
            )
        )

    return routes.render_response(
        AlbumResponse(
            album=AlbumDetail(
                id=album.id,
                name=album.title,
                coverArt=album.cover_url,
                artist=album.artist,
                artistId=album.id.split(":")[0] + ":artist:" + (album.artist or ""),
                songCount=album.track_count,
                duration=album.duration_seconds,
                year=album.year,
                genre=album.genre,
                song=songs,
            )
        ),
        f,
    )


# --- Artist ---
@router.get("/getArtist")
@router.get("/getArtist.view")
async def get_artist(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    id: str = Query(...),
) -> Response:
    library = routes.get_library()
    artist = await library.get_artist(id)
    if not artist:
        return routes.render_response(
            SubsonicErrorResponse(
                error=SubsonicError(code=70, message="Artist not found")
            ),
            f,
        )

    return routes.render_response(
        ArtistResponse(
            artist=ArtistDetail(
                id=artist.id,
                name=artist.name,
                coverArt=artist.cover_url,
                artistId=artist.id,
                albumCount=artist.album_count,
                album=[],
            )
        ),
        f,
    )
