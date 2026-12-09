"""Search endpoints: search3, search2, search."""

from __future__ import annotations

import structlog
from fastapi import APIRouter, Depends, Query, Request, Response

from subshim.api import routes
from subshim.api.auth import get_current_client
from subshim.api.models import (
    AlbumEntry,
    ArtistEntry,
    ChildEntry,
    Search3Response,
    SearchResult3,
    SubsonicError,
    SubsonicErrorResponse,
)
from subshim.services.library import ProviderUnavailableError

router: APIRouter = APIRouter()
logger = structlog.get_logger()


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
    try:
        result = await library.search_all(
            query,
            limit=max(songCount, limit),
            artist_count=artistCount,
            album_count=albumCount,
        )
    except ProviderUnavailableError as exc:
        logger.warning("search_all_failed", error=str(exc))
        return routes.render_response(
            SubsonicErrorResponse(
                error=SubsonicError(code=0, message="No search provider available")
            ),
            f,
        )

    songs = []
    for track in result.tracks[:songCount]:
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

    artists = []
    for artist in result.artists[:artistCount]:
        artists.append(
            ArtistEntry(
                id=artist.id,
                name=artist.name,
            )
        )

    albums = []
    for album in result.albums[:albumCount]:
        albums.append(
            AlbumEntry(
                id=album.id,
                name=album.title,
                coverArt=album.cover_url,
                artist=album.artist or "",
                artistId=album.id.split(":")[0] + ":artist:" + (album.artist or ""),
                songCount=album.track_count,
                duration=album.duration_seconds,
                year=album.year,
                genre=album.genre,
            )
        )

    return routes.render_response(
        Search3Response(
            searchResult3=SearchResult3(
                artist=artists,
                album=albums,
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
