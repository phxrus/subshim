"""ID translation for relayed Subsonic endpoints (ADR-0027, ADR-0033).

The relay forwards these endpoints to the configured Subsonic upstream. Native
endpoints hand out canonical subshim IDs (``subsonic_upstream:artist:<up>``,
``subsonic_upstream:album:<up>``), while the upstream only understands its raw
IDs. Request IDs are rewritten before the call and the canonical form is
restored on ``artistInfo2.similarArtist[]`` entries in the response. Legacy
``getArtistInfo`` / ``getAlbumInfo`` calls use the upstream Info2 endpoints and
synthesize legacy response keys/fields with raw upstream IDs. The
``getSimilarSongs`` / ``getSimilarSongs2`` relay fallback and ``getTopSongs``
strip canonical request IDs and rewrite relayed ``song`` entries to canonical
client IDs (ADR-0033).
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
from subshim.api.models import normalize_song_cover_art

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
_SONG_LIST_ENDPOINTS = {
    "getSimilarSongs": "similarSongs",
    "getSimilarSongs2": "similarSongs2",
    "getTopSongs": "topSongs",
}
_SONG_ENTITY_FIELDS = (
    ("id", "song"),
    ("artistId", "artist"),
    ("albumId", "album"),
    ("parent", "album"),
)
_SONG_ARTIST_COLLECTIONS = ("artists", "albumArtists")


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


def relay_fallback_request_id(value: str) -> str:
    """Map a ``getSimilarSongs`` request ID to the upstream relay ID.

    ``subsonic_upstream`` canonical IDs lose both the provider prefix and the
    kind segment. Other provider prefixes keep the existing fallback behavior:
    the provider prefix is stripped and the remainder is sent unchanged.
    """
    if value.startswith(f"{RELAYED_PROVIDER_ID}:"):
        return canonical_to_upstream_id(value)
    _, sep, rest = value.partition(":")
    if not sep:
        return value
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


def upstream_to_canonical_entity_id(value: str, kind: str) -> str:
    """Map a raw upstream entity ID to its canonical client ID.

    Empty IDs, the ``-1`` sentinel and IDs that already carry the
    ``subsonic_upstream`` provider prefix are returned unchanged.
    """
    if not value or value == "-1":
        return value
    if value.startswith(f"{RELAYED_PROVIDER_ID}:"):
        return value
    return f"{RELAYED_PROVIDER_ID}:{kind}:{value}"


def upstream_to_canonical_cover_art(value: str) -> str:
    """Map a raw upstream artwork ID to its canonical client artwork ID.

    The upstream artwork ID is normalized to the ADR-0027 item 9 hashless
    ``mf-<id>`` form before the relaying provider prefix is added. Empty IDs,
    the ``-1`` sentinel and IDs that already carry the ``subsonic_upstream``
    provider prefix are returned unchanged.
    """
    if not value or value == "-1":
        return value
    normalized = normalize_song_cover_art(value) or value
    if normalized.startswith(f"{RELAYED_PROVIDER_ID}:"):
        return normalized
    return f"{RELAYED_PROVIDER_ID}:{normalized}"


def _translate_query_param(
    query: str,
    name: str,
    translate: Callable[[str], str],
) -> str:
    """Rewrite one query parameter, preserving the other pairs byte-for-byte."""
    if not query:
        return query
    parts = query.split("&")
    changed = False
    for index, part in enumerate(parts):
        if not part:
            continue
        raw_key, sep, raw_value = part.partition("=")
        if not sep or unquote_plus(raw_key) != name:
            continue
        value = unquote_plus(raw_value)
        translated = translate(value)
        if translated != value:
            parts[index] = f"{raw_key}={quote_plus(translated, safe='')}"
            changed = True
    return "&".join(parts) if changed else query


def translate_info_query(path: str, query: str) -> str:
    """Rewrite the ``id`` query parameter for the relayed info endpoints.

    Only the ``id`` pair is re-encoded; every other pair keeps its original
    encoding and order. The query is returned byte-for-byte when no rewrite is
    needed.
    """
    if endpoint_name(path) not in _INFO_ENDPOINTS or not query:
        return query
    return _translate_query_param(query, "id", canonical_to_upstream_id)


def translate_relay_query(path: str, query: str) -> str:
    """Rewrite canonical IDs in the query before relaying to the upstream.

    Info endpoints translate ``id``; ``getSimilarSongs`` and
    ``getSimilarSongs2`` translate ``id``; ``getTopSongs`` translates
    ``artist`` and ``id``. Other endpoints and other provider prefixes pass
    through unchanged.
    """
    endpoint = endpoint_name(path)
    if endpoint in _INFO_ENDPOINTS or endpoint in {
        "getSimilarSongs",
        "getSimilarSongs2",
    }:
        return _translate_query_param(query, "id", canonical_to_upstream_id)
    if endpoint == "getTopSongs":
        query = _translate_query_param(query, "artist", canonical_to_upstream_id)
        return _translate_query_param(query, "id", canonical_to_upstream_id)
    return query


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
    """Apply the response rewrite for a relayed endpoint.

    ``getArtistInfo2`` canonicalizes ``similarArtist[]`` IDs; legacy
    ``getArtistInfo``/``getAlbumInfo`` synthesize the legacy wrapper key and
    field shape from the Info2 payload while keeping raw upstream IDs;
    ``getSimilarSongs``/``getSimilarSongs2``/``getTopSongs`` rewrite song
    entity and artwork IDs to canonical client IDs (ADR-0033).
    """
    endpoint = endpoint_name(path)
    if endpoint == _ARTIST_INFO_ENDPOINT:
        return translate_artist_info_response(kind, body)
    if endpoint == "getArtistInfo":
        return translate_legacy_artist_info_response(kind, body)
    if endpoint == "getAlbumInfo":
        return translate_legacy_album_info_response(kind, body)
    container = _SONG_LIST_ENDPOINTS.get(endpoint)
    if container is not None:
        return translate_song_list_response(container, kind, body)
    return None


def _translate_json_field(
    entry: dict[str, Any],
    field: str,
    translate: Callable[[str], str],
) -> bool:
    if field not in entry:
        return False
    raw_value = entry[field]
    if raw_value in ("", None):
        del entry[field]
        return True
    if not isinstance(raw_value, str):
        return False
    translated = translate(raw_value)
    if translated == raw_value:
        return False
    entry[field] = translated
    return True


def _dict_items(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    return []


def _translate_artist_json(artist: dict[str, Any]) -> bool:
    changed = False
    changed = (
        _translate_json_field(artist, "id", _entity_id_translator("artist")) or changed
    )
    changed = (
        _translate_json_field(artist, "coverArt", upstream_to_canonical_cover_art)
        or changed
    )
    return changed


def _translate_nested_json(entry: dict[str, Any]) -> bool:
    changed = False
    for field in _SONG_ARTIST_COLLECTIONS:
        for artist in _dict_items(entry.get(field)):
            changed = _translate_artist_json(artist) or changed
    for contributor in _dict_items(entry.get("contributors")):
        for artist in _dict_items(contributor.get("artist")):
            changed = _translate_artist_json(artist) or changed
    return changed


def _translate_song_entry_json(entry: dict[str, Any]) -> bool:
    changed = False
    for field, entity_kind in _SONG_ENTITY_FIELDS:
        changed = (
            _translate_json_field(entry, field, _entity_id_translator(entity_kind))
            or changed
        )
    changed = (
        _translate_json_field(entry, "coverArt", upstream_to_canonical_cover_art)
        or changed
    )
    return _translate_nested_json(entry) or changed


def _translate_artist_element(artist: Element) -> bool:
    changed = False
    changed = (
        _translate_element_field(artist, "id", _entity_id_translator("artist"))
        or changed
    )
    changed = (
        _translate_element_field(artist, "coverArt", upstream_to_canonical_cover_art)
        or changed
    )
    return changed


def _translate_nested_xml(entry: Element) -> bool:
    changed = False
    for field in _SONG_ARTIST_COLLECTIONS:
        for wrapper in _child_elements(entry, field):
            changed = _translate_artist_element(wrapper) or changed
            for child in _child_elements(wrapper):
                changed = _translate_artist_element(child) or changed
    for wrapper in _child_elements(entry, "contributors"):
        for node in _child_elements(wrapper):
            if _local_name(node) == "artist":
                changed = _translate_artist_element(node) or changed
            for artist in _child_elements(node, "artist"):
                changed = _translate_artist_element(artist) or changed
    for artist in _child_elements(entry, "artist"):
        changed = _translate_artist_element(artist) or changed
    return changed


def _translate_song_entry_element(entry: Element) -> bool:
    changed = False
    for field, entity_kind in _SONG_ENTITY_FIELDS:
        changed = (
            _translate_element_field(
                entry,
                field,
                _entity_id_translator(entity_kind),
            )
            or changed
        )
    changed = (
        _translate_element_field(entry, "coverArt", upstream_to_canonical_cover_art)
        or changed
    )
    return _translate_nested_xml(entry) or changed


def _entity_id_translator(kind: str) -> Callable[[str], str]:
    def translate(value: str) -> str:
        return upstream_to_canonical_entity_id(value, kind)

    return translate


def _translate_element_field(
    entry: Element,
    field: str,
    translate: Callable[[str], str],
) -> bool:
    if entry.hasAttribute(field):
        raw_value = entry.getAttribute(field)
        if raw_value == "":
            entry.removeAttribute(field)
            return True
        translated = translate(raw_value)
        if translated != raw_value:
            entry.setAttribute(field, translated)
            return True
        return False
    child = _first_child(entry, field)
    if child is None:
        return False
    raw_value = _element_text(child)
    if raw_value == "":
        entry.removeChild(child)
        return True
    translated = translate(raw_value)
    if translated != raw_value:
        _set_element_text(child, translated)
        return True
    return False


def translate_song_list_response(
    container_key: str, kind: str, body: bytes
) -> bytes | None:
    """Rewrite ``song`` entries of a relayed song-list endpoint response."""
    if kind == "json":
        return _translate_song_list_json(container_key, body)
    if kind == "xml":
        return _translate_song_list_xml(container_key, body)
    return None


def _translate_song_list_json(container_key: str, body: bytes) -> bytes | None:
    payload = _parse_json_envelope(body)
    if payload is None:
        return None
    envelope = payload["subsonic-response"]
    container = envelope.get(container_key)
    if not isinstance(container, dict):
        return None
    raw_songs = container.get("song")
    if isinstance(raw_songs, dict):
        entries: list[Any] = [raw_songs]
    elif isinstance(raw_songs, list):
        entries = raw_songs
    else:
        return None
    changed = False
    for entry in entries:
        if isinstance(entry, dict) and _translate_song_entry_json(entry):
            changed = True
    if not changed:
        return None
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )


def _translate_song_list_xml(container_key: str, body: bytes) -> bytes | None:
    document = _parse_xml_document(body)
    if document is None:
        return None
    root = document.documentElement
    if root is None:
        return None
    container = _first_child(root, container_key)
    if container is None:
        return None
    changed = False
    for entry in _child_elements(container, "song"):
        if _translate_song_entry_element(entry):
            changed = True
    if not changed:
        return None
    return _serialize_xml(document)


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
