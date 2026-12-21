"""Album list endpoints: getAlbumList, getRandomSongs, getSongsByGenre."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, Response

from subshim.api import routes
from subshim.api.auth import get_current_client
from subshim.api.errors import SubsonicError
from subshim.api.models import (
    AlbumEntry,
    AlbumList,
    AlbumList2Response,
    AlbumListResponse,
    RandomSongs,
    RandomSongsResponse,
    SongsByGenre,
    SongsByGenreResponse,
    album_entry_from_album,
    child_entry_from_track,
)

router: APIRouter = APIRouter()

ALBUM_LIST_TYPES = frozenset(
    {
        "newest",
        "random",
        "frequent",
        "recent",
        "alphabeticalByName",
        "alphabeticalByArtist",
        "starred",
        "byYear",
    }
)


async def _album_list_entries(
    list_type: str, size: int, offset: int
) -> list[AlbumEntry]:
    if list_type not in ALBUM_LIST_TYPES:
        raise SubsonicError(code=10, message=f"Invalid album list type: {list_type}")
    provider = routes.get_provider_registry().get_default()
    albums = (
        await provider.get_album_list(list_type, size=size, offset=offset)
        if provider is not None
        else []
    )
    return [album_entry_from_album(album) for album in albums]


# --- Album List ---
@router.get("/getAlbumList")
@router.get("/getAlbumList.view")
async def get_album_list(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    type: str = Query("newest"),
    size: int = Query(10),
    offset: int = Query(0),
    musicFolderId: str | None = Query(None),
) -> Response:
    entries = await _album_list_entries(type, size, offset)
    return routes.render_response(
        AlbumListResponse(albumList=AlbumList(album=entries)), f
    )


@router.get("/getAlbumList2")
@router.get("/getAlbumList2.view")
async def get_album_list2(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    type: str = Query("newest"),
    size: int = Query(10),
    offset: int = Query(0),
    musicFolderId: str | None = Query(None),
) -> Response:
    entries = await _album_list_entries(type, size, offset)
    return routes.render_response(
        AlbumList2Response(albumList2=AlbumList(album=entries)), f
    )


# --- Random Songs ---
@router.get("/getRandomSongs")
@router.get("/getRandomSongs.view")
async def get_random_songs(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    size: int = Query(10),
    genre: str | None = Query(None),
    fromYear: int | None = Query(None),
    toYear: int | None = Query(None),
    musicFolderId: str | None = Query(None),
) -> Response:
    provider = routes.get_provider_registry().get_default()
    tracks = (
        await provider.get_random_songs(
            size=size, genre=genre, from_year=fromYear, to_year=toYear
        )
        if provider is not None
        else []
    )
    return routes.render_response(
        RandomSongsResponse(
            randomSongs=RandomSongs(song=[child_entry_from_track(t) for t in tracks])
        ),
        f,
    )


# --- Songs by Genre ---
@router.get("/getSongsByGenre")
@router.get("/getSongsByGenre.view")
async def get_songs_by_genre(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    genre: str = Query(...),
    count: int = Query(10),
    offset: int = Query(0),
) -> Response:
    provider = routes.get_provider_registry().get_default()
    tracks = (
        await provider.get_songs_by_genre(genre, count=count, offset=offset)
        if provider is not None
        else []
    )
    return routes.render_response(
        SongsByGenreResponse(
            songsByGenre=SongsByGenre(song=[child_entry_from_track(t) for t in tracks])
        ),
        f,
    )
