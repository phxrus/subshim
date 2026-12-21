"""Playlist endpoints: getPlaylists, getPlaylist, create/update/deletePlaylist."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, Response

from subshim.api import routes
from subshim.api.auth import get_current_client
from subshim.api.models import (
    PlaylistDetail,
    PlaylistEntry,
    PlaylistResponse,
    Playlists,
    PlaylistsResponse,
    SubsonicError,
    SubsonicErrorResponse,
    SubsonicResponseBase,
    child_entry_from_track,
)
from subshim.core.models import Playlist
from subshim.providers.subsonic.api import SubsonicError as SubsonicAPIError

router: APIRouter = APIRouter()


def _playlist_detail(playlist: Playlist) -> PlaylistDetail:
    return PlaylistDetail(
        id=playlist.id,
        name=playlist.name,
        comment=playlist.comment,
        owner=playlist.owner,
        public=playlist.public,
        songCount=playlist.song_count,
        duration=playlist.duration_seconds,
        created=playlist.created,
        changed=playlist.changed,
        coverArt=playlist.cover_url,
        entry=[child_entry_from_track(t) for t in playlist.entries],
    )


# --- Playlists ---
@router.get("/getPlaylists")
@router.get("/getPlaylists.view")
async def get_playlists(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    username: str | None = Query(None),
    offset: int = Query(0),
    size: int = Query(0),
) -> Response:
    provider = routes.get_provider_registry().get_default()
    playlists = await provider.get_playlists() if provider is not None else []
    entries = [
        PlaylistEntry(
            id=playlist.id,
            name=playlist.name,
            comment=playlist.comment,
            owner=playlist.owner,
            public=playlist.public,
            songCount=playlist.song_count,
            duration=playlist.duration_seconds,
            created=playlist.created,
            changed=playlist.changed,
            coverArt=playlist.cover_url,
        )
        for playlist in playlists
    ]
    return routes.render_response(
        PlaylistsResponse(playlists=Playlists(playlist=entries)), f
    )


@router.get("/getPlaylist")
@router.get("/getPlaylist.view")
async def get_playlist(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    id: str = Query(...),
) -> Response:
    provider = routes.get_provider_registry().get_default()
    external_id = id.split(":", 1)[1] if ":" in id else id
    playlist = (
        await provider.get_playlist(external_id) if provider is not None else None
    )
    if playlist is None:
        return routes.render_response(
            SubsonicErrorResponse(
                error=SubsonicError(code=70, message="Playlist not found")
            ),
            f,
        )

    return routes.render_response(
        PlaylistResponse(playlist=_playlist_detail(playlist)), f
    )


# --- createPlaylist (Subsonic spec: POST) ---
@router.get("/createPlaylist")
@router.get("/createPlaylist.view")
@router.post("/createPlaylist")
@router.post("/createPlaylist.view")
async def create_playlist(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    name: str = Query(...),
    songId: list[str] | None = Query(None),  # noqa: B008 - Subsonic clients may omit songId; FastAPI default
) -> Response:
    provider = routes.get_provider_registry().get_default()
    if provider is None:
        return routes.render_response(
            SubsonicErrorResponse(
                error=SubsonicError(code=0, message="No provider available")
            ),
            f,
        )

    try:
        playlist = await provider.create_playlist(name, song_ids=songId or [])
    except SubsonicAPIError as e:
        return routes.render_response(
            SubsonicErrorResponse(error=SubsonicError(code=e.code, message=e.message)),
            f,
        )
    except Exception as e:  # noqa: BLE001 - playlist router keeps the endpoint alive on provider failure
        return routes.render_response(
            SubsonicErrorResponse(
                error=SubsonicError(code=0, message=f"Create playlist failed: {e}")
            ),
            f,
        )

    return routes.render_response(
        PlaylistResponse(playlist=_playlist_detail(playlist)), f
    )


# --- updatePlaylist (Subsonic spec: POST) ---
@router.get("/updatePlaylist")
@router.get("/updatePlaylist.view")
@router.post("/updatePlaylist")
@router.post("/updatePlaylist.view")
async def update_playlist(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    playlistId: str = Query(...),
    name: str | None = Query(None),
    comment: str | None = Query(None),
    songId: list[str] | None = Query(None),  # noqa: B008 - Subsonic clients may omit songId; FastAPI default
) -> Response:
    provider = routes.get_provider_registry().get_default()
    if provider is None:
        return routes.render_response(
            SubsonicErrorResponse(
                error=SubsonicError(code=0, message="No provider available")
            ),
            f,
        )

    external_id = playlistId.split(":", 1)[1] if ":" in playlistId else playlistId

    try:
        await provider.update_playlist(
            external_id,
            name=name,
            comment=comment,
            song_ids=songId,
        )
    except SubsonicAPIError as e:
        if e.code == 70:
            return routes.render_response(
                SubsonicErrorResponse(
                    error=SubsonicError(code=70, message="Playlist not found")
                ),
                f,
            )
        return routes.render_response(
            SubsonicErrorResponse(error=SubsonicError(code=e.code, message=e.message)),
            f,
        )
    except Exception as e:  # noqa: BLE001 - playlist router keeps the endpoint alive on provider failure
        return routes.render_response(
            SubsonicErrorResponse(
                error=SubsonicError(code=0, message=f"Update playlist failed: {e}")
            ),
            f,
        )

    return routes.render_response(SubsonicResponseBase(), f)


# --- deletePlaylist (GET, per the Subsonic specification) ---
@router.get("/deletePlaylist")
@router.get("/deletePlaylist.view")
async def delete_playlist(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    id: str = Query(...),
) -> Response:
    provider = routes.get_provider_registry().get_default()
    if provider is None:
        return routes.render_response(
            SubsonicErrorResponse(
                error=SubsonicError(code=0, message="No provider available")
            ),
            f,
        )

    external_id = id.split(":", 1)[1] if ":" in id else id

    try:
        await provider.delete_playlist(external_id)
    except SubsonicAPIError as e:
        if e.code == 70:
            return routes.render_response(
                SubsonicErrorResponse(
                    error=SubsonicError(code=70, message="Playlist not found")
                ),
                f,
            )
        return routes.render_response(
            SubsonicErrorResponse(error=SubsonicError(code=e.code, message=e.message)),
            f,
        )
    except Exception as e:  # noqa: BLE001 - playlist router keeps the endpoint alive on provider failure
        return routes.render_response(
            SubsonicErrorResponse(
                error=SubsonicError(code=0, message=f"Delete playlist failed: {e}")
            ),
            f,
        )

    return routes.render_response(SubsonicResponseBase(), f)
