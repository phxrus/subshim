"""Playlist endpoints: getPlaylists, getPlaylist, create/update/deletePlaylist."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Annotated, Any

import structlog
from fastapi import APIRouter, Depends, Query, Request, Response

from subshim.api import routes
from subshim.api.auth import get_current_client
from subshim.api.errors import SubsonicError as APIError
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
from subshim.core.circuit_breaker import CircuitOpenError, call_provider
from subshim.core.dates import playlist_dates
from subshim.core.models import Playlist, canonical_entity_id
from subshim.core.provider import MusicProvider, ProviderFeature, ProviderRegistry
from subshim.core.singleflight import call_metadata
from subshim.providers.subsonic.api import SubsonicError as SubsonicAPIError

logger = structlog.get_logger(__name__)

_PLAYLIST_KIND_PREFIX = "playlist:"
_SONG_KIND_PREFIXES = ("song:", "track:")


def _normalize_song_id(raw_id: str) -> str:
    """Strip an optional song-kind segment from a provider-qualified id.

    Accepts legacy ``<provider>:<raw>`` ids and canonical
    ``<provider>:song:<raw>`` / ``<provider>:track:<raw>`` ids, returning the
    legacy form for all of them. Unqualified ids and other kind segments pass
    through unchanged.
    """
    provider_id, sep, remainder = raw_id.partition(":")
    if not sep:
        return raw_id
    for prefix in _SONG_KIND_PREFIXES:
        if remainder.startswith(prefix):
            return f"{provider_id}:{remainder[len(prefix) :]}"
    return raw_id


def _normalize_song_ids(song_ids: list[str] | None) -> list[str] | None:
    # Direct handler calls in tests bypass FastAPI's Query defaults.
    if not isinstance(song_ids, list):
        return song_ids
    return [_normalize_song_id(song_id) for song_id in song_ids]


def _parse_song_indexes(values: list[str] | None, param: str) -> list[int] | None:
    """Parse repeated Subsonic index parameters into 0-based integers."""
    if values is None:
        return None
    parsed: list[int] = []
    for raw in values:
        try:
            index = int(raw)
        except (TypeError, ValueError):
            raise APIError(
                10, f"Invalid parameter '{param}': expected a non-negative integer"
            ) from None
        if index < 0:
            raise APIError(
                10, f"Invalid parameter '{param}': expected a non-negative integer"
            )
        parsed.append(index)
    return parsed


router: APIRouter = APIRouter()


async def _playlist_detail(playlist: Playlist) -> PlaylistDetail:
    hires = await routes.get_hires_map(playlist.entries)
    created, changed = playlist_dates(
        playlist.created,
        playlist.changed,
        downloaded_at=playlist.downloaded_at,
        added_at=playlist.added_at,
    )
    return PlaylistDetail(
        id=canonical_entity_id(playlist.id, "playlist"),
        name=playlist.name,
        comment=playlist.comment,
        owner=playlist.owner,
        public=playlist.public,
        songCount=playlist.song_count,
        duration=playlist.duration_seconds,
        created=created,
        changed=changed,
        coverArt=playlist.cover_url,
        entry=[
            child_entry_from_track(t, hires=hires.get(t.id)) for t in playlist.entries
        ],
    )


def _playlist_entry(playlist: Playlist) -> PlaylistEntry:
    created, changed = playlist_dates(
        playlist.created,
        playlist.changed,
        downloaded_at=playlist.downloaded_at,
        added_at=playlist.added_at,
    )
    return PlaylistEntry(
        id=canonical_entity_id(playlist.id, "playlist"),
        name=playlist.name,
        comment=playlist.comment,
        owner=playlist.owner,
        public=playlist.public,
        songCount=playlist.song_count,
        duration=playlist.duration_seconds,
        created=created,
        changed=changed,
        coverArt=playlist.cover_url,
    )


def _declares(provider: MusicProvider, feature: ProviderFeature, method: str) -> bool:
    """Return whether *provider* declares *feature* and defines *method*.

    Mirrors ``LibraryService._declares`` so playlist routing uses the same
    capability check without importing the service into the router layer.
    """
    capabilities: object = getattr(provider, "capabilities", frozenset())
    if not isinstance(capabilities, Iterable) or feature not in capabilities:
        return False
    base_method = getattr(MusicProvider, method, None)
    provider_method = getattr(type(provider), method, None)
    if provider_method is not None and provider_method is not base_method:
        return True
    return method in getattr(provider, "__dict__", {})


def _get_playlist_provider(
    registry: ProviderRegistry, feature: ProviderFeature, method: str
) -> MusicProvider | None:
    """Pick a provider that declares *feature* and defines *method*.

    Prefers the default provider when it qualifies; otherwise falls back to any
    registered provider that qualifies. Skips unsupported/disabled providers.
    """
    default = registry.get_default()
    if default is not None and _declares(default, feature, method):
        return default
    default_id = default.id if default else None
    for provider in registry.all():
        if provider.id == default_id:
            continue
        if _declares(provider, feature, method):
            return provider
    return None


def _split_playlist_id(raw_id: str) -> tuple[str | None, str]:
    """Split a client playlist id into its provider prefix and external id.

    Accepts canonical ``<provider>:playlist:<external>`` ids, legacy
    ``<provider>:<external>`` ids and unqualified ``<external>`` ids.
    """
    provider_id, sep, remainder = raw_id.partition(":")
    if not sep:
        return None, raw_id
    if remainder.startswith(_PLAYLIST_KIND_PREFIX):
        remainder = remainder[len(_PLAYLIST_KIND_PREFIX) :]
    return provider_id, remainder


def _playlist_provider_for_id(
    registry: ProviderRegistry, raw_id: str, method: str
) -> tuple[MusicProvider | None, str]:
    """Resolve the provider named by a playlist id and its external id.

    A qualified id routes by its provider prefix without falling back to
    another provider; an unqualified id routes to the default provider.
    """
    provider_id, external_id = _split_playlist_id(raw_id)
    provider = (
        registry.get_default() if provider_id is None else registry.get(provider_id)
    )
    if provider is None or not _declares(provider, ProviderFeature.PLAYLISTS, method):
        return None, external_id
    return provider, external_id


def _unsupported_playlist_reason(provider: MusicProvider, method: str) -> str:
    capabilities: object = getattr(provider, "capabilities", frozenset())
    if (
        not isinstance(capabilities, Iterable)
        or ProviderFeature.PLAYLISTS not in capabilities
    ):
        return f"{provider.id}: playlists capability is not declared"
    return f"{provider.id}: {method}() is not supported"


def _render_write_error(message: str, f: str) -> Response:
    return routes.render_response(
        SubsonicErrorResponse(error=SubsonicError(code=0, message=message)), f
    )


def _render_playlists_error(message: str, f: str) -> Response:
    return routes.render_response(
        SubsonicErrorResponse(error=SubsonicError(code=70, message=message)), f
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
    registry = routes.get_provider_registry()
    providers = [
        candidate
        for candidate in registry.all()
        if _declares(candidate, ProviderFeature.PLAYLISTS, "get_playlists")
    ]
    if not providers:
        logger.warning(
            "playlists_provider_failed",
            provider="none",
            error="no provider declares playlists capability",
            error_type="NoProviderAvailable",
        )
        return routes.render_response(
            PlaylistsResponse(playlists=Playlists(playlist=[])), f
        )

    playlists: list[Playlist] = []
    circuit_error: CircuitOpenError | None = None
    for provider in providers:
        try:
            playlists.extend(await call_metadata(registry, provider, "get_playlists"))
        except CircuitOpenError as exc:
            circuit_error = exc
            logger.warning(
                "playlists_provider_failed",
                provider=provider.id,
                error=str(exc) or type(exc).__name__,
                error_type=type(exc).__name__,
            )
        except Exception as exc:  # noqa: BLE001 - one provider must not hide the rest
            logger.warning(
                "playlists_provider_failed",
                provider=provider.id,
                error=str(exc) or type(exc).__name__,
                error_type=type(exc).__name__,
            )
    if circuit_error is not None and not playlists:
        return routes.render_response(
            SubsonicErrorResponse(
                error=SubsonicError(code=0, message=circuit_error.message)
            ),
            f,
        )

    entries = [_playlist_entry(playlist) for playlist in playlists]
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
    registry = routes.get_provider_registry()
    provider, external_id = _playlist_provider_for_id(registry, id, "get_playlist")
    if provider is None:
        provider_id, _ = _split_playlist_id(id)
        logger.warning(
            "playlists_provider_failed",
            provider=provider_id or "none",
            error="no capable provider for playlist id",
            error_type="NoProviderAvailable",
        )
        return _render_playlists_error("Playlist not found", f)

    try:
        playlist = await call_metadata(registry, provider, "get_playlist", external_id)
    except CircuitOpenError as exc:
        return routes.render_response(
            SubsonicErrorResponse(error=SubsonicError(code=0, message=exc.message)),
            f,
        )
    except Exception as exc:  # noqa: BLE001 - playlist router keeps the endpoint alive
        logger.warning(
            "playlists_provider_failed",
            provider=provider.id,
            error=str(exc) or type(exc).__name__,
            error_type=type(exc).__name__,
        )
        return _render_playlists_error("Playlist not found", f)

    if playlist is None:
        return _render_playlists_error("Playlist not found", f)

    return routes.render_response(
        PlaylistResponse(playlist=await _playlist_detail(playlist)), f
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
    registry = routes.get_provider_registry()
    provider = _get_playlist_provider(
        registry, ProviderFeature.PLAYLISTS, "create_playlist"
    )
    if provider is None:
        return _render_write_error("No provider available", f)
    if not _declares(provider, ProviderFeature.PLAYLISTS, "create_playlist"):
        return _render_write_error(
            "Create playlist failed: "
            f"{_unsupported_playlist_reason(provider, 'create_playlist')}",
            f,
        )

    try:
        playlist = await call_provider(
            registry,
            provider,
            "create_playlist",
            name,
            song_ids=_normalize_song_ids(songId) or [],
        )
    except SubsonicAPIError as e:
        return routes.render_response(
            SubsonicErrorResponse(error=SubsonicError(code=e.code, message=e.message)),
            f,
        )
    except CircuitOpenError as e:
        return routes.render_response(
            SubsonicErrorResponse(error=SubsonicError(code=0, message=e.message)),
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
        PlaylistResponse(playlist=await _playlist_detail(playlist)), f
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
    songIdToAdd: Annotated[list[str] | None, Query()] = None,
    songIndexToAdd: Annotated[list[str] | None, Query()] = None,
    songIdToRemove: Annotated[list[str] | None, Query()] = None,
    songIndexToRemove: Annotated[list[str] | None, Query()] = None,
) -> Response:
    registry = routes.get_provider_registry()
    if registry.get_default() is None:
        return _render_write_error("No provider available", f)
    provider, external_id = _playlist_provider_for_id(
        registry, playlistId, "update_playlist"
    )
    if provider is None:
        provider_id, _ = _split_playlist_id(playlistId)
        if provider_id is not None and registry.get(provider_id) is None:
            return _render_playlists_error("Playlist not found", f)
        selected = (
            registry.get_default() if provider_id is None else registry.get(provider_id)
        )
        if selected is None:
            return _render_write_error("No provider available", f)
        return _render_write_error(
            "Update playlist failed: "
            f"{_unsupported_playlist_reason(selected, 'update_playlist')}",
            f,
        )

    add_song_ids = _normalize_song_ids(
        songIdToAdd if songIdToAdd is not None else songId
    )
    add_song_indexes = _parse_song_indexes(songIndexToAdd, "songIndexToAdd")
    remove_song_ids = _normalize_song_ids(songIdToRemove)
    remove_song_indexes = _parse_song_indexes(songIndexToRemove, "songIndexToRemove")
    update_kwargs: dict[str, Any] = {
        "name": name,
        "comment": comment,
        "song_ids": add_song_ids,
    }
    if add_song_indexes is not None:
        update_kwargs["song_indexes_to_add"] = add_song_indexes
    if remove_song_ids is not None:
        update_kwargs["remove_song_ids"] = remove_song_ids
    if remove_song_indexes is not None:
        update_kwargs["remove_song_indexes"] = remove_song_indexes

    try:
        await call_provider(
            registry,
            provider,
            "update_playlist",
            external_id,
            **update_kwargs,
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
    except CircuitOpenError as e:
        return routes.render_response(
            SubsonicErrorResponse(error=SubsonicError(code=0, message=e.message)),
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
    registry = routes.get_provider_registry()
    if registry.get_default() is None:
        return _render_write_error("No provider available", f)
    provider, external_id = _playlist_provider_for_id(registry, id, "delete_playlist")
    if provider is None:
        provider_id, _ = _split_playlist_id(id)
        if provider_id is not None and registry.get(provider_id) is None:
            return _render_playlists_error("Playlist not found", f)
        selected = (
            registry.get_default() if provider_id is None else registry.get(provider_id)
        )
        if selected is None:
            return _render_write_error("No provider available", f)
        return _render_write_error(
            "Delete playlist failed: "
            f"{_unsupported_playlist_reason(selected, 'delete_playlist')}",
            f,
        )

    try:
        await call_provider(registry, provider, "delete_playlist", external_id)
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
    except CircuitOpenError as e:
        return routes.render_response(
            SubsonicErrorResponse(error=SubsonicError(code=0, message=e.message)),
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
