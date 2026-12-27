"""Main API router - includes all sub-routers."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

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
from subshim.core.models import HiresInfo, Track
from subshim.core.provider import ProviderRegistry
from subshim.core.storage import TrackIndex
from subshim.services.library import LibraryService
from subshim.services.lyrics import (
    LyricsResult,
    LyricsService,
    lyrics_from_text,
    lyrics_plain_text,
)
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
    artist: str = ""
    title: str = ""
    value: str = ""


class LyricsResponse(SubsonicResponseBase):
    lyrics: Lyrics

    def xml_content(self) -> dict[str, Any]:
        content = super().xml_content()
        content["lyrics"] = {
            "@artist": self.lyrics.artist,
            "@title": self.lyrics.title,
            "#text": self.lyrics.value,
        }
        return content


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
        nc = get_settings().negative_cache
        _lyrics_miss_cache = NegativeTTLCache(
            ttl_seconds=nc.ttl_seconds,
            max_entries=nc.max_entries,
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


async def get_hires_map(tracks: Iterable[Track]) -> dict[str, HiresInfo]:
    """Return optional hi-res fields for local/cached tracks."""
    library = get_library()
    if not isinstance(library, LibraryService):
        return {}
    return await library.get_hires_info(tracks)


def get_current_client(request: Request) -> str:
    return _deps_get_current_client(request)


def _resolve_track_id(track_id: str, storage: TrackIndex) -> tuple[str, str]:
    return _deps_resolve_track_id(track_id, storage)


# Re-export for backward compatibility with tests
__all__ = [
    "_resolve_track_id",
    "get_current_client",
    "get_format",
    "get_hires_map",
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


# --- Sidecar lyrics helper ---
def _lyrics_from_sidecar(track: Track) -> LyricsResult | None:
    """Read a ``.lrc`` sidecar next to the track's local file.

    Checks ``persisted_dir`` first (promoted tracks), then ``downloads_dir``
    (tmp tracks). Parses synced stamped lines via ``parse_lrc``; falls back to
    plain per-line text when parsing yields nothing. Returns ``None`` when no
    sidecar exists or it has no usable lines.
    """
    local_path = getattr(track, "local_path", None)
    if not local_path:
        return None
    settings = get_settings()
    for base in (settings.download.persisted_dir, settings.download.downloads_dir):
        sidecar = Path(base) / Path(local_path).with_suffix(".lrc")
        if not sidecar.is_file():
            continue
        try:
            text = sidecar.read_text(encoding="utf-8")
        except OSError:
            return None
        return lyrics_from_text(text)
    return None


def _structured_from_result(
    result: LyricsResult | None, track: Track
) -> list[StructuredLyrics] | None:
    """Build ``structuredLyrics`` from a lyrics result (sidecar or service)."""
    if result is None:
        return None
    return [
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
                LyricLine(value=line.value, start=line.start) for line in result.lines
            ],
        )
    ]


def _legacy_lyrics(
    result: LyricsResult | None,
    *,
    artist: str,
    title: str,
) -> Lyrics:
    """Build legacy ``lyrics`` from a result and track metadata.

    A hit carries plain lyrics text (line values joined with newlines) and the
    supplied artist/title metadata. A miss returns an empty-value lyrics object.
    """
    if result is not None:
        value = lyrics_plain_text(result)
        if value is not None:
            return Lyrics(artist=artist, title=title, value=value)
    return Lyrics()


async def _track_in_library(
    library: LibraryService, artist: str, title: str
) -> Track | None:
    """Look up a library track by artist/title that has a ``.lrc`` sidecar.

    Storage-only lookup (never calls a provider, never ``/api/search``).
    Returns the first matching track whose sidecar file exists on disk.
    """
    track = await library.find_track_by_artist_title(artist, title)
    if track is None:
        return None
    local_path = getattr(track, "local_path", None)
    if not local_path:
        return None
    settings = get_settings()
    for base in (settings.download.persisted_dir, settings.download.downloads_dir):
        sidecar = Path(base) / Path(local_path).with_suffix(".lrc")
        if sidecar.is_file():
            return track
    return None


# --- Lyrics (LRCLIB) ---
@router.get("/getLyricsBySongId")
@router.get("/getLyricsBySongId.view")
async def get_lyrics_by_song_id(
    request: Request,
    id: str = Query(...),
    f: str = Depends(get_format),
    client: str = Depends(_auth_get_current_client),
) -> Response:
    """Return OpenSubsonic ``lyricsList.structuredLyrics``.

    When the track has a local file path, serve the ``.lrc`` sidecar next to
    it (parsed synced lines; plain per-line fallback) with no network call.
    Otherwise fall back to the LRCLIB lyrics service fetch.
    """
    track = await get_library().get_track(id)
    if track is None:
        return render_response(
            SubsonicErrorResponse(
                error=SubsonicError(code=70, message="Song not found")
            ),
            f,
        )

    result = _lyrics_from_sidecar(track)
    if result is None:
        service = get_lyrics_service()
        try:
            result = await service.fetch(track)
        finally:
            await service.aclose()

    return render_response(
        LyricsBySongIdResponse(
            lyricsList=LyricsList(
                structuredLyrics=_structured_from_result(result, track)
            )
        ),
        f,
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
    """Legacy ``getLyrics`` by artist/title.

    First look up a matching library track (by artist/title) that has a
    ``.lrc`` sidecar and return its plain lyrics text in ``value`` with the
    track metadata ``artist``/``title``. Otherwise query LRCLIB ``/get`` via
    the existing lyrics service with the same rules, using the request's
    artist/title metadata. Never calls ``/api/search``. Returns HTTP 200 with
    an empty-value ``lyrics`` object when no match is found.
    """
    sidecar_track = await _track_in_library(get_library(), artist or "", title or "")
    if sidecar_track is not None:
        result = _lyrics_from_sidecar(sidecar_track)
        if result is not None:
            return render_response(
                LyricsResponse(
                    lyrics=_legacy_lyrics(
                        result,
                        artist=sidecar_track.artist,
                        title=sidecar_track.title,
                    )
                ),
                f,
            )

    service = get_lyrics_service()
    try:
        result = await service.fetch(
            Track(
                id=f"{artist or ''}:{title or ''}",
                provider="legacy",
                artist=artist or "",
                title=title or "",
            )
        )
    finally:
        await service.aclose()

    metadata_artist = artist or (result.artist if result is not None else None) or ""
    return render_response(
        LyricsResponse(
            lyrics=_legacy_lyrics(
                result,
                artist=metadata_artist,
                title=title or "",
            )
        ),
        f,
    )
