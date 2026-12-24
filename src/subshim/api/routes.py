"""Main API router - includes all sub-routers."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel

from subshim.adapters.lrclib import LrclibClient
from subshim.api.auth import get_current_client as _auth_get_current_client
from subshim.api.deps import (
    _resolve_track_id as _deps_resolve_track_id,
)
from subshim.api.deps import (
    get_current_client as _deps_get_current_client,
)
from subshim.api.deps import (
    get_format as _deps_get_format,
)
from subshim.api.deps import (
    get_library as _deps_get_library,
)
from subshim.api.deps import (
    get_provider_registry as _deps_get_provider_registry,
)
from subshim.api.deps import (
    get_storage as _deps_get_storage,
)
from subshim.api.deps import (
    get_stream as _deps_get_stream,
)
from subshim.api.deps import (
    render_response as _deps_render_response,
)
from subshim.api.models import (
    SubsonicError,
    SubsonicErrorResponse,
    SubsonicResponseBase,
)
from subshim.core.config import get_settings
from subshim.core.provider import ProviderRegistry
from subshim.core.storage import TrackIndex
from subshim.services.library import LibraryService
from subshim.services.lyrics import LyricsService
from subshim.services.negative_cache import NegativeTTLCache
from subshim.services.stream import StreamService


# --- Lyrics models (OpenSubsonic structuredLyrics + legacy lyrics) ---
class LyricLine(BaseModel):
    value: str
    start: int | None = None


class StructuredLyrics(BaseModel):
    displayArtist: str | None = None
    displayTitle: str
    lang: str = ""
    synced: bool
    line: list[LyricLine] = []


class LyricsList(BaseModel):
    structuredLyrics: list[StructuredLyrics] | None = None


class LyricsBySongIdResponse(SubsonicResponseBase):
    lyricsList: LyricsList


class Lyrics(BaseModel):
    artist: str | None = None
    title: str | None = None


class LyricsResponse(SubsonicResponseBase):
    lyrics: Lyrics


# Wrapper functions for backward compatibility with tests
# Tests patch these functions in this module
def get_format(request: Request, f: str | None = Query(None, alias="f")) -> str:
    return _deps_get_format(request, f)


def render_response(data: BaseModel, response_format: str) -> Response:
    return _deps_render_response(data, response_format)


def get_library() -> LibraryService:
    return _deps_get_library()


def get_stream() -> StreamService:
    return _deps_get_stream()


_lyrics_miss_cache: NegativeTTLCache | None = None


def get_lyrics_miss_cache() -> NegativeTTLCache:
    """Shared negative cache for lyrics misses (bounded TTL, configured)."""
    global _lyrics_miss_cache
    if _lyrics_miss_cache is None:
        lyrics = get_settings().lyrics
        _lyrics_miss_cache = NegativeTTLCache(
            ttl_seconds=lyrics.miss_cache_ttl_seconds,
            max_entries=lyrics.miss_cache_max_entries,
        )
    return _lyrics_miss_cache


def get_lyrics_service() -> LyricsService:
    return LyricsService(
        LrclibClient.create_default(), miss_cache=get_lyrics_miss_cache()
    )


def get_storage() -> TrackIndex:
    return _deps_get_storage()


def get_provider_registry() -> ProviderRegistry:
    return _deps_get_provider_registry()


def get_current_client(request: Request) -> str:
    return _deps_get_current_client(request)


def _resolve_track_id(track_id: str, storage: TrackIndex) -> tuple[str, str]:
    return _deps_resolve_track_id(track_id, storage)


# Re-export for backward compatibility with tests
__all__ = [
    "_resolve_track_id",
    "get_current_client",
    "get_format",
    "get_library",
    "get_lyrics_miss_cache",
    "get_lyrics_service",
    "get_provider_registry",
    "get_storage",
    "get_stream",
    "render_response",
    "router",
]

# Main router with /rest prefix and subsonic tag
router: APIRouter = APIRouter(prefix="/rest", tags=["subsonic"])

# Import router modules HERE (after wrapper functions are defined, before including)
# This avoids circular imports because router modules import routes at module level
# but only access wrapper functions at call time (inside endpoint functions)
from subshim.api.routers import (  # noqa: E402 - needs wrappers defined above
    albums,
    browse,
    media,
    playlists,
    ratings,
    search,
    system,
)

# Include all sub-routers
router.include_router(system.router)
router.include_router(browse.router)
router.include_router(search.router)
router.include_router(media.router)
router.include_router(albums.router)
router.include_router(ratings.router)
router.include_router(playlists.router)


# --- Lyrics (LRCLIB) ---
@router.get("/getLyricsBySongId")
@router.get("/getLyricsBySongId.view")
async def get_lyrics_by_song_id(
    request: Request,
    id: str = Query(...),
    f: str = Depends(get_format),
    client: str = Depends(_auth_get_current_client),
) -> Response:
    """Return OpenSubsonic ``lyricsList.structuredLyrics`` from LRCLIB."""
    track = await get_library().get_track(id)
    if track is None:
        return render_response(
            SubsonicErrorResponse(
                error=SubsonicError(code=70, message="Song not found")
            ),
            f,
        )

    service = get_lyrics_service()
    try:
        result = await service.fetch(track)
    finally:
        await service.aclose()

    structured = None
    if result is not None:
        structured = [
            StructuredLyrics(
                displayArtist=(
                    result.artist
                    if result.artist_provided
                    else (result.artist or track.artist)
                ),
                displayTitle=track.title,
                lang="",
                synced=result.synced,
                line=[
                    LyricLine(value=line.value, start=line.start)
                    for line in result.lines
                ],
            )
        ]
    return render_response(
        LyricsBySongIdResponse(lyricsList=LyricsList(structuredLyrics=structured)), f
    )


@router.get("/getLyrics")
@router.get("/getLyrics.view")
async def get_lyrics(
    request: Request,
    artist: str | None = Query(None),
    title: str | None = Query(None),
    f: str = Depends(get_format),
    client: str = Depends(_auth_get_current_client),
) -> Response:
    """Legacy stub: always HTTP 200 with an empty ``lyrics`` element."""
    return render_response(LyricsResponse(lyrics=Lyrics()), f)
