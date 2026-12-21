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
from subshim.services.library import ProviderUnavailableError

router: APIRouter = APIRouter()
logger = structlog.get_logger()


async def _search_payload(
    query: str,
    *,
    f: str,
    limit: int,
    artist_count: int,
    album_count: int,
    song_count: int,
) -> SearchResult3 | Response:
    library = routes.get_library()
    try:
        result = await library.search_all(
            query,
            limit=max(song_count, limit),
            artist_count=artist_count,
            album_count=album_count,
        )
    except ProviderUnavailableError as exc:
        logger.warning("search_all_failed", error=str(exc))
        return routes.render_response(
            SubsonicErrorResponse(
                error=SubsonicError(code=0, message="No search provider available")
            ),
            f,
        )

    return SearchResult3(
        artist=[
            artist_entry_from_artist(artist) for artist in result.artists[:artist_count]
        ],
        album=[album_entry_from_album(album) for album in result.albums[:album_count]],
        song=[child_entry_from_track(track) for track in result.tracks[:song_count]],
    )


# --- Search3 (OpenSubsonic) ---
@router.get("/search3")
@router.get("/search3.view")
async def search3(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    query: str = Query(...),
    offset: int = Query(0),
    limit: int = Query(20),
    artistCount: int = Query(10),
    albumCount: int = Query(10),
    songCount: int = Query(20),
) -> Response:
    payload = await _search_payload(
        query,
        f=f,
        limit=max(songCount, limit),
        artist_count=artistCount,
        album_count=albumCount,
        song_count=songCount,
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
    offset: int = Query(0),
    limit: int = Query(20),
    artistCount: int = Query(10),
    albumCount: int = Query(10),
    songCount: int = Query(20),
) -> Response:
    payload = await _search_payload(
        query,
        f=f,
        limit=max(songCount, limit),
        artist_count=artistCount,
        album_count=albumCount,
        song_count=songCount,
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
    offset: int = Query(0),
    limit: int = Query(20),
) -> Response:
    payload = await _search_payload(
        query,
        f=f,
        limit=limit,
        artist_count=10,
        album_count=10,
        song_count=limit,
    )
    if isinstance(payload, Response):
        return payload
    return routes.render_response(SearchResponse(searchResult=payload), f)
