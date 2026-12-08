"""Search endpoints: search3, search2, search."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, Response

from subshim.api import routes
from subshim.api.auth import get_current_client
from subshim.api.models import (
    ChildEntry,
    Search3Response,
    SearchResult3,
)

router: APIRouter = APIRouter()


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
    library = routes.get_library()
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

    return routes.render_response(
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
    f: str = Depends(routes.get_format),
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
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    query: str = Query(...),
    offset: int = Query(0),
    limit: int = Query(20),
) -> Response:
    return await search3(request, f, client, query, offset, limit, 10, 10, limit)
