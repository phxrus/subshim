"""Search endpoints: search3, search2, search."""

from __future__ import annotations

import structlog
from fastapi import APIRouter, Depends, Query, Request, Response

from subshim.api import routes
from subshim.api.auth import get_current_client
from subshim.api.models import (
    Search2Response,
    Search3Response,
    SearchResponse,
    SearchResult3,
    SubsonicError,
    SubsonicErrorResponse,
    album_entry_from_album,
    artist_entry_from_artist,
    child_entry_from_track,
)
from subshim.api.routers.browse import _music_folder_ids
from subshim.core.config import get_settings
from subshim.services.library import ProviderUnavailableError

router: APIRouter = APIRouter()
logger = structlog.get_logger()

#: Hard cap on ``songCount`` (``songCount`` query param) so a single search
#: response cannot be inflated past a sane page size. Clients that need more
#: page through results with ``songOffset``.
MAX_SONG_COUNT = 50


async def _search_payload(
    query: str,
    *,
    f: str,
    song_count: int,
    song_offset: int,
    artist_count: int,
    artist_offset: int,
    album_count: int,
    album_offset: int,
    music_folder_ids: list[str] | None = None,
    expose_provider_identifiers: bool = False,
) -> SearchResult3 | Response:
    library = routes.get_library()
    capped_song_count = min(song_count, MAX_SONG_COUNT)
    try:
        result = await library.search_all(
            query,
            limit=capped_song_count,
            artist_count=artist_count,
            album_count=album_count,
            song_offset=song_offset,
            artist_offset=artist_offset,
            album_offset=album_offset,
            music_folder_ids=music_folder_ids,
        )
    except ProviderUnavailableError as exc:
        logger.warning("search_all_failed", error=str(exc))
        return routes.render_response(
            SubsonicErrorResponse(
                error=SubsonicError(code=0, message="No search provider available")
            ),
            f,
        )

    songs = result.tracks[:song_count]
    hires = await routes.get_hires_map(songs)
    return SearchResult3(
        artist=[
            artist_entry_from_artist(artist) for artist in result.artists[:artist_count]
        ],
        album=[album_entry_from_album(album) for album in result.albums[:album_count]],
        song=[
            child_entry_from_track(
                track,
                hires=hires.get(track.id),
                expose_provider_identifiers=expose_provider_identifiers,
            )
            for track in songs
        ],
    )


def _resolve_song_params(
    request: Request,
    *,
    offset: int,
    limit: int,
    song_offset: int,
    song_count: int,
) -> tuple[int, int]:
    """Resolve ``songOffset``/``songCount`` with legacy aliases as fallbacks.

    The Subsonic per-type spelling wins when both spellings are supplied;
    otherwise ``offset``/``limit`` remain accepted aliases.
    """
    params = request.query_params
    resolved_offset = song_offset if "songOffset" in params else offset
    resolved_count = song_count if "songCount" in params else limit
    return resolved_count, resolved_offset


# --- Search3 (OpenSubsonic) ---
@router.get("/search3")
@router.get("/search3.view")
async def search3(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    query: str = Query(...),
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=0),
    songOffset: int = Query(0, ge=0),
    artistCount: int = Query(10, ge=0),
    artistOffset: int = Query(0, ge=0),
    albumCount: int = Query(10, ge=0),
    albumOffset: int = Query(0, ge=0),
    songCount: int = Query(20, ge=0),
    musicFolderId: list[str] | None = Query(None),  # noqa: B008 - repeated Subsonic param
) -> Response:
    resolved_song_count, resolved_song_offset = _resolve_song_params(
        request,
        offset=offset,
        limit=limit,
        song_offset=songOffset,
        song_count=songCount,
    )
    payload = await _search_payload(
        query,
        f=f,
        song_count=resolved_song_count,
        song_offset=resolved_song_offset,
        artist_count=artistCount,
        artist_offset=artistOffset,
        album_count=albumCount,
        album_offset=albumOffset,
        music_folder_ids=_music_folder_ids(musicFolderId),
        expose_provider_identifiers=get_settings().subsonic.expose_provider_identifiers,
    )
    if isinstance(payload, Response):
        return payload
    return routes.render_response(Search3Response(searchResult3=payload), f)


# --- Search2 (legacy alias) ---
@router.get("/search2")
@router.get("/search2.view")
async def search2(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    query: str = Query(...),
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=0),
    songOffset: int = Query(0, ge=0),
    artistCount: int = Query(10, ge=0),
    artistOffset: int = Query(0, ge=0),
    albumCount: int = Query(10, ge=0),
    albumOffset: int = Query(0, ge=0),
    songCount: int = Query(20, ge=0),
    musicFolderId: list[str] | None = Query(None),  # noqa: B008 - repeated Subsonic param
) -> Response:
    resolved_song_count, resolved_song_offset = _resolve_song_params(
        request,
        offset=offset,
        limit=limit,
        song_offset=songOffset,
        song_count=songCount,
    )
    payload = await _search_payload(
        query,
        f=f,
        song_count=resolved_song_count,
        song_offset=resolved_song_offset,
        artist_count=artistCount,
        artist_offset=artistOffset,
        album_count=albumCount,
        album_offset=albumOffset,
        music_folder_ids=_music_folder_ids(musicFolderId),
    )
    if isinstance(payload, Response):
        return payload
    return routes.render_response(Search2Response(searchResult2=payload), f)


# --- Search (legacy alias) ---
@router.get("/search")
@router.get("/search.view")
async def search(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    query: str = Query(...),
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=0),
) -> Response:
    payload = await _search_payload(
        query,
        f=f,
        song_count=limit,
        song_offset=offset,
        artist_count=10,
        artist_offset=0,
        album_count=10,
        album_offset=0,
    )
    if isinstance(payload, Response):
        return payload
    return routes.render_response(SearchResponse(searchResult=payload), f)
