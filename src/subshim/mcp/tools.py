"""Service-layer-backed handlers for the Subshim MCP tools.

Handlers take a small ``SubshimServices`` protocol so unit tests can inject a
fake service layer without importing the MCP SDK or touching a database. They
return plain JSON-serializable dictionaries, which the MCPServer/FastMCP
adapter exposes as structured tool results.
"""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Any, Protocol

from subshim import __version__
from subshim.core.models import Track
from subshim.core.provider import SearchResult
from subshim.services.diagnose_service import DiagnoseResult, DiagnoseTrackResult
from subshim.services.library_index import IndexAddResult
from subshim.services.status_service import StatusPayload

MAX_SEARCH_LIMIT = 100
_TRACK_TYPES = frozenset({"tracks", "track", "songs", "song"})
_ALBUM_TYPES = frozenset({"albums", "album"})
_ARTIST_TYPES = frozenset({"artists", "artist"})
_ALL_TYPES = frozenset({"all"})
_SEARCH_TYPES = _TRACK_TYPES | _ALBUM_TYPES | _ARTIST_TYPES | _ALL_TYPES


class SubshimServices(Protocol):
    """The slice of the Service layer the MCP tools use."""

    async def library_status(self, *, db_path: Path | None = None) -> StatusPayload:
        """Return the read-only status payload."""

    def diagnose_self(self) -> DiagnoseResult:
        """Run the self-check diagnostics."""

    def diagnose_track(
        self,
        track_id: str,
        *,
        db_path: Path | None = None,
        local_path: Path | None = None,
    ) -> DiagnoseTrackResult:
        """Run the per-track diagnostics."""

    async def search(self, query: str, *, limit: int) -> list[Track]:
        """Search tracks via ``LibraryService.search``."""

    async def search_all(self, query: str, *, limit: int) -> SearchResult:
        """Search tracks, artists and albums via ``LibraryService.search_all``."""

    async def add_to_index(
        self,
        paths: list[str],
        *,
        db_path: Path | None = None,
        root: str | None = None,
        provider: str | None = None,
        external_id: str | None = None,
    ) -> IndexAddResult:
        """Add local files to the local library index."""


def _error(message: str, **extra: Any) -> dict[str, Any]:
    result: dict[str, Any] = {"ok": False, "error": message}
    result.update(extra)
    return result


async def library_status(
    services: SubshimServices, *, db_path: str | None = None
) -> dict[str, Any]:
    """Return library index, trash and provider status (mirrors ``subshim status``)."""
    try:
        payload = await services.library_status(
            db_path=Path(db_path) if db_path else None
        )
    except Exception as exc:  # noqa: BLE001 - MCP tools return structured errors
        return _error(str(exc))
    return {
        "ok": True,
        "version": __version__,
        "index": asdict(payload.index),
        "trash": asdict(payload.trash),
        "providers": [asdict(provider) for provider in payload.providers],
    }


async def diagnose(
    services: SubshimServices,
    *,
    track_id: str | None = None,
    db_path: str | None = None,
    local_path: str | None = None,
) -> dict[str, Any]:
    """Run self-check diagnostics or per-track checks (mirrors ``subshim diagnose``)."""
    if track_id is not None:
        try:
            track_result = services.diagnose_track(
                track_id,
                db_path=Path(db_path) if db_path else None,
                local_path=Path(local_path) if local_path else None,
            )
        except Exception as exc:  # noqa: BLE001 - MCP tools return structured errors
            return _error(str(exc), mode="track", track_id=track_id)
        return {
            "ok": True,
            "mode": "track",
            "track_id": track_result.track_id,
            "all_pass": track_result.all_pass,
            "checks": [asdict(check) for check in track_result.checks],
        }
    try:
        self_result = services.diagnose_self()
    except Exception as exc:  # noqa: BLE001 - MCP tools return structured errors
        return _error(str(exc), mode="self")
    return {
        "ok": True,
        "mode": "self",
        "all_pass": self_result.all_pass,
        "checks": [asdict(check) for check in self_result.checks],
    }


