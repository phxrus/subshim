from __future__ import annotations

from typing import Any
from xml.etree import ElementTree as ET

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from subshim.api.auth import get_current_client
from subshim.api.models import (
    AlbumDetail,
    AlbumList,
    AlbumListResponse,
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
    LicenseInfo,
    LicenseResponse,
    MusicFolder,
    MusicFolders,
    MusicFoldersResponse,
    PingResponse,
    PlaylistDetail,
    PlaylistResponse,
    Playlists,
    PlaylistsResponse,
    RandomSongs,
    RandomSongsResponse,
    Search3Response,
    SearchResult3,
    SongsByGenre,
    SongsByGenreResponse,
    SubsonicError,
    SubsonicErrorResponse,
    SubsonicResponseBase,
)
from subshim.core.models import Quality
from subshim.core.storage import TrackIndex
from subshim.services.library import LibraryService
from subshim.services.stream import StreamService

logger = structlog.get_logger()

router = APIRouter(prefix="/rest", tags=["subsonic"])


# --- Format helper ---
def get_format(request: Request, f: str | None = Query(None, alias="f")) -> str:
    """Определить формат ответа: json (default) или xml."""
    return (f or request.query_params.get("format") or "json").lower()


def render_response(data: BaseModel, response_format: str) -> Response:
    """Отрендерить ответ в JSON или XML."""
    content = data.model_dump(mode="json", by_alias=True, exclude_none=True)
    if response_format == "xml":
        # Простой XML (можно улучшить через dicttoxml)
        root = ET.Element("subsonic-response")
        _dict_to_xml(root, content)
        xml_bytes = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        return Response(content=xml_bytes, media_type="application/xml")
    # JSON — оборачиваем в subsonic-response, JSONResponse сам закодирует
    wrapped = {"subsonic-response": content}
    return JSONResponse(content=wrapped)


def _dict_to_xml(parent: ET.Element, data: Any, key: str | None = None) -> None:
    """Рекурсивное преобразование dict в XML."""

    if isinstance(data, dict):
        for k, v in data.items():
            child = ET.SubElement(parent, k)
            _dict_to_xml(child, v, k)
    elif isinstance(data, list):
        for item in data:
            child = ET.SubElement(parent, key or "item")
            _dict_to_xml(child, item, key)
    else:
        parent.text = str(data) if data is not None else ""


# --- Dependency for services ---
def get_library() -> LibraryService:
    from subshim.api.main import get_library_service

    return get_library_service()


def get_stream() -> StreamService:
    from subshim.api.main import get_stream_service

    return get_stream_service()


def get_storage() -> TrackIndex:
    from subshim.api.main import get_storage as _get_storage

    return _get_storage()


# The above imports are inside functions to avoid circular imports
# (api/main.py imports routes, routes imports api/main for DI functions)
# This is a known pattern for FastAPI dependency injection.


# --- Ping ---
@router.get("/ping")
@router.get("/ping.view")
async def ping(request: Request, f: str = Depends(get_format)) -> Response:
    return render_response(PingResponse(), f)


# --- Get License ---
@router.get("/getLicense")
@router.get("/getLicense.view")
async def get_license(request: Request, f: str = Depends(get_format)) -> Response:
    return render_response(LicenseResponse(license=LicenseInfo()), f)


# --- Music Folders ---
@router.get("/getMusicFolders")
@router.get("/getMusicFolders.view")
async def get_music_folders(
    request: Request,
    f: str = Depends(get_format),
    client: str = Depends(get_current_client),
) -> Response:
    from subshim.api.main import get_provider_registry

    registry = get_provider_registry()
    folders = [MusicFolder(id=p.id, name=p.name) for p in registry.all()]
    return render_response(
        MusicFoldersResponse(musicFolders=MusicFolders(musicFolder=folders)), f
    )


