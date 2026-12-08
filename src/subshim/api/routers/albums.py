"""Album list endpoints: getAlbumList, getRandomSongs, getSongsByGenre."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, Response

from subshim.api import routes
from subshim.api.auth import get_current_client
from subshim.api.models import (
    AlbumList,
    AlbumListResponse,
    RandomSongs,
    RandomSongsResponse,
    SongsByGenre,
    SongsByGenreResponse,
)

router: APIRouter = APIRouter()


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
) -> Response:
    # TODO: implement
    return routes.render_response(AlbumListResponse(albumList=AlbumList()), f)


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
    # TODO: implement
    return routes.render_response(RandomSongsResponse(randomSongs=RandomSongs()), f)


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
    # TODO: implement
    return routes.render_response(SongsByGenreResponse(songsByGenre=SongsByGenre()), f)
