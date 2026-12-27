"""ID translation for relayed artist/album info endpoints (ADR-0027).

The relay forwards these endpoints to the configured Subsonic upstream. Native
endpoints hand out canonical subshim IDs (``subsonic_upstream:artist:<up>``,
``subsonic_upstream:album:<up>``), while the upstream only understands its raw
IDs. Request IDs are rewritten before the call and the canonical form is
restored on ``artistInfo2.similarArtist[]`` entries in the response. Legacy
``getArtistInfo`` / ``getAlbumInfo`` calls use the upstream Info2 endpoints and
synthesize legacy response keys/fields with raw upstream IDs.
"""

from __future__ import annotations

import json
from collections.abc import Callable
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
_INFO_ENDPOINTS = frozenset(
    {"getArtistInfo", "getArtistInfo2", "getAlbumInfo", "getAlbumInfo2"}
)
_LEGACY_INFO2_ENDPOINTS = {
    "getArtistInfo": "getArtistInfo2",
    "getAlbumInfo": "getAlbumInfo2",
}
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


def upstream_info_path(path: str) -> str:
    """Map a legacy info endpoint path to its upstream Info2 endpoint."""
    target = _LEGACY_INFO2_ENDPOINTS.get(endpoint_name(path))
    if target is None:
        return path
    if path.rstrip("/").endswith(".view"):
        return f"{target}.view"
    return target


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


def translate_info_response(path: str, kind: str, body: bytes) -> bytes | None:
    """Apply the response rewrite for a relayed info endpoint.

    ``getArtistInfo2`` canonicalizes ``similarArtist[]`` IDs; legacy
    ``getArtistInfo``/``getAlbumInfo`` synthesize the legacy wrapper key and
    field shape from the Info2 payload while keeping raw upstream IDs.
    """
    endpoint = endpoint_name(path)
    if endpoint == _ARTIST_INFO_ENDPOINT:
        return translate_artist_info_response(kind, body)
    if endpoint == "getArtistInfo":
        return translate_legacy_artist_info_response(kind, body)
    if endpoint == "getAlbumInfo":
        return translate_legacy_album_info_response(kind, body)
    return None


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


def _translate_similar_artist_json(
    entry: dict[str, Any],
    map_id: Callable[[str], str] = upstream_to_canonical_artist_id,
) -> bool:
    changed = False
    raw_id = entry.get("id")
    if isinstance(raw_id, str):
        translated = map_id(raw_id)
        if translated != raw_id:
            entry["id"] = translated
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


def _translate_similar_artist_element(
    entry: Element,
    map_id: Callable[[str], str] = upstream_to_canonical_artist_id,
) -> bool:
    changed = False
    if entry.hasAttribute("id"):
        raw_id = entry.getAttribute("id")
        translated = map_id(raw_id)
        if translated != raw_id:
            entry.setAttribute("id", translated)
            changed = True
    else:
        id_element = _first_child(entry, "id")
        if id_element is not None:
            raw_id = _element_text(id_element)
            translated = map_id(raw_id)
            if translated != raw_id:
                _set_element_text(id_element, translated)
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


def _parse_json_envelope(body: bytes) -> dict[str, Any] | None:
    try:
        payload = json.loads(body)
    except ValueError as exc:
        logger.warning("relay_info_parse_failed", format="json", error=str(exc))
        return None
    if not isinstance(payload, dict):
        return None
    if not isinstance(payload.get("subsonic-response"), dict):
        return None
    return payload


def _parse_xml_document(body: bytes) -> minidom.Document | None:
    try:
        # Subsonic XML metadata, parsed without entity expansion.
        document = minidom.parseString(body)  # noqa: S318
    except (ExpatError, ValueError, LookupError) as exc:
        logger.warning("relay_info_parse_failed", format="xml", error=str(exc))
        return None
    root = document.documentElement
    if root is None or _local_name(root) != "subsonic-response":
        return None
    return document


def _serialize_xml(document: minidom.Document) -> bytes:
    serialized = document.toxml(encoding="utf-8")
    if isinstance(serialized, bytes):
        return serialized
    return serialized.encode("utf-8")


def _rename_element(element: Element, local_name: str) -> None:
    tag = element.tagName
    if ":" in tag:
        prefix = tag.rsplit(":", 1)[0]
        element.tagName = f"{prefix}:{local_name}"
    else:
        element.tagName = local_name


def _legacy_similar_artist_entries(
    artist_info: dict[str, Any],
) -> list[Any] | None:
    similar = artist_info.get("similarArtist")
    if similar is None:
        return []
    if isinstance(similar, dict):
        return [similar]
    if isinstance(similar, list):
        return similar
    return None


def translate_legacy_artist_info_response(kind: str, body: bytes) -> bytes | None:
    """Synthesize a legacy ``artistInfo`` response from an Info2 payload."""
    if kind == "json":
        payload = _parse_json_envelope(body)
        if payload is None:
            return None
        envelope = payload["subsonic-response"]
        artist_info = envelope.get("artistInfo2")
        if isinstance(artist_info, dict):
            envelope.pop("artistInfo2")
            envelope["artistInfo"] = artist_info
            changed = True
        else:
            artist_info = envelope.get("artistInfo")
            if not isinstance(artist_info, dict):
                return None
            changed = False
        entries = _legacy_similar_artist_entries(artist_info)
        if entries is None:
            return None
        for entry in entries:
            if isinstance(entry, dict) and _translate_similar_artist_json(
                entry, canonical_to_upstream_id
            ):
                changed = True
        if not changed:
            return None
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8"
        )
    if kind == "xml":
        document = _parse_xml_document(body)
        if document is None:
            return None
        root = document.documentElement
        if root is None:
            return None
        artist_info = _first_child(root, "artistInfo2")
        changed = False
        if artist_info is not None:
            existing = _first_child(root, "artistInfo")
            if existing is not None:
                root.removeChild(existing)
            _rename_element(artist_info, "artistInfo")
            changed = True
        else:
            artist_info = _first_child(root, "artistInfo")
            if artist_info is None:
                return None
        for entry in _child_elements(artist_info, "similarArtist"):
            if _translate_similar_artist_element(entry, canonical_to_upstream_id):
                changed = True
        if not changed:
            return None
        return _serialize_xml(document)
    return None


def translate_legacy_album_info_response(kind: str, body: bytes) -> bytes | None:
    """Ensure a legacy ``getAlbumInfo`` response uses the ``albumInfo`` key."""
    if kind == "json":
        payload = _parse_json_envelope(body)
        if payload is None:
            return None
        envelope = payload["subsonic-response"]
        if isinstance(envelope.get("albumInfo"), dict):
            return None
        album_info = envelope.get("albumInfo2")
        if not isinstance(album_info, dict):
            return None
        renamed: dict[str, Any] = {}
        for key, value in envelope.items():
            renamed["albumInfo" if key == "albumInfo2" else key] = value
        payload["subsonic-response"] = renamed
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8"
        )
    if kind == "xml":
        document = _parse_xml_document(body)
        if document is None:
            return None
        root = document.documentElement
        if root is None:
            return None
        if _first_child(root, "albumInfo") is not None:
            return None
        album_info = _first_child(root, "albumInfo2")
        if album_info is None:
            return None
        _rename_element(album_info, "albumInfo")
        return _serialize_xml(document)
    return None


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
