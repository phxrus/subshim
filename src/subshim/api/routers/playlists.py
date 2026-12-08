"""Playlist endpoints: getPlaylists, getPlaylist."""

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
)
from subshim.api.routers.albums import child_entry_from_track

router: APIRouter = APIRouter()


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
    # id приходит составным (<provider>:<external_id>), upstream ждёт external_id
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
        PlaylistResponse(
            playlist=PlaylistDetail(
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
        ),
        f,
    )
