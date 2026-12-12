"""Main API router - includes all sub-routers."""

from __future__ import annotations

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel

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
from subshim.core.provider import ProviderRegistry
from subshim.core.storage import TrackIndex
from subshim.services.library import LibraryService
from subshim.services.stream import StreamService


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
