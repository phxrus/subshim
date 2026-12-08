"""Playlist endpoints: getPlaylists, getPlaylist."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, Response

from subshim.api import routes
from subshim.api.auth import get_current_client
from subshim.api.models import (
    PlaylistDetail,
    PlaylistResponse,
    Playlists,
    PlaylistsResponse,
)

router: APIRouter = APIRouter()


# --- Playlists (stubs) ---
@router.get("/getPlaylists")
@router.get("/getPlaylists.view")
async def get_playlists(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
) -> Response:
    return routes.render_response(PlaylistsResponse(playlists=Playlists()), f)


@router.get("/getPlaylist")
@router.get("/getPlaylist.view")
async def get_playlist(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    id: str = Query(...),
) -> Response:
    return routes.render_response(
        PlaylistResponse(
            playlist=PlaylistDetail(id=id, name="", owner="", songCount=0)
        ),
        f,
    )