async def search(
    services: SubshimServices,
    *,
    query: str,
    limit: int = 20,
    type: str = "tracks",
) -> dict[str, Any]:
    """Search the library through the Service layer."""
    normalized_query = query.strip() if isinstance(query, str) else ""
    if not normalized_query:
        return _error("query must not be empty", query=query, type=type, limit=limit)
    if not 1 <= limit <= MAX_SEARCH_LIMIT:
        return _error(
            f"limit must be between 1 and {MAX_SEARCH_LIMIT}",
            query=normalized_query,
            type=type,
            limit=limit,
        )
    normalized_type = type.strip().lower() if isinstance(type, str) else ""
    if normalized_type not in _SEARCH_TYPES:
        allowed = ", ".join(sorted(_SEARCH_TYPES))
        return _error(
            f"type must be one of: {allowed}",
            query=normalized_query,
            type=type,
            limit=limit,
        )

    if normalized_type in _TRACK_TYPES:
        try:
            tracks = await services.search(normalized_query, limit=limit)
        except Exception as exc:  # noqa: BLE001 - MCP tools return structured errors
            return _error(str(exc), query=normalized_query, type="tracks", limit=limit)
        return {
            "ok": True,
            "query": normalized_query,
            "type": "tracks",
            "limit": limit,
            "count": len(tracks),
            "tracks": [track.model_dump(mode="json") for track in tracks],
        }

    if normalized_type in _ALBUM_TYPES:
        canonical_type = "albums"
    elif normalized_type in _ARTIST_TYPES:
        canonical_type = "artists"
    else:
        canonical_type = "all"
    try:
        result = await services.search_all(normalized_query, limit=limit)
    except Exception as exc:  # noqa: BLE001 - MCP tools return structured errors
        return _error(
            str(exc), query=normalized_query, type=canonical_type, limit=limit
        )
    tracks_json = [track.model_dump(mode="json") for track in result.tracks]
    artists_json = [artist.model_dump(mode="json") for artist in result.artists]
    albums_json = [album.model_dump(mode="json") for album in result.albums]
    if canonical_type == "all":
        return {
            "ok": True,
            "query": normalized_query,
            "type": "all",
            "limit": limit,
            "count": len(tracks_json) + len(artists_json) + len(albums_json),
            "tracks": tracks_json,
            "artists": artists_json,
            "albums": albums_json,
        }
    if canonical_type == "albums":
        return {
            "ok": True,
            "query": normalized_query,
            "type": "albums",
            "limit": limit,
            "count": len(albums_json),
            "albums": albums_json,
        }
    return {
        "ok": True,
        "query": normalized_query,
        "type": "artists",
        "limit": limit,
        "count": len(artists_json),
        "artists": artists_json,
    }


async def add_to_index(
    services: SubshimServices,
    *,
    paths: list[str] | str,
    root: str | None = None,
    provider: str | None = None,
    external_id: str | None = None,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Add one or more local files under the configured library roots to the index."""
    normalized_paths = [paths] if isinstance(paths, str) else list(paths)
    if not normalized_paths:
        return _error(
            "paths must not be empty", added=0, updated=0, failed=0, entries=[]
        )
    try:
        result = await services.add_to_index(
            normalized_paths,
            db_path=Path(db_path) if db_path else None,
            root=root,
            provider=provider,
            external_id=external_id,
        )
    except Exception as exc:  # noqa: BLE001 - MCP tools return structured errors
        return _error(str(exc), added=0, updated=0, failed=0, entries=[])
    return {
        "ok": result.failed == 0,
        "error": f"{result.failed} path(s) failed" if result.failed else None,
        "added": result.added,
        "updated": result.updated,
        "failed": result.failed,
        "entries": [asdict(entry) for entry in result.entries],
    }