# --- Indexes (Artists) ---
@router.get("/getIndexes")
@router.get("/getIndexes.view")
async def get_indexes(
    request: Request,
    f: str = Depends(get_format),
    client: str = Depends(get_current_client),
    ifModifiedSince: str | None = Query(None),
) -> Response:
    library = get_library()
    indexes_data = await library.get_indexes()
    # Convert to Subsonic format
    index_entries = []
    for idx in indexes_data:
        index_entries.append(
            IndexEntry(
                name=idx.name,
                artist=[ArtistEntry(id=a.id, name=a.name) for a in idx.artists],
            )
        )
    return render_response(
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
    f: str = Depends(get_format),
    client: str = Depends(get_current_client),
    id: str = Query(...),
) -> Response:
    library = get_library()
    directory = await library.get_music_directory(id)
    if not directory:
        return render_response(
            SubsonicErrorResponse(
                error=SubsonicError(code=70, message="Directory not found")
            ),
            f,
        )

    children = []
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
            )
        )

    return render_response(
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
    f: str = Depends(get_format),
    client: str = Depends(get_current_client),
    id: str = Query(...),
) -> Response:
    library = get_library()
    album = await library.get_album(id)
    if not album:
        return render_response(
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
            )
        )

    return render_response(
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
    f: str = Depends(get_format),
    client: str = Depends(get_current_client),
    id: str = Query(...),
) -> Response:
    library = get_library()
    artist = await library.get_artist(id)
    if not artist:
        return render_response(
            SubsonicErrorResponse(
                error=SubsonicError(code=70, message="Artist not found")
            ),
            f,
        )

    # Для MVP возвращаем пустой список альбомов (нужен отдельный метод)
    return render_response(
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


# --- Search3 (OpenSubsonic) ---
@router.get("/search3")
@router.get("/search3.view")
async def search3(
    request: Request,
    f: str = Depends(get_format),
    client: str = Depends(get_current_client),
    query: str = Query(...),
    offset: int = Query(0),
    limit: int = Query(20),
    artistCount: int = Query(10),
    albumCount: int = Query(10),
    songCount: int = Query(20),
) -> Response:
    library = get_library()
    tracks = await library.search(query, limit=max(songCount, limit))

    songs = []
    for track in tracks[:songCount]:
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
            )
        )

    return render_response(
        Search3Response(
            searchResult3=SearchResult3(
                artist=[],  # TODO: artist search
                album=[],  # TODO: album search
                song=songs,
            )
        ),
        f,
    )


# --- Search2 (legacy alias) ---
@router.get("/search2")
@router.get("/search2.view")
async def search2(
    request: Request,
    f: str = Depends(get_format),
    client: str = Depends(get_current_client),
    query: str = Query(...),
    offset: int = Query(0),
    limit: int = Query(20),
    artistCount: int = Query(10),
    albumCount: int = Query(10),
    songCount: int = Query(20),
) -> Response:
    return await search3(
        request, f, client, query, offset, limit, artistCount, albumCount, songCount
    )


# --- Search (legacy alias) ---
@router.get("/search")
@router.get("/search.view")
async def search(
    request: Request,
    f: str = Depends(get_format),
    client: str = Depends(get_current_client),
    query: str = Query(...),
    offset: int = Query(0),
    limit: int = Query(20),
) -> Response:
    return await search3(request, f, client, query, offset, limit, 10, 10, limit)


