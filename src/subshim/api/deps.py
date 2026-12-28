"""Shared dependencies and helpers for API routes."""

from __future__ import annotations

from typing import Any
from xml.etree import ElementTree as ET

import structlog
from fastapi import HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from subshim.api.auth import get_current_client
from subshim.api.models import SubsonicErrorResponse, SubsonicResponseBase
from subshim.core.provider import ProviderRegistry
from subshim.core.storage import TrackIndex
from subshim.services.library import LibraryService
from subshim.services.stream import StreamService

logger = structlog.get_logger()

__all__ = [
    "_resolve_track_id",
    "get_current_client",
    "get_format",
    "get_library",
    "get_provider_registry",
    "get_storage",
    "get_stream",
    "render_response",
]


# --- Format helper ---
def get_format(request: Request, f: str | None = Query(None, alias="f")) -> str:
    """Determine the response format: json (default) or xml."""
    return (f or request.query_params.get("format") or "json").lower()


def render_response(
    data: BaseModel, response_format: str, *, log_error: bool = True
) -> Response:
    """Render the response as JSON or XML.

    ``log_error=False`` is for callers that already logged the failure
    themselves (for example the relay logs one WARN per upstream state
    change), so one failure produces exactly one WARN line (R4).
    """
    if log_error and isinstance(data, SubsonicErrorResponse):
        log = logger.debug if data.error.code == 70 else logger.warning
        log(
            "client_error",
            code=data.error.code,
            message=data.error.message,
        )
    content = data.model_dump(mode="json", by_alias=True, exclude_none=True)
    if response_format == "xml":
        # Plain XML (could be improved with dicttoxml)
        root = ET.Element("subsonic-response")
        xml_content = (
            data.xml_content() if isinstance(data, SubsonicResponseBase) else content
        )
        _dict_to_xml(root, xml_content)
        xml_bytes = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        return Response(content=xml_bytes, media_type="application/xml")
    # JSON - wrap in subsonic-response, JSONResponse does the encoding
    wrapped = {"subsonic-response": content}
    return JSONResponse(content=wrapped)


def _xml_scalar(value: Any) -> str:
    """Render a scalar the way JSON does, never as a Python repr."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _dict_to_xml(parent: ET.Element, data: Any, key: str | None = None) -> None:
    """Recursively convert dicts, lists and scalars into XML.

    A key prefixed with ``@`` becomes an attribute of ``parent``, the
    xmltodict convention, so one dict can carry attributes and children.
    """

    if isinstance(data, dict):
        for k, v in data.items():
            if k == "#text":
                parent.text = _xml_scalar(v)
            elif k.startswith("@"):
                parent.set(k[1:], _xml_scalar(v))
            elif isinstance(v, list):
                _dict_to_xml(parent, v, k)
            else:
                child = ET.SubElement(parent, k)
                _dict_to_xml(child, v, k)
    elif isinstance(data, list):
        for item in data:
            child = ET.SubElement(parent, key or "item")
            _dict_to_xml(child, item, key)
    else:
        parent.text = _xml_scalar(data)


# --- Dependency for services ---
def get_library() -> LibraryService:
    from subshim.api.main import get_library_service

    return get_library_service()


def get_stream() -> StreamService:
    from subshim.api.main import get_stream_service

    return get_stream_service()


def get_storage() -> TrackIndex:
    from subshim.api.main import get_storage as _get_storage

    return _get_storage()


def get_provider_registry() -> ProviderRegistry:
    from subshim.api.main import get_provider_registry as _get_provider_registry

    return _get_provider_registry()


# The above imports are inside functions to avoid circular imports
# (api/main.py imports routes, routes imports api/main for DI functions)
# This is a known pattern for FastAPI dependency injection.


# --- Provider resolution helper ---
def _resolve_track_id(track_id: str, storage: TrackIndex) -> tuple[str, str]:
    """Resolve track_id to (provider, external_id).

    Uses the default provider when the track_id has no provider prefix.
    Canonical relayed ids (``<provider>:song:<raw>`` or
    ``<provider>:track:<raw>``) have the kind segment stripped so providers
    receive the raw external id.
    """
    if ":" in track_id:
        provider_id, external_id = track_id.split(":", 1)
        for prefix in ("song:", "track:"):
            if external_id.startswith(prefix):
                external_id = external_id[len(prefix) :]
                break
    else:
        # Get default provider from registry (via storage context or fallback)
        from subshim.api.main import get_provider_registry

        registry = get_provider_registry()
        default_provider = registry.get_default()
        if not default_provider:
            raise HTTPException(status_code=400, detail="No default provider available")
        provider_id = default_provider.id
        external_id = track_id
    return provider_id, external_id
