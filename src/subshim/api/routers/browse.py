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

router: APIRouter = APIRouter()


async def _starred_flag(track_id: str) -> str | None:
    """Вернуть дату добавления в избранное (updated_at) или None.

    Это N+1 запрос к SQLite на каждый трек списка — допустимо для MVP,
    отдельный батч-метод хранилища появится позже.
    """
    storage = routes.get_storage()
    provider, external_id = routes._resolve_track_id(track_id, storage)
    mapping = await storage.get(provider, external_id)
    if mapping is not None and mapping.starred:
        return mapping.updated_at
    return None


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
                starred=await _starred_flag(track.id),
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
                starred=await _starred_flag(track.id),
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