# --- Stream ---
@router.get("/stream")
@router.get("/stream.view")
async def stream(
    request: Request,
    client: str = Depends(get_current_client),
    id: str = Query(...),
    format_: str | None = Query(
        None, alias="format"
    ),  # Subsonic format param (mp3, flac, etc.)
    bitRate: int | None = Query(None),
    timeOffset: str | None = Query(None),
    size: int | None = Query(None),
    maxBitRate: int | None = Query(None),
) -> Response:
    stream_service = get_stream()

    # Определяем качество по bitRate/maxBitRate
    quality = None
    target_bitrate = bitRate or maxBitRate
    if target_bitrate:
        if target_bitrate >= 1411:
            quality = Quality.LOSSLESS
        elif target_bitrate >= 320:
            quality = Quality.HIGH
        elif target_bitrate >= 160:
            quality = Quality.MEDIUM
        else:
            quality = Quality.LOW

    try:
        handle = await stream_service.open_stream(id, quality=quality)
    except Exception as e:  # noqa: BLE001
        return JSONResponse(
            content=SubsonicErrorResponse(
                error=SubsonicError(code=0, message=f"Stream failed: {e}")
            ).model_dump(),
            status_code=500,
        )

    # Range request support
    request.headers.get("Range")
    headers = {
        "Content-Type": handle.content_type,
        "Accept-Ranges": "bytes",
    }
    if handle.content_length:
        headers["Content-Length"] = str(handle.content_length)

    return StreamingResponse(
        handle,
        headers=headers,
        media_type=handle.content_type,
    )


# --- Download ---
@router.get("/download")
@router.get("/download.view")
async def download(
    request: Request,
    client: str = Depends(get_current_client),
    id: str = Query(...),
) -> Response:
    # Для MVP - то же что stream, но с Content-Disposition
    stream_service = get_stream()
    try:
        handle = await stream_service.open_stream(id)
    except Exception as e:  # noqa: BLE001
        return JSONResponse(
            content=SubsonicErrorResponse(
                error=SubsonicError(code=0, message=f"Download failed: {e}")
            ).model_dump(),
            status_code=500,
        )

    headers = {
        "Content-Type": handle.content_type,
        "Content-Disposition": f'attachment; filename="track.{handle.content_type.split("/")[-1]}"',
        "Accept-Ranges": "bytes",
    }
    if handle.content_length:
        headers["Content-Length"] = str(handle.content_length)

    return StreamingResponse(
        handle,
        headers=headers,
        media_type=handle.content_type,
    )


# --- Get Cover Art ---
@router.get("/getCoverArt")
@router.get("/getCoverArt.view")
async def get_cover_art(
    request: Request,
    client: str = Depends(get_current_client),
    id: str = Query(...),
    size: int | None = Query(None),
) -> Response:
    stream_service = get_stream()
    try:
        cover_bytes = await stream_service.get_cover(id)
    except NotImplementedError:
        return JSONResponse(
            content=SubsonicErrorResponse(
                error=SubsonicError(code=70, message="Cover art not available")
            ).model_dump(),
            status_code=404,
        )
    except Exception as e:  # noqa: BLE001
        return JSONResponse(
            content=SubsonicErrorResponse(
                error=SubsonicError(code=0, message=f"Cover failed: {e}")
            ).model_dump(),
            status_code=500,
        )

    # Определяем content-type
    if cover_bytes.startswith(b"\xff\xd8"):
        content_type = "image/jpeg"
    elif cover_bytes.startswith(b"\x89PNG"):
        content_type = "image/png"
    else:
        content_type = "image/jpeg"

    headers = {
        "Content-Type": content_type,
        "Content-Length": str(len(cover_bytes)),
        "Cache-Control": "public, max-age=31536000",
    }

    return Response(content=cover_bytes, headers=headers, media_type=content_type)


# --- Album List ---
@router.get("/getAlbumList")
@router.get("/getAlbumList.view")
async def get_album_list(
    request: Request,
    f: str = Depends(get_format),
    client: str = Depends(get_current_client),
    type: str = Query("newest"),
    size: int = Query(10),
    offset: int = Query(0),
) -> Response:
    # TODO: implement
    return render_response(AlbumListResponse(albumList=AlbumList()), f)


