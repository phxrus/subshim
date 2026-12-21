"""ID translation for relayed ``getArtistInfo2`` / ``getAlbumInfo2`` (ADR-0027).

The relay forwards these endpoints to the configured Subsonic upstream. Native
endpoints hand out canonical subshim IDs (``subsonic_upstream:artist:<up>``,
``subsonic_upstream:album:<up>``), while the upstream only understands its raw
IDs. Request IDs are rewritten before the call and the canonical form is
restored on ``artistInfo2.similarArtist[]`` entries in the response.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote_plus, unquote_plus
from xml.dom import Node, minidom
from xml.dom.minidom import Element
from xml.parsers.expat import ExpatError

import structlog

from subshim import __version__

logger = structlog.get_logger()

RELAYED_PROVIDER_ID = "subsonic_upstream"
_SUBSHIM_TYPE = "subshim"
_SERVER_VERSION = __version__
_INFO_ENDPOINTS = frozenset({"getArtistInfo2", "getAlbumInfo2"})
_ARTIST_INFO_ENDPOINT = "getArtistInfo2"
_CANONICAL_ID_KINDS = ("artist", "album", "song", "track")


def endpoint_name(path: str) -> str:
    """Return the endpoint name for a relay path, without slashes or ``.view``."""
    name = path.strip("/")
    if name.endswith(".view"):
        name = name[: -len(".view")]
    return name


def canonical_to_upstream_id(value: str) -> str:
    """Map a canonical ``subsonic_upstream`` ID to the raw upstream ID.

    Raw IDs, IDs from another provider prefix, the ``-1`` sentinel and empty
    IDs are returned unchanged.
    """
    prefix = f"{RELAYED_PROVIDER_ID}:"
    if not value.startswith(prefix):
        return value
    rest = value[len(prefix) :]
    for kind in _CANONICAL_ID_KINDS:
        kind_prefix = f"{kind}:"
        if rest.startswith(kind_prefix):
            external = rest[len(kind_prefix) :]
            return external or value
    return rest or value


def upstream_to_canonical_artist_id(value: str) -> str:
    """Map a raw upstream artist ID to its canonical subshim artist ID.

    The empty ID, the ``-1`` sentinel and IDs that already carry the
    ``subsonic_upstream`` provider prefix are returned unchanged.
    """
    if not value or value == "-1":
        return value
    if value.startswith(f"{RELAYED_PROVIDER_ID}:"):
        return value
    return f"{RELAYED_PROVIDER_ID}:artist:{value}"


def translate_info_query(path: str, query: str) -> str:
    """Rewrite the ``id`` query parameter for the relayed info endpoints.

    Only the ``id`` pair is re-encoded; every other pair keeps its original
    encoding and order. The query is returned byte-for-byte when no rewrite is
    needed.
    """
    if endpoint_name(path) not in _INFO_ENDPOINTS or not query:
        return query
    parts = query.split("&")
    changed = False
    for index, part in enumerate(parts):
        if not part:
            continue
        raw_key, sep, raw_value = part.partition("=")
        if not sep or unquote_plus(raw_key) != "id":
            continue
        value = unquote_plus(raw_value)
        translated = canonical_to_upstream_id(value)
        if translated != value:
            parts[index] = f"{raw_key}={quote_plus(translated, safe='')}"
            changed = True
    return "&".join(parts) if changed else query


def response_kind(content_type: str | None) -> str | None:
    """Classify a Subsonic response content type as ``json`` or ``xml``."""
    if not content_type:
        return None
    media_type = content_type.split(";", 1)[0].strip().lower()
    if media_type == "application/json" or media_type.endswith("+json"):
        return "json"
    if media_type in {"application/xml", "text/xml"} or media_type.endswith("+xml"):
        return "xml"
    return None


def is_artist_info_endpoint(path: str) -> bool:
    """Return whether ``path`` is the relayed ``getArtistInfo2`` endpoint."""
    return endpoint_name(path) == _ARTIST_INFO_ENDPOINT


def translate_artist_info_response(kind: str, body: bytes) -> bytes | None:
    """Rewrite ``similarArtist[]`` in a successful ``getArtistInfo2`` envelope.

    Returns the re-serialized body when at least one entry changed, or
    ``None`` when the body is unchanged or cannot be parsed as an envelope.
    The envelope identity and every other field are preserved verbatim.
    """
    if kind == "json":
        return _translate_artist_info_json(body)
    if kind == "xml":
        return _translate_artist_info_xml(body)
    return None


def _translate_similar_artist_json(entry: dict[str, Any]) -> bool:
    changed = False
    raw_id = entry.get("id")
    if isinstance(raw_id, str):
        canonical = upstream_to_canonical_artist_id(raw_id)
        if canonical != raw_id:
            entry["id"] = canonical
            changed = True
    if "coverArt" in entry and entry["coverArt"] in ("", None):
        del entry["coverArt"]
        changed = True
    return changed


def _translate_artist_info_json(body: bytes) -> bytes | None:
    try:
        payload = json.loads(body)
    except ValueError as exc:
        logger.warning("relay_info_parse_failed", format="json", error=str(exc))
        return None
    if not isinstance(payload, dict):
        return None
    envelope = payload.get("subsonic-response")
    if not isinstance(envelope, dict):
        return None
    artist_info = envelope.get("artistInfo2")
    if not isinstance(artist_info, dict):
        return None
    similar = artist_info.get("similarArtist")
    if isinstance(similar, dict):
        entries: list[Any] = [similar]
    elif isinstance(similar, list):
        entries = similar
    else:
        return None
    changed = False
    for entry in entries:
        if isinstance(entry, dict) and _translate_similar_artist_json(entry):
            changed = True
    if not changed:
        return None
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )


def _local_name(element: Element) -> str:
    return element.tagName.rsplit(":", 1)[-1]


def _child_elements(parent: Element, local_name: str | None = None) -> list[Element]:
    children: list[Element] = []
    for child in parent.childNodes:
        if (
            child.nodeType == Node.ELEMENT_NODE
            and isinstance(child, Element)
            and (local_name is None or _local_name(child) == local_name)
        ):
            children.append(child)
    return children


def _first_child(parent: Element, local_name: str) -> Element | None:
    matches = _child_elements(parent, local_name)
    return matches[0] if matches else None


def _element_text(element: Element) -> str:
    parts: list[str] = []
    for child in element.childNodes:
        if child.nodeType in (Node.TEXT_NODE, Node.CDATA_SECTION_NODE):
            data: object = getattr(child, "data", "")
            if isinstance(data, str):
                parts.append(data)
    return "".join(parts)


def _set_element_text(element: Element, value: str) -> None:
    for child in list(element.childNodes):
        element.removeChild(child)
    owner = element.ownerDocument
    if owner is not None:
        element.appendChild(owner.createTextNode(value))


def _translate_similar_artist_element(entry: Element) -> bool:
    changed = False
    if entry.hasAttribute("id"):
        raw_id = entry.getAttribute("id")
        canonical = upstream_to_canonical_artist_id(raw_id)
        if canonical != raw_id:
            entry.setAttribute("id", canonical)
            changed = True
    else:
        id_element = _first_child(entry, "id")
        if id_element is not None:
            raw_id = _element_text(id_element)
            canonical = upstream_to_canonical_artist_id(raw_id)
            if canonical != raw_id:
                _set_element_text(id_element, canonical)
                changed = True

    if entry.hasAttribute("coverArt"):
        if entry.getAttribute("coverArt") == "":
            entry.removeAttribute("coverArt")
            changed = True
    else:
        cover_element = _first_child(entry, "coverArt")
        if cover_element is not None and _element_text(cover_element) == "":
            entry.removeChild(cover_element)
            changed = True
    return changed


def _translate_artist_info_xml(body: bytes) -> bytes | None:
    try:
        # Subsonic XML metadata, parsed without entity expansion.
        document = minidom.parseString(body)  # noqa: S318
    except (ExpatError, ValueError, LookupError) as exc:
        logger.warning("relay_info_parse_failed", format="xml", error=str(exc))
        return None
    root = document.documentElement
    if root is None or _local_name(root) != "subsonic-response":
        return None
    artist_info = _first_child(root, "artistInfo2")
    if artist_info is None:
        return None
    changed = False
    for entry in _child_elements(artist_info, "similarArtist"):
        if _translate_similar_artist_element(entry):
            changed = True
    if not changed:
        return None
    serialized = document.toxml(encoding="utf-8")
    if isinstance(serialized, bytes):
        return serialized
    return serialized.encode("utf-8")


def normalize_envelope(kind: str, body: bytes) -> bytes | None:
    """Normalize a relayed Subsonic envelope's identity fields.

    For a JSON or XML Subsonic envelope, set ``type`` to ``subshim`` and
    ``serverVersion`` to the installed subshim package version. Preserve
    ``status``, ``version``, ``openSubsonic`` if present, ``error`` if present,
    and every other payload field and type untouched.

    Returns the re-serialized body when at least one field changed, or ``None``
    when the body is unchanged or cannot be parsed as a Subsonic envelope.
    """
    if kind == "json":
        return _normalize_envelope_json(body)
    if kind == "xml":
        return _normalize_envelope_xml(body)
    return None


def _normalize_envelope_json(body: bytes) -> bytes | None:
    try:
        payload = json.loads(body)
    except ValueError as exc:
        logger.warning("relay_envelope_parse_failed", format="json", error=str(exc))
        return None
    if not isinstance(payload, dict):
        return None
    envelope = payload.get("subsonic-response")
    if not isinstance(envelope, dict):
        return None
    changed = False
    if envelope.get("type") != _SUBSHIM_TYPE:
        envelope["type"] = _SUBSHIM_TYPE
        changed = True
    if envelope.get("serverVersion") != _SERVER_VERSION:
        envelope["serverVersion"] = _SERVER_VERSION
        changed = True
    if not changed:
        return None
    serialized_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return serialized_json.encode("utf-8")


def _normalize_envelope_xml(body: bytes) -> bytes | None:
    try:
        document = minidom.parseString(body)  # noqa: S318
    except (ExpatError, ValueError, LookupError) as exc:
        logger.warning("relay_envelope_parse_failed", format="xml", error=str(exc))
        return None
    root = document.documentElement
    if root is None or _local_name(root) != "subsonic-response":
        return None
    changed = False
    if root.hasAttribute("type"):
        if root.getAttribute("type") != _SUBSHIM_TYPE:
            root.setAttribute("type", _SUBSHIM_TYPE)
            changed = True
    else:
        type_element = _first_child(root, "type")
        if type_element is not None:
            if _element_text(type_element) != _SUBSHIM_TYPE:
                _set_element_text(type_element, _SUBSHIM_TYPE)
                changed = True
        else:
            type_element = document.createElement("type")
            type_element.appendChild(document.createTextNode(_SUBSHIM_TYPE))
            root.insertBefore(type_element, root.firstChild)
            changed = True
    if root.hasAttribute("serverVersion"):
        if root.getAttribute("serverVersion") != _SERVER_VERSION:
            root.setAttribute("serverVersion", _SERVER_VERSION)
            changed = True
    else:
        sv_element = _first_child(root, "serverVersion")
        if sv_element is not None:
            if _element_text(sv_element) != _SERVER_VERSION:
                _set_element_text(sv_element, _SERVER_VERSION)
                changed = True
        else:
            sv_element = document.createElement("serverVersion")
            sv_element.appendChild(document.createTextNode(_SERVER_VERSION))
            root.insertBefore(sv_element, root.firstChild)
            changed = True
    if not changed:
        return None
    serialized = document.toxml(encoding="utf-8")
    if isinstance(serialized, bytes):
        return serialized
    return serialized.encode("utf-8")