# --- Random Songs ---
@router.get("/getRandomSongs")
@router.get("/getRandomSongs.view")
async def get_random_songs(
    request: Request,
    f: str = Depends(get_format),
    client: str = Depends(get_current_client),
    size: int = Query(10),
    genre: str | None = Query(None),
    fromYear: int | None = Query(None),
    toYear: int | None = Query(None),
    musicFolderId: str | None = Query(None),
) -> Response:
    # TODO: implement
    return render_response(RandomSongsResponse(randomSongs=RandomSongs()), f)


# --- Songs by Genre ---
@router.get("/getSongsByGenre")
@router.get("/getSongsByGenre.view")
async def get_songs_by_genre(
    request: Request,
    f: str = Depends(get_format),
    client: str = Depends(get_current_client),
    genre: str = Query(...),
    count: int = Query(10),
    offset: int = Query(0),
) -> Response:
    # TODO: implement
    return render_response(SongsByGenreResponse(songsByGenre=SongsByGenre()), f)


# --- Playlists (stubs) ---
@router.get("/getPlaylists")
@router.get("/getPlaylists.view")
async def get_playlists(
    request: Request,
    f: str = Depends(get_format),
    client: str = Depends(get_current_client),
) -> Response:
    return render_response(PlaylistsResponse(playlists=Playlists()), f)


@router.get("/getPlaylist")
@router.get("/getPlaylist.view")
async def get_playlist(
    request: Request,
    f: str = Depends(get_format),
    client: str = Depends(get_current_client),
    id: str = Query(...),
) -> Response:
    return render_response(
        PlaylistResponse(
            playlist=PlaylistDetail(id=id, name="", owner="", songCount=0)
        ),
        f,
    )


# --- Star / Unstar / SetRating ---
def _resolve_track_id(track_id: str, storage: TrackIndex) -> tuple[str, str]:
    """Resolve track_id to (provider, external_id). Uses default provider if no prefix."""
    if ":" in track_id:
        provider_id, external_id = track_id.split(":", 1)
    else:
        # Get default provider from registry (via storage context or fallback)
        from subshim.api.main import get_provider_registry

        registry = get_provider_registry()
        default_provider = registry.get_default()
        if not default_provider:
            raise HTTPException(status_code=400, detail="No default provider available")
        provider_id = default_provider.id
        external_id = track_id
    return provider_id, external_id


@router.get("/star")
@router.get("/star.view")
async def star(
    request: Request,
    f: str = Depends(get_format),
    client: str = Depends(get_current_client),
    id: str = Query(...),
    albumId: str | None = Query(None),
    artistId: str | None = Query(None),
) -> Response:
    """Mark track as starred (starred=1)."""
    storage = get_storage()
    provider, external_id = _resolve_track_id(id, storage)
    await storage.update_flags(provider, external_id, starred=True)
    library = get_library()
    await library.promote_if_needed(provider, external_id)
    return render_response(SubsonicResponseBase(), f)


@router.get("/unstar")
@router.get("/unstar.view")
async def unstar(
    request: Request,
    f: str = Depends(get_format),
    client: str = Depends(get_current_client),
    id: str = Query(...),
) -> Response:
    """Unmark track as starred (starred=0)."""
    storage = get_storage()
    provider, external_id = _resolve_track_id(id, storage)
    await storage.update_flags(provider, external_id, starred=False)
    return render_response(SubsonicResponseBase(), f)


@router.get("/setRating")
@router.get("/setRating.view")
async def set_rating(
    request: Request,
    f: str = Depends(get_format),
    client: str = Depends(get_current_client),
    id: str = Query(...),
    rating: int = Query(...),
) -> Response:
    """Set track rating (0-5)."""
    if rating < 0 or rating > 5:
        raise HTTPException(status_code=400, detail="Rating must be between 0 and 5")
    storage = get_storage()
    provider, external_id = _resolve_track_id(id, storage)
    await storage.update_flags(provider, external_id, rating=rating)
    library = get_library()
    await library.promote_if_needed(provider, external_id)
    return render_response(SubsonicResponseBase(), f)
