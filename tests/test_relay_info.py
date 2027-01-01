"""Relayed getArtistInfo2 / getAlbumInfo2 canonical ID translation (ADR-0027)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any, cast
from urllib.parse import parse_qsl, urlencode
from xml.etree import ElementTree as ET

import httpx
import pytest
from fastapi.responses import Response, StreamingResponse
from starlette.requests import Request

import subshim
import subshim.api.routes  # noqa: F401 - wraps routes before importing relay
from subshim.api import relay_info
from subshim.api.routers import relay as relay_module
from subshim.core.config import UpstreamConfig
from subshim.core.upstream_state import UpstreamState

UP = UpstreamConfig(name="up", type="subsonic", url="http://upstream.example:4533")


class _Stream(httpx.AsyncByteStream):
    def __init__(self, parts: AsyncIterator[bytes]) -> None:
        self.parts = parts

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for part in self.parts:
            yield part


async def _parts(*parts: bytes) -> AsyncIterator[bytes]:
    for part in parts:
        yield part


class _Stub:
    def __init__(
        self,
        body: bytes,
        *,
        status: int = 200,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.requests: list[httpx.Request] = []
        self.body = body
        self.status = status
        self.headers = headers or {"content-type": "application/json"}

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(
            self.status,
            headers=self.headers,
            stream=_Stream(_parts(self.body)),
        )


def _request(path: str, query: str = "") -> Request:
    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    app = SimpleNamespace(state=SimpleNamespace(upstream_state=UpstreamState()))
    scope: dict[str, Any] = {
        "type": "http",
        "method": "GET",
        "path": f"/rest/{path}",
        "query_string": query.encode(),
        "headers": [(b"host", b"evil.test")],
        "scheme": "http",
        "server": ("testserver", 80),
        "root_path": "",
        "app": app,
    }
    return Request(scope, receive)


def _patch(
    monkeypatch: pytest.MonkeyPatch,
    handler: Any,
    upstream: UpstreamConfig = UP,
) -> None:
    monkeypatch.setattr(relay_module, "_select_upstream", lambda: upstream)
    monkeypatch.setattr(
        relay_module,
        "create_relay_client",
        lambda timeout: httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            timeout=httpx.Timeout(timeout),
            follow_redirects=False,
        ),
    )


async def _body(response: Response) -> bytes:
    if isinstance(response, StreamingResponse):
        iterator = cast(AsyncIterator[bytes], response.body_iterator)
        return b"".join([chunk async for chunk in iterator])
    return bytes(response.body)


# --- Pure mapping helpers ---


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("subsonic_upstream:artist:ar-1", "ar-1"),
        ("subsonic_upstream:album:al-1", "al-1"),
        ("subsonic_upstream:song:tr-1", "tr-1"),
        ("subsonic_upstream:track:tr-1", "tr-1"),
        ("subsonic_upstream:raw-1", "raw-1"),
        ("subsonic_upstream:artist:ar:with:colons", "ar:with:colons"),
        ("subsonic_upstream:artist:", "subsonic_upstream:artist:"),
        ("subsonic_upstream:", "subsonic_upstream:"),
        ("subsonic_upstream", "subsonic_upstream"),
        ("ar-1", "ar-1"),
        ("yandex:artist:123", "yandex:artist:123"),
        ("-1", "-1"),
        ("", ""),
    ],
)
def test_canonical_to_upstream_id(value: str, expected: str) -> None:
    assert relay_info.canonical_to_upstream_id(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("ar-2", "subsonic_upstream:artist:ar-2"),
        ("-1", "-1"),
        ("", ""),
        (
            "subsonic_upstream:artist:ar-2",
            "subsonic_upstream:artist:ar-2",
        ),
        ("subsonic_upstream:ar-2", "subsonic_upstream:ar-2"),
    ],
)
def test_upstream_to_canonical_artist_id(value: str, expected: str) -> None:
    assert relay_info.upstream_to_canonical_artist_id(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("subsonic_upstream:artist:ar-1", "ar-1"),
        ("subsonic_upstream:track:tr-1", "tr-1"),
        ("subsonic_upstream:raw-1", "raw-1"),
        ("yandex:42", "42"),
        ("yandex:artist:42", "artist:42"),
        ("42", "42"),
        ("", ""),
    ],
)
def test_relay_fallback_request_id(value: str, expected: str) -> None:
    assert relay_info.relay_fallback_request_id(value) == expected


@pytest.mark.parametrize(
    ("value", "kind", "expected"),
    [
        ("tr-1", "song", "subsonic_upstream:song:tr-1"),
        ("ar-1", "artist", "subsonic_upstream:artist:ar-1"),
        ("al-1", "album", "subsonic_upstream:album:al-1"),
        ("-1", "artist", "-1"),
        ("", "artist", ""),
        (
            "subsonic_upstream:song:tr-1",
            "song",
            "subsonic_upstream:song:tr-1",
        ),
    ],
)
def test_upstream_to_canonical_entity_id(value: str, kind: str, expected: str) -> None:
    assert relay_info.upstream_to_canonical_entity_id(value, kind) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("mf-1_0123456789abcdef", "subsonic_upstream:mf-1"),
        ("mf-1", "subsonic_upstream:mf-1"),
        ("ar-2", "subsonic_upstream:ar-2"),
        ("-1", "-1"),
        ("", ""),
        ("subsonic_upstream:ar-2", "subsonic_upstream:ar-2"),
    ],
)
def test_upstream_to_canonical_cover_art(value: str, expected: str) -> None:
    assert relay_info.upstream_to_canonical_cover_art(value) == expected


def test_translate_song_list_response_handles_single_song_and_missing_fields() -> None:
    payload = {
        "subsonic-response": {
            "status": "ok",
            "topSongs": {
                "song": {
                    "id": "tr-2",
                    "title": "Only an ID",
                }
            },
        }
    }
    result = relay_info.translate_song_list_response(
        "topSongs", "json", json.dumps(payload).encode()
    )
    assert result is not None
    song = json.loads(result)["subsonic-response"]["topSongs"]["song"]
    assert song == {"id": "subsonic_upstream:song:tr-2", "title": "Only an ID"}


def test_translate_song_list_response_handles_xml_child_elements() -> None:
    body = b"""<subsonic-response status="ok" version="1.16.1">
      <topSongs>
        <song>
          <id>tr-1</id>
          <artistId>subsonic_upstream:artist:ar-1</artistId>
          <albumId></albumId>
          <coverArt>mf-1_0123456789abcdef</coverArt>
        </song>
      </topSongs>
    </subsonic-response>"""
    result = relay_info.translate_song_list_response("topSongs", "xml", body)
    assert result is not None
    root = ET.fromstring(result)  # noqa: S314 - server-generated XML
    song = root.find("topSongs/song")
    assert song is not None
    assert song.findtext("id") == "subsonic_upstream:song:tr-1"
    assert song.findtext("artistId") == "subsonic_upstream:artist:ar-1"
    assert song.find("albumId") is None
    assert song.findtext("coverArt") == "subsonic_upstream:mf-1"


def test_translate_song_list_response_returns_none_without_changes_or_payload() -> None:
    assert (
        relay_info.translate_song_list_response("topSongs", "json", b"not json") is None
    )
    assert (
        relay_info.translate_song_list_response(
            "topSongs", "json", b'{"subsonic-response":{"status":"ok"}}'
        )
        is None
    )
    assert (
        relay_info.translate_song_list_response(
            "topSongs", "json", b'{"subsonic-response":{"topSongs":{}}}'
        )
        is None
    )
    unchanged_json = (
        b'{"subsonic-response":{"topSongs":{"song":[{"id":"-1","artistId":"-1"}]}}}'
    )
    assert (
        relay_info.translate_song_list_response("topSongs", "json", unchanged_json)
        is None
    )
    assert relay_info.translate_song_list_response("topSongs", "other", b"") is None
    assert (
        relay_info.translate_song_list_response("topSongs", "xml", b"<not xml") is None
    )
    assert (
        relay_info.translate_song_list_response("topSongs", "xml", b"<other/>") is None
    )
    assert (
        relay_info.translate_song_list_response(
            "topSongs", "xml", b'<subsonic-response status="ok"/>'
        )
        is None
    )
    unchanged_xml = (
        b'<subsonic-response status="ok"><topSongs><song id="-1" '
        b'artistId="-1"/></topSongs></subsonic-response>'
    )
    assert (
        relay_info.translate_song_list_response("topSongs", "xml", unchanged_xml)
        is None
    )


@pytest.mark.parametrize(
    ("path", "query", "expected"),
    [
        (
            "getArtistInfo2",
            "id=subsonic_upstream%3Aartist%3Aar-1&f=json",
            "id=ar-1&f=json",
        ),
        (
            "getArtistInfo2.view",
            "id=subsonic_upstream%3Aartist%3Aar-1",
            "id=ar-1",
        ),
        (
            "getAlbumInfo2",
            "f=xml&id=subsonic_upstream%3Aalbum%3Aal-1",
            "f=xml&id=al-1",
        ),
        (
            "getAlbumInfo2",
            "id=subsonic_upstream%3Araw-1&x=a%20b",
            "id=raw-1&x=a%20b",
        ),
        ("getArtistInfo2", "id=ar-1&f=json", "id=ar-1&f=json"),
        (
            "getArtistInfo2",
            "id=yandex%3Aartist%3A1&f=json",
            "id=yandex%3Aartist%3A1&f=json",
        ),
        (
            "getSong",
            "id=subsonic_upstream%3Aartist%3Aar-1",
            "id=subsonic_upstream%3Aartist%3Aar-1",
        ),
        ("getArtistInfo2", "f=json", "f=json"),
        ("getArtistInfo2", "", ""),
        ("getArtistInfo2", "&&id=subsonic_upstream%3Aartist%3Aar-1", "&&id=ar-1"),
    ],
)
def test_translate_info_query(path: str, query: str, expected: str) -> None:
    assert relay_info.translate_info_query(path, query) == expected


def test_translate_info_query_preserves_other_encoding() -> None:
    query = "id=subsonic_upstream%3Aartist%3Aar%3A1&x=a%20b&flag"
    translated = relay_info.translate_info_query("getArtistInfo2", query)
    pairs = parse_qsl(translated, keep_blank_values=True)
    assert pairs == [("id", "ar:1"), ("x", "a b"), ("flag", "")]
    assert "x=a%20b" in translated
    assert "flag" in translated


@pytest.mark.parametrize(
    ("path", "query", "expected"),
    [
        (
            "getTopSongs",
            "artist=subsonic_upstream%3Aartist%3Aar-1&f=json",
            "artist=ar-1&f=json",
        ),
        (
            "getTopSongs.view",
            "artist=subsonic_upstream%3Atrack%3Atr-1&count=5",
            "artist=tr-1&count=5",
        ),
        (
            "getTopSongs",
            "artist=yandex%3Aartist%3A1",
            "artist=yandex%3Aartist%3A1",
        ),
        (
            "getTopSongs",
            "id=subsonic_upstream%3Aartist%3Aar-1",
            "id=ar-1",
        ),
        (
            "getSimilarSongs",
            "id=subsonic_upstream%3Aartist%3Aar-1&count=10",
            "id=ar-1&count=10",
        ),
        (
            "getSimilarSongs2.view",
            "id=subsonic_upstream%3Asong%3Atr-1",
            "id=tr-1",
        ),
        (
            "getSong",
            "id=subsonic_upstream%3Asong%3Atr-1",
            "id=subsonic_upstream%3Asong%3Atr-1",
        ),
    ],
)
def test_translate_relay_query(path: str, query: str, expected: str) -> None:
    assert relay_info.translate_relay_query(path, query) == expected


@pytest.mark.parametrize(
    ("content_type", "expected"),
    [
        (None, None),
        ("", None),
        ("application/json", "json"),
        ("application/json; charset=utf-8", "json"),
        ("application/subsonic+json", "json"),
        ("application/xml", "xml"),
        ("text/xml; charset=utf-8", "xml"),
        ("application/vnd.subsonic+xml", "xml"),
        ("text/plain", None),
    ],
)
def test_response_kind(content_type: str | None, expected: str | None) -> None:
    assert relay_info.response_kind(content_type) == expected


def test_endpoint_helpers() -> None:
    assert relay_info.endpoint_name("/getArtistInfo2.view/") == "getArtistInfo2"
    assert relay_info.endpoint_name("getAlbumInfo2") == "getAlbumInfo2"
    assert relay_info.is_artist_info_endpoint("getArtistInfo2.view")
    assert not relay_info.is_artist_info_endpoint("getAlbumInfo2")


# --- Response translation ---


ARTIST_INFO_ENVELOPE: dict[str, Any] = {
    "subsonic-response": {
        "status": "ok",
        "version": "1.16.1",
        "type": "navidrome",
        "serverVersion": "0.65.0 (b2debbb3)",
        "openSubsonic": True,
        "artistInfo2": {
            "biography": "Bio",
            "lastFmUrl": "https://last.fm/artist",
            "similarArtist": [
                {
                    "id": "ar-2",
                    "name": "Miles Davis",
                    "coverArt": "ar-2",
                    "albumCount": 4,
                    "roles": ["maincredit"],
                    "sortName": "Miles Davis",
                    "musicBrainzId": "mb-2",
                    "artistImageUrl": "http://img/2",
                    "starred": "2025-01-01T00:00:00Z",
                    "userRating": 5,
                    "extraField": "keep",
                },
                {"id": "-1", "name": "Unknown", "coverArt": ""},
                {"id": "subsonic_upstream:artist:ar-3", "name": "Canonical"},
                {"id": "", "name": "No ID"},
            ],
        },
    }
}


def test_json_artist_info_translates_similar_artists() -> None:
    body = json.dumps(ARTIST_INFO_ENVELOPE).encode("utf-8")
    translated = relay_info.translate_artist_info_response("json", body)
    assert translated is not None
    payload = json.loads(translated)
    envelope = payload["subsonic-response"]
    # translate_artist_info_response does not touch envelope identity; item 53
    # normalizes relayed envelopes in the relay router instead.
    assert envelope["type"] == "navidrome"
    assert envelope["serverVersion"] == "0.65.0 (b2debbb3)"
    assert envelope["version"] == "1.16.1"
    assert envelope["openSubsonic"] is True
    info = envelope["artistInfo2"]
    assert info["biography"] == "Bio"
    assert info["lastFmUrl"] == "https://last.fm/artist"

    first, unknown, canonical, no_id = info["similarArtist"]
    assert first["id"] == "subsonic_upstream:artist:ar-2"
    assert first["coverArt"] == "ar-2"
    assert first["name"] == "Miles Davis"
    assert first["albumCount"] == 4
    assert first["roles"] == ["maincredit"]
    assert first["sortName"] == "Miles Davis"
    assert first["musicBrainzId"] == "mb-2"
    assert first["artistImageUrl"] == "http://img/2"
    assert first["starred"] == "2025-01-01T00:00:00Z"
    assert first["userRating"] == 5
    assert first["extraField"] == "keep"
    assert unknown == {"id": "-1", "name": "Unknown"}
    assert canonical == {"id": "subsonic_upstream:artist:ar-3", "name": "Canonical"}
    assert no_id == {"id": "", "name": "No ID"}


def test_json_artist_info_supports_single_similar_artist_object() -> None:
    payload = {
        "subsonic-response": {
            "status": "ok",
            "artistInfo2": {
                "similarArtist": {"id": "ar-2", "name": "Miles", "coverArt": ""}
            },
        }
    }
    translated = relay_info.translate_artist_info_response(
        "json", json.dumps(payload).encode("utf-8")
    )
    assert translated is not None
    entry = json.loads(translated)["subsonic-response"]["artistInfo2"]["similarArtist"]
    assert entry == {"id": "subsonic_upstream:artist:ar-2", "name": "Miles"}


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"[]",
        b'{"subsonic-response": []}',
        b'{"subsonic-response": {"status": "ok"}}',
        b'{"subsonic-response": {"status": "ok", "artistInfo2": {}}}',
        b'{"subsonic-response": {"status": "ok", "artistInfo2": {"similarArtist": 3}}}',
        b'{"subsonic-response": {"status": "ok", "artistInfo2": {"similarArtist": ['
        b'{"id": "subsonic_upstream:artist:ar-2", "coverArt": "ar-2"}]}}}',
    ],
)
def test_json_artist_info_returns_none_when_unchanged_or_unparseable(
    body: bytes,
) -> None:
    assert relay_info.translate_artist_info_response("json", body) is None


def test_json_artist_info_ignores_non_dict_entries() -> None:
    body = json.dumps(
        {
            "subsonic-response": {
                "status": "ok",
                "artistInfo2": {"similarArtist": ["weird", {"id": "ar-2"}]},
            }
        }
    ).encode("utf-8")
    translated = relay_info.translate_artist_info_response("json", body)
    assert translated is not None
    entries = json.loads(translated)["subsonic-response"]["artistInfo2"][
        "similarArtist"
    ]
    assert entries == ["weird", {"id": "subsonic_upstream:artist:ar-2"}]


def test_unknown_response_kind_is_unchanged() -> None:
    assert relay_info.translate_artist_info_response("text", b"whatever") is None


XML_ARTIST_INFO = (
    b'<?xml version="1.0" encoding="UTF-8"?>\n'
    b'<subsonic-response xmlns="http://subsonic.org/restapi" status="ok" '
    b'version="1.16.1" type="navidrome" serverVersion="0.65.0 (b2debbb3)">\n'
    b"  <artistInfo2>\n"
    b"    <biography>Bio</biography>\n"
    b'    <similarArtist id="ar-2" name="Miles Davis" coverArt="ar-2" '
    b'albumCount="4" roles="maincredit" sortName="Miles Davis" '
    b'musicBrainzId="mb-2" artistImageUrl="http://img/2" '
    b'starred="2025-01-01T00:00:00Z" userRating="5" extra="keep"/>\n'
    b'    <similarArtist id="-1" name="Unknown" coverArt=""/>\n'
    b'    <similarArtist id="subsonic_upstream:artist:ar-3" name="Canonical"/>\n'
    b"    <similarArtist><id>ar-4</id><name>Child</name><coverArt/></similarArtist>\n"
    b"    <similarArtist><id>subsonic_upstream:artist:ar-5</id>"
    b"<name>CanonicalChild</name><coverArt>ar-5</coverArt></similarArtist>\n"
    b"  </artistInfo2>\n"
    b"</subsonic-response>\n"
)


def test_xml_artist_info_translates_similar_artists() -> None:
    translated = relay_info.translate_artist_info_response("xml", XML_ARTIST_INFO)
    assert translated is not None
    assert b'xmlns="http://subsonic.org/restapi"' in translated
    root = ET.fromstring(translated)  # noqa: S314 - test parses server XML
    ns = "{http://subsonic.org/restapi}"
    assert root.tag == f"{ns}subsonic-response"
    # translate_artist_info_response does not touch envelope identity; item 53
    # normalizes relayed envelopes in the relay router instead.
    assert root.get("type") == "navidrome"
    assert root.get("serverVersion") == "0.65.0 (b2debbb3)"
    assert root.findtext(f"{ns}artistInfo2/{ns}biography") == "Bio"

    entries = root.findall(f"{ns}artistInfo2/{ns}similarArtist")
    assert entries[0].get("id") == "subsonic_upstream:artist:ar-2"
    assert entries[0].get("coverArt") == "ar-2"
    assert entries[0].get("name") == "Miles Davis"
    assert entries[0].get("albumCount") == "4"
    assert entries[0].get("roles") == "maincredit"
    assert entries[0].get("sortName") == "Miles Davis"
    assert entries[0].get("musicBrainzId") == "mb-2"
    assert entries[0].get("artistImageUrl") == "http://img/2"
    assert entries[0].get("starred") == "2025-01-01T00:00:00Z"
    assert entries[0].get("userRating") == "5"
    assert entries[0].get("extra") == "keep"

    assert entries[1].get("id") == "-1"
    assert entries[1].get("coverArt") is None
    assert entries[2].get("id") == "subsonic_upstream:artist:ar-3"
    assert entries[2].get("coverArt") is None
    assert entries[3].findtext(f"{ns}id") == "subsonic_upstream:artist:ar-4"
    assert entries[3].find(f"{ns}coverArt") is None
    assert entries[4].findtext(f"{ns}id") == "subsonic_upstream:artist:ar-5"
    assert entries[4].findtext(f"{ns}coverArt") == "ar-5"


@pytest.mark.parametrize(
    "body",
    [
        b"not xml",
        b"<other/>",
        b"<subsonic-response><status>ok</status></subsonic-response>",
        b"<subsonic-response><artistInfo2>"
        b'<similarArtist id="subsonic_upstream:artist:ar-2" coverArt="ar-2"/>'
        b"</artistInfo2></subsonic-response>",
    ],
)
def test_xml_artist_info_returns_none_when_unchanged_or_unparseable(
    body: bytes,
) -> None:
    assert relay_info.translate_artist_info_response("xml", body) is None


def test_xml_artist_info_handles_entry_without_id_or_cover() -> None:
    body = (
        b"<subsonic-response><artistInfo2>"
        b'<similarArtist id="ar-2" coverArt="ar-2"/>'
        b"<similarArtist><name>No ID</name></similarArtist>"
        b"</artistInfo2></subsonic-response>"
    )
    translated = relay_info.translate_artist_info_response("xml", body)
    assert translated is not None
    root = ET.fromstring(translated)  # noqa: S314 - test parses server XML
    entries = root.findall("artistInfo2/similarArtist")
    assert entries[0].get("id") == "subsonic_upstream:artist:ar-2"
    assert entries[1].get("id") is None
    assert entries[1].findtext("name") == "No ID"


# --- Relay integration ---


@pytest.mark.parametrize(
    ("mode", "upstream"),
    [
        ("standalone", UP),
        (
            "standalone",
            UpstreamConfig(
                name="up",
                type="subsonic",
                url=UP.url,
                username="up-user",
                password="up-pass",
            ),
        ),
        ("gateway", UP),
    ],
)
async def test_relay_maps_canonical_artist_id_to_upstream(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    upstream: UpstreamConfig,
) -> None:
    payload = json.dumps(ARTIST_INFO_ENVELOPE).encode("utf-8")
    state = _Stub(payload)
    _patch(monkeypatch, state, upstream)
    monkeypatch.setattr(
        relay_module,
        "get_settings",
        lambda: SimpleNamespace(
            server=SimpleNamespace(
                mode=mode, max_request_size=1024 * 1024, request_timeout=5
            )
        ),
    )

    response = await relay_module.relay(
        _request(
            "getArtistInfo2",
            "id=subsonic_upstream%3Aartist%3Aar-1&f=json",
        ),
        "getArtistInfo2",
    )

    assert isinstance(response, Response)
    assert state.requests[0].url.params["id"] == "ar-1"
    assert state.requests[0].url.params["f"] == "json"
    assert response.status_code == 200
    response_body = bytes(response.body)
    assert response.headers["content-type"] == "application/json"
    assert response.headers["content-length"] == str(len(response_body))
    body = json.loads(response_body)
    envelope = body["subsonic-response"]
    # Item 53: relayed envelope identity is normalized to subshim.
    assert envelope["type"] == "subshim"
    assert envelope["serverVersion"] == subshim.__version__
    similar = envelope["artistInfo2"]["similarArtist"]
    assert similar[0]["id"] == "subsonic_upstream:artist:ar-2"
    assert similar[0]["coverArt"] == "ar-2"
    assert similar[1] == {"id": "-1", "name": "Unknown"}


@pytest.mark.parametrize(
    ("path", "query", "expected_id"),
    [
        ("getArtistInfo2", "id=subsonic_upstream%3Aartist%3Aar-1", "ar-1"),
        ("getArtistInfo2.view", "id=subsonic_upstream%3Aartist%3Aar-1", "ar-1"),
        ("getArtistInfo2", "id=ar-1", "ar-1"),
        ("getAlbumInfo2", "id=subsonic_upstream%3Aalbum%3Aal-1", "al-1"),
        ("getAlbumInfo2.view", "id=subsonic_upstream%3Aalbum%3Aal-1", "al-1"),
        ("getAlbumInfo2", "id=subsonic_upstream%3Asong%3Atr-1", "tr-1"),
        ("getAlbumInfo2", "id=subsonic_upstream%3Atrack%3Atr-1", "tr-1"),
        ("getAlbumInfo2", "id=subsonic_upstream%3Araw-1", "raw-1"),
        ("getAlbumInfo2", "id=al-1", "al-1"),
        ("getAlbumInfo2", "id=yandex%3Aalbum%3A1", "yandex:album:1"),
    ],
)
async def test_relay_info_endpoint_request_id_mapping(
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    query: str,
    expected_id: str,
) -> None:
    import subshim as _subshim

    payload = (
        b'{"subsonic-response":{"status":"ok","type":"subshim","serverVersion":"'
        + _subshim.__version__.encode()
        + b"}}"
    )
    state = _Stub(payload)
    _patch(monkeypatch, state)

    response = await relay_module.relay(_request(path, query), path)

    assert response.status_code == 200
    assert state.requests[0].url.params["id"] == expected_id
    assert await _body(response) == payload


@pytest.mark.parametrize(
    "artist_id",
    [
        "zvuk:artist:201599",
        "zvuk:artist:42",
        "yandex:artist:123",
        "kion:artist:456",
    ],
)
@pytest.mark.parametrize(
    ("path", "response_format"),
    [
        ("getArtistInfo2", "json"),
        ("getArtistInfo2.view", "xml"),
    ],
)
async def test_relay_artist_info2_degrades_for_provider_scoped_artist(
    monkeypatch: pytest.MonkeyPatch,
    artist_id: str,
    path: str,
    response_format: str,
) -> None:
    state = _Stub(
        b'{"subsonic-response":{"status":"failed","version":"1.16.1",'
        b'"error":{"code":70,"message":"data not found"}}}'
    )
    _patch(monkeypatch, state)

    response = await relay_module.relay(
        _request(path, urlencode({"id": artist_id, "f": response_format})),
        path,
    )

    assert state.requests == []
    assert response.status_code == 200
    if response_format == "xml":
        assert response.headers["content-type"].startswith("application/xml")
        root = ET.fromstring(bytes(response.body))  # noqa: S314 - server XML
        assert root.findtext("status") == "ok"
        assert root.find("artistInfo2") is not None
        assert root.find("error") is None
    else:
        envelope = json.loads(bytes(response.body))["subsonic-response"]
        assert envelope["status"] == "ok"
        assert envelope["artistInfo2"] == {}
        assert "error" not in envelope


@pytest.mark.parametrize(
    ("artist_id", "upstream_id"),
    [
        ("missing", "missing"),
        ("zvuk:artist:", "zvuk:artist:"),
        ("zvuk:album:42", "zvuk:album:42"),
        ("zvuk:song:42", "zvuk:song:42"),
    ],
)
async def test_relay_artist_info2_unknown_artist_ids_keep_code_70(
    monkeypatch: pytest.MonkeyPatch,
    artist_id: str,
    upstream_id: str,
) -> None:
    body = (
        b'{"subsonic-response":{"status":"failed","version":"1.16.1",'
        b'"error":{"code":70,"message":"data not found"}}}'
    )
    state = _Stub(body)
    _patch(monkeypatch, state)

    response = await relay_module.relay(
        _request("getArtistInfo2", urlencode({"id": artist_id, "f": "json"})),
        "getArtistInfo2",
    )

    assert state.requests[0].url.params["id"] == upstream_id
    envelope = json.loads(await _body(response))["subsonic-response"]
    assert envelope["status"] == "failed"
    assert envelope["error"]["code"] == 70
    assert envelope["error"]["message"] == "data not found"


async def test_relay_album_info_keeps_response_bytes_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subshim as _subshim

    payload = (
        b'{"subsonic-response":{"status":"ok","version":"1.16.1",'
        b'"type":"subshim","serverVersion":"'
        + _subshim.__version__.encode()
        + b'","albumInfo":{"notes":"Notes","musicBrainzId":"mb-album",'
        b'"smallImageUrl":"http://img/s","mediumImageUrl":"http://img/m",'
        b'"largeImageUrl":"http://img/l"}}}'
    )
    state = _Stub(payload)
    _patch(monkeypatch, state)

    response = await relay_module.relay(
        _request("getAlbumInfo2", "id=subsonic_upstream%3Aalbum%3Aal-1"),
        "getAlbumInfo2",
    )

    assert isinstance(response, StreamingResponse) is False
    assert state.requests[0].url.params["id"] == "al-1"
    assert response.headers["content-type"] == "application/json"
    assert await _body(response) == payload


async def test_relay_xml_artist_info_is_translated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _Stub(XML_ARTIST_INFO, headers={"content-type": "application/xml"})
    _patch(monkeypatch, state)

    response = await relay_module.relay(
        _request("getArtistInfo2", "id=subsonic_upstream%3Aartist%3Aar-1&f=xml"),
        "getArtistInfo2",
    )

    assert isinstance(response, Response)
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/xml"
    assert state.requests[0].url.params["id"] == "ar-1"
    root = ET.fromstring(response.body)  # noqa: S314 - test parses server XML
    ns = "{http://subsonic.org/restapi}"
    # Item 53: relayed envelope identity is normalized to subshim.
    assert root.get("type") == "subshim"
    assert root.get("serverVersion") == subshim.__version__
    entries = root.findall(f"{ns}artistInfo2/{ns}similarArtist")
    assert entries[0].get("id") == "subsonic_upstream:artist:ar-2"
    assert entries[0].get("coverArt") == "ar-2"


_TOP_SONGS_JSON = {
    "subsonic-response": {
        "status": "ok",
        "version": "1.16.1",
        "type": "subsonic",
        "serverVersion": "0.65.0",
        "topSongs": {
            "song": [
                {
                    "id": "tr-1",
                    "title": "Top One",
                    "parent": "al-1",
                    "artistId": "ar-1",
                    "albumId": "al-1",
                    "coverArt": "mf-1_0123456789abcdef",
                    "artists": [{"id": "ar-1", "name": "Artist", "coverArt": "ar-1"}],
                    "albumArtists": [
                        {
                            "id": "subsonic_upstream:artist:ar-2",
                            "name": "Album Artist",
                            "coverArt": "",
                        }
                    ],
                    "contributors": [
                        {
                            "role": "composer",
                            "artist": {"id": "ar-3", "coverArt": "ar-3"},
                        }
                    ],
                },
                {
                    "id": "-1",
                    "title": "Unknown",
                    "artistId": "-1",
                    "albumId": "",
                    "coverArt": "",
                },
            ]
        },
    }
}

_TOP_SONGS_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<subsonic-response xmlns="http://subsonic.org/restapi" status="ok"
 version="1.16.1" type="subsonic" serverVersion="0.65.0">
  <topSongs>
    <song id="tr-1" title="Top One" parent="al-1" artistId="ar-1"
     albumId="al-1" coverArt="mf-1_0123456789abcdef">
      <artists><artist id="ar-1" name="Artist" coverArt="ar-1"/></artists>
      <albumArtists>
        <artist id="subsonic_upstream:artist:ar-2" name="Album Artist"/>
      </albumArtists>
      <contributors>
        <contributor role="composer">
          <artist id="ar-3" name="Composer" coverArt="ar-3"/>
        </contributor>
      </contributors>
    </song>
    <song id="-1" title="Unknown" artistId="-1" coverArt=""/>
  </topSongs>
</subsonic-response>
"""


async def test_relay_top_songs_rewrites_ids_and_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _Stub(json.dumps(_TOP_SONGS_JSON).encode("utf-8"))
    _patch(monkeypatch, state)

    response = await relay_module.relay(
        _request(
            "getTopSongs",
            "artist=subsonic_upstream%3Aartist%3Aar-1&f=json",
        ),
        "getTopSongs",
    )

    assert state.requests[0].url.params["artist"] == "ar-1"
    assert state.requests[0].url.params["f"] == "json"
    envelope = json.loads(await _body(response))["subsonic-response"]
    assert envelope["type"] == "subshim"
    assert envelope["serverVersion"] == subshim.__version__
    songs = envelope["topSongs"]["song"]
    assert songs[0]["id"] == "subsonic_upstream:song:tr-1"
    assert songs[0]["parent"] == "subsonic_upstream:album:al-1"
    assert songs[0]["artistId"] == "subsonic_upstream:artist:ar-1"
    assert songs[0]["albumId"] == "subsonic_upstream:album:al-1"
    assert songs[0]["coverArt"] == "subsonic_upstream:mf-1"
    assert songs[0]["artists"] == [
        {
            "id": "subsonic_upstream:artist:ar-1",
            "name": "Artist",
            "coverArt": "subsonic_upstream:ar-1",
        }
    ]
    assert songs[0]["albumArtists"] == [
        {"id": "subsonic_upstream:artist:ar-2", "name": "Album Artist"}
    ]
    assert songs[0]["contributors"] == [
        {
            "role": "composer",
            "artist": {
                "id": "subsonic_upstream:artist:ar-3",
                "coverArt": "subsonic_upstream:ar-3",
            },
        }
    ]
    assert songs[1]["id"] == "-1"
    assert songs[1]["artistId"] == "-1"
    assert "albumId" not in songs[1]
    assert "coverArt" not in songs[1]


async def test_relay_top_songs_rewrites_xml_ids_and_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _Stub(_TOP_SONGS_XML, headers={"content-type": "application/xml"})
    _patch(monkeypatch, state)

    response = await relay_module.relay(
        _request(
            "getTopSongs.view",
            "artist=subsonic_upstream%3Aartist%3Aar-1&f=xml",
        ),
        "getTopSongs.view",
    )

    assert state.requests[0].url.params["artist"] == "ar-1"
    root = ET.fromstring(bytes(response.body))  # noqa: S314 - test parses server XML
    ns = "{http://subsonic.org/restapi}"
    assert root.get("type") == "subshim"
    assert root.get("serverVersion") == subshim.__version__
    songs = root.findall(f"{ns}topSongs/{ns}song")
    assert songs[0].get("id") == "subsonic_upstream:song:tr-1"
    assert songs[0].get("parent") == "subsonic_upstream:album:al-1"
    assert songs[0].get("artistId") == "subsonic_upstream:artist:ar-1"
    assert songs[0].get("albumId") == "subsonic_upstream:album:al-1"
    assert songs[0].get("coverArt") == "subsonic_upstream:mf-1"
    artist = songs[0].find(f"{ns}artists/{ns}artist")
    assert artist is not None
    assert artist.get("id") == "subsonic_upstream:artist:ar-1"
    assert artist.get("coverArt") == "subsonic_upstream:ar-1"
    album_artist = songs[0].find(f"{ns}albumArtists/{ns}artist")
    assert album_artist is not None
    assert album_artist.get("id") == "subsonic_upstream:artist:ar-2"
    contributor = songs[0].find(f"{ns}contributors/{ns}contributor/{ns}artist")
    assert contributor is not None
    assert contributor.get("id") == "subsonic_upstream:artist:ar-3"
    assert contributor.get("coverArt") == "subsonic_upstream:ar-3"
    assert songs[1].get("id") == "-1"
    assert songs[1].get("artistId") == "-1"
    assert songs[1].get("coverArt") is None


@pytest.mark.parametrize(
    ("endpoint", "canonical_id", "upstream_id"),
    [
        (
            "getArtistInfo2",
            "subsonic_upstream:artist:missing",
            "missing",
        ),
        (
            "getAlbumInfo2",
            "subsonic_upstream:album:missing",
            "missing",
        ),
    ],
)
async def test_relay_info_unknown_id_keeps_code_70(
    monkeypatch: pytest.MonkeyPatch,
    endpoint: str,
    canonical_id: str,
    upstream_id: str,
) -> None:
    body = (
        b'{"subsonic-response":{"status":"failed","version":"1.16.1",'
        b'"type":"subshim","serverVersion":"'
        + subshim.__version__.encode()
        + b'","error":{"code":70,"message":"data not found"}}}'
    )
    state = _Stub(body)
    _patch(monkeypatch, state)

    response = await relay_module.relay(
        _request(endpoint, f"id={canonical_id}"),
        endpoint,
    )

    assert state.requests[0].url.params["id"] == upstream_id
    assert response.status_code == 200
    response_body = await _body(response)
    assert response_body == body
    envelope = json.loads(response_body)["subsonic-response"]
    assert envelope["status"] == "failed"
    assert envelope["error"]["code"] == 70
    assert envelope["type"] == "subshim"
    assert envelope["serverVersion"] == subshim.__version__


def test_normalize_envelope_unknown_kind_returns_none() -> None:
    assert relay_info.normalize_envelope("text", b"{}") is None


def test_normalize_envelope_json_invalid_json_returns_none() -> None:
    assert relay_info.normalize_envelope("json", b"not json") is None


def test_normalize_envelope_json_not_dict_returns_none() -> None:
    assert relay_info.normalize_envelope("json", b"[1,2,3]") is None


def test_normalize_envelope_json_no_envelope_dict_returns_none() -> None:
    assert (
        relay_info.normalize_envelope("json", b'{"subsonic-response": "not a dict"}')
        is None
    )


def test_normalize_envelope_json_already_normalized_returns_none() -> None:
    body = (
        b'{"subsonic-response":{"status":"ok","version":"1.16.1",'
        b'"type":"subshim","serverVersion":"' + subshim.__version__.encode() + b'"}}'
    )
    assert relay_info.normalize_envelope("json", body) is None


def test_normalize_envelope_json_missing_type_and_server_version() -> None:
    body = b'{"subsonic-response":{"status":"ok","version":"1.16.1"}}'
    result = relay_info.normalize_envelope("json", body)
    assert result is not None
    data = json.loads(result)
    assert data["subsonic-response"]["type"] == "subshim"
    assert data["subsonic-response"]["serverVersion"] == subshim.__version__
    assert data["subsonic-response"]["status"] == "ok"


def test_normalize_envelope_json_wrong_type_and_server_version() -> None:
    body = (
        b'{"subsonic-response":{"status":"ok","version":"1.16.1",'
        b'"type":"navidrome","serverVersion":"0.65.0"}}'
    )
    result = relay_info.normalize_envelope("json", body)
    assert result is not None
    data = json.loads(result)
    assert data["subsonic-response"]["type"] == "subshim"
    assert data["subsonic-response"]["serverVersion"] == subshim.__version__


def test_normalize_envelope_xml_invalid_xml_returns_none() -> None:
    assert relay_info.normalize_envelope("xml", b"<not-closed") is None


def test_normalize_envelope_xml_not_subsonic_response_returns_none() -> None:
    assert relay_info.normalize_envelope("xml", b"<foo/>") is None


def test_normalize_envelope_xml_already_normalized_returns_none() -> None:
    body = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<subsonic-response status="ok" version="1.16.1"'
        b' type="subshim" serverVersion="' + subshim.__version__.encode() + b'"/>'
    )
    assert relay_info.normalize_envelope("xml", body) is None


def test_normalize_envelope_xml_type_attr_and_sv_attr_wrong() -> None:
    body = (
        b'<subsonic-response status="ok" version="1.16.1"'
        b' type="navidrome" serverVersion="0.65.0"/>'
    )
    result = relay_info.normalize_envelope("xml", body)
    assert result is not None
    assert b'type="subshim"' in result
    assert b'serverVersion="' + subshim.__version__.encode() + b'"' in result


def test_normalize_envelope_xml_type_child_element_wrong() -> None:
    body = (
        b'<subsonic-response status="ok" version="1.16.1">'
        b"<type>navidrome</type>"
        b"<serverVersion>0.65.0</serverVersion>"
        b"</subsonic-response>"
    )
    result = relay_info.normalize_envelope("xml", body)
    assert result is not None
    assert b"<type>subshim</type>" in result
    assert (
        b"<serverVersion>" + subshim.__version__.encode() + b"</serverVersion>"
        in result
    )


def test_normalize_envelope_xml_missing_type_and_server_version_child_elements() -> (
    None
):
    body = b'<subsonic-response status="ok" version="1.16.1"/>'
    result = relay_info.normalize_envelope("xml", body)
    assert result is not None
    assert b"<type>subshim</type>" in result
    assert (
        b"<serverVersion>" + subshim.__version__.encode() + b"</serverVersion>"
        in result
    )


def test_normalize_envelope_xml_type_attr_correct_child_server_version_wrong() -> None:
    body = (
        b'<subsonic-response status="ok" version="1.16.1"'
        b' type="subshim"><serverVersion>0.65.0</serverVersion></subsonic-response>'
    )
    result = relay_info.normalize_envelope("xml", body)
    sv = subshim.__version__.encode()
    assert result is not None
    assert b'type="subshim"' in result
    assert b"<serverVersion>" + sv + b"</serverVersion>" in result


def test_normalize_envelope_xml_type_child_correct_server_version_attr_wrong() -> None:
    body = (
        b'<subsonic-response status="ok" version="1.16.1" serverVersion="0.65.0">'
        b"<type>subshim</type></subsonic-response>"
    )
    result = relay_info.normalize_envelope("xml", body)
    assert result is not None
    assert b"<type>subshim</type>" in result
    assert b'serverVersion="' + subshim.__version__.encode() + b'"' in result


# --- Legacy getArtistInfo / getAlbumInfo synthesis ---


def test_upstream_info_path_maps_legacy_endpoints_to_info2() -> None:
    assert relay_info.upstream_info_path("getArtistInfo") == "getArtistInfo2"
    assert relay_info.upstream_info_path("getArtistInfo.view") == "getArtistInfo2.view"
    assert relay_info.upstream_info_path("getAlbumInfo") == "getAlbumInfo2"
    assert relay_info.upstream_info_path("/getAlbumInfo.view/") == "getAlbumInfo2.view"
    assert relay_info.upstream_info_path("getArtistInfo2.view") == "getArtistInfo2.view"
    assert relay_info.upstream_info_path("getSong") == "getSong"


@pytest.mark.parametrize(
    ("path", "query", "expected"),
    [
        (
            "getArtistInfo",
            "id=subsonic_upstream%3Aartist%3Aar-1&f=json",
            "id=ar-1&f=json",
        ),
        (
            "getArtistInfo.view",
            "f=xml&id=subsonic_upstream%3Aartist%3Aar-1",
            "f=xml&id=ar-1",
        ),
        (
            "getAlbumInfo",
            "id=subsonic_upstream%3Aalbum%3Aal-1&f=json",
            "id=al-1&f=json",
        ),
        (
            "getAlbumInfo.view",
            "id=al-1",
            "id=al-1",
        ),
    ],
)
def test_translate_info_query_legacy_endpoints(
    path: str, query: str, expected: str
) -> None:
    assert relay_info.translate_info_query(path, query) == expected


def test_legacy_artist_json_synthesizes_legacy_shape_from_info2() -> None:
    body = json.dumps(ARTIST_INFO_ENVELOPE).encode("utf-8")
    translated = relay_info.translate_legacy_artist_info_response("json", body)
    assert translated is not None
    envelope = json.loads(translated)["subsonic-response"]
    assert "artistInfo2" not in envelope
    info = envelope["artistInfo"]
    assert info["biography"] == "Bio"
    assert info["lastFmUrl"] == "https://last.fm/artist"

    first, unknown, canonical, no_id = info["similarArtist"]
    assert first["id"] == "ar-2"
    assert first["name"] == "Miles Davis"
    assert first["coverArt"] == "ar-2"
    assert first["albumCount"] == 4
    assert first["roles"] == ["maincredit"]
    assert first["sortName"] == "Miles Davis"
    assert first["musicBrainzId"] == "mb-2"
    assert first["artistImageUrl"] == "http://img/2"
    assert first["extraField"] == "keep"
    assert unknown == {"id": "-1", "name": "Unknown"}
    assert canonical == {"id": "ar-3", "name": "Canonical"}
    assert no_id == {"id": "", "name": "No ID"}


def test_legacy_artist_json_handles_existing_wrapper_and_single_similar() -> None:
    payload = {
        "subsonic-response": {
            "status": "ok",
            "artistInfo": {
                "biography": "Bio",
                "similarArtist": {
                    "id": "subsonic_upstream:artist:ar-2",
                    "name": "Miles",
                    "coverArt": "",
                },
            },
        }
    }
    translated = relay_info.translate_legacy_artist_info_response(
        "json", json.dumps(payload).encode("utf-8")
    )
    assert translated is not None
    info = json.loads(translated)["subsonic-response"]["artistInfo"]
    assert info["similarArtist"] == {"id": "ar-2", "name": "Miles"}


def test_legacy_artist_json_renames_even_without_similar_artist() -> None:
    body = json.dumps(
        {
            "subsonic-response": {
                "status": "ok",
                "artistInfo2": {"biography": "Bio", "musicBrainzId": "mb-1"},
            }
        }
    ).encode("utf-8")
    translated = relay_info.translate_legacy_artist_info_response("json", body)
    assert translated is not None
    envelope = json.loads(translated)["subsonic-response"]
    assert "artistInfo2" not in envelope
    assert envelope["artistInfo"] == {"biography": "Bio", "musicBrainzId": "mb-1"}


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"[]",
        b'{"subsonic-response": []}',
        b'{"subsonic-response": {"status": "ok"}}',
        b'{"subsonic-response": {"status": "ok", "artistInfo": {}}}',
        b'{"subsonic-response": {"status": "ok", "artistInfo": {"similarArtist": 3}}}',
        b'{"subsonic-response": {"status": "ok", "artistInfo": {"similarArtist": ['
        b'{"id": "ar-2", "name": "Miles"}]}}}',
    ],
)
def test_legacy_artist_json_returns_none_when_unchanged_or_unparseable(
    body: bytes,
) -> None:
    assert relay_info.translate_legacy_artist_info_response("json", body) is None


def test_legacy_artist_xml_synthesizes_legacy_shape_from_info2() -> None:
    translated = relay_info.translate_legacy_artist_info_response(
        "xml", XML_ARTIST_INFO
    )
    assert translated is not None
    assert b'xmlns="http://subsonic.org/restapi"' in translated
    root = ET.fromstring(translated)  # noqa: S314 - test parses server XML
    ns = "{http://subsonic.org/restapi}"
    assert root.get("type") == "navidrome"
    assert root.find(f"{ns}artistInfo2") is None
    assert root.findtext(f"{ns}artistInfo/{ns}biography") == "Bio"
    entries = root.findall(f"{ns}artistInfo/{ns}similarArtist")
    assert entries[0].get("id") == "ar-2"
    assert entries[0].get("coverArt") == "ar-2"
    assert entries[0].get("albumCount") == "4"
    assert entries[0].get("extra") == "keep"
    assert entries[1].get("id") == "-1"
    assert entries[1].get("coverArt") is None
    assert entries[2].get("id") == "ar-3"
    assert entries[3].findtext(f"{ns}id") == "ar-4"
    assert entries[3].find(f"{ns}coverArt") is None
    assert entries[4].findtext(f"{ns}id") == "ar-5"
    assert entries[4].findtext(f"{ns}coverArt") == "ar-5"


def test_legacy_artist_xml_handles_existing_wrapper_and_replaces_duplicate() -> None:
    body = (
        b"<subsonic-response>"
        b"<artistInfo><biography>Old</biography></artistInfo>"
        b"<artistInfo2>"
        b'<similarArtist id="subsonic_upstream:artist:ar-2" coverArt="ar-2"/>'
        b"<similarArtist><id>ar-3</id><name>Child</name><coverArt/></similarArtist>"
        b"</artistInfo2></subsonic-response>"
    )
    translated = relay_info.translate_legacy_artist_info_response("xml", body)
    assert translated is not None
    root = ET.fromstring(translated)  # noqa: S314 - test parses server XML
    assert len(root.findall("artistInfo")) == 1
    assert root.find("artistInfo2") is None
    entries = root.findall("artistInfo/similarArtist")
    assert entries[0].get("id") == "ar-2"
    assert entries[1].findtext("id") == "ar-3"
    assert entries[1].find("coverArt") is None


@pytest.mark.parametrize(
    "body",
    [
        b"not xml",
        b"<other/>",
        b"<subsonic-response><status>ok</status></subsonic-response>",
        b"<subsonic-response><artistInfo>"
        b'<similarArtist id="ar-2" coverArt="ar-2"/>'
        b"</artistInfo></subsonic-response>",
    ],
)
def test_legacy_artist_xml_returns_none_when_unchanged_or_unparseable(
    body: bytes,
) -> None:
    assert relay_info.translate_legacy_artist_info_response("xml", body) is None


def test_legacy_album_json_renames_album_info2_and_preserves_fields() -> None:
    body = json.dumps(
        {
            "subsonic-response": {
                "status": "ok",
                "albumInfo2": {
                    "notes": "Notes",
                    "musicBrainzId": "mb-album",
                    "lastFmUrl": "https://last.fm/album",
                    "smallImageUrl": "http://img/s",
                },
            }
        }
    ).encode("utf-8")
    translated = relay_info.translate_legacy_album_info_response("json", body)
    assert translated is not None
    envelope = json.loads(translated)["subsonic-response"]
    assert "albumInfo2" not in envelope
    assert envelope["albumInfo"] == {
        "notes": "Notes",
        "musicBrainzId": "mb-album",
        "lastFmUrl": "https://last.fm/album",
        "smallImageUrl": "http://img/s",
    }


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"[]",
        b'{"subsonic-response": []}',
        b'{"subsonic-response": {"status": "ok"}}',
        b'{"subsonic-response": {"status": "ok", "albumInfo": {"notes": "N"}}}',
    ],
)
def test_legacy_album_json_returns_none_when_unchanged_or_unparseable(
    body: bytes,
) -> None:
    assert relay_info.translate_legacy_album_info_response("json", body) is None


def test_legacy_album_xml_renames_album_info2() -> None:
    body = (
        b'<subsonic-response xmlns="http://subsonic.org/restapi">'
        b"<albumInfo2><notes>Notes</notes>"
        b"<smallImageUrl>http://img/s</smallImageUrl></albumInfo2>"
        b"</subsonic-response>"
    )
    translated = relay_info.translate_legacy_album_info_response("xml", body)
    assert translated is not None
    assert b'xmlns="http://subsonic.org/restapi"' in translated
    root = ET.fromstring(translated)  # noqa: S314 - test parses server XML
    ns = "{http://subsonic.org/restapi}"
    assert root.find(f"{ns}albumInfo2") is None
    assert root.findtext(f"{ns}albumInfo/{ns}notes") == "Notes"
    assert root.findtext(f"{ns}albumInfo/{ns}smallImageUrl") == "http://img/s"


@pytest.mark.parametrize(
    "body",
    [
        b"not xml",
        b"<other/>",
        b"<subsonic-response><albumInfo><notes>N</notes></albumInfo></subsonic-response>",
    ],
)
def test_legacy_album_xml_returns_none_when_unchanged_or_unparseable(
    body: bytes,
) -> None:
    assert relay_info.translate_legacy_album_info_response("xml", body) is None


def test_translate_info_response_dispatch_and_unknown_kind() -> None:
    body = json.dumps(ARTIST_INFO_ENVELOPE).encode("utf-8")
    assert relay_info.translate_info_response("getArtistInfo2", "json", body)
    assert relay_info.translate_info_response("getArtistInfo", "json", body)
    assert relay_info.translate_info_response("getSong", "json", body) is None
    assert relay_info.translate_legacy_artist_info_response("text", b"whatever") is None
    assert relay_info.translate_legacy_album_info_response("text", b"whatever") is None


async def test_relay_legacy_get_artist_info_json_uses_info2_upstream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _Stub(json.dumps(ARTIST_INFO_ENVELOPE).encode("utf-8"))
    _patch(monkeypatch, state)

    response = await relay_module.relay(
        _request("getArtistInfo", "id=subsonic_upstream%3Aartist%3Aar-1&f=json"),
        "getArtistInfo",
    )

    assert isinstance(response, Response)
    assert state.requests[0].url.path == "/rest/getArtistInfo2"
    assert state.requests[0].url.params["id"] == "ar-1"
    envelope = json.loads(await _body(response))["subsonic-response"]
    assert envelope["type"] == "subshim"
    assert envelope["serverVersion"] == subshim.__version__
    assert "artistInfo2" not in envelope
    info = envelope["artistInfo"]
    assert info["biography"] == "Bio"
    assert [entry["id"] for entry in info["similarArtist"]] == [
        "ar-2",
        "-1",
        "ar-3",
        "",
    ]
    assert info["similarArtist"][0]["coverArt"] == "ar-2"
    assert info["similarArtist"][1] == {"id": "-1", "name": "Unknown"}


async def test_relay_legacy_get_artist_info_xml_uses_info2_upstream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _Stub(XML_ARTIST_INFO, headers={"content-type": "application/xml"})
    _patch(monkeypatch, state)

    response = await relay_module.relay(
        _request(
            "getArtistInfo.view",
            "id=subsonic_upstream%3Aartist%3Aar-1&f=xml",
        ),
        "getArtistInfo.view",
    )

    assert isinstance(response, Response)
    assert state.requests[0].url.path == "/rest/getArtistInfo2.view"
    assert state.requests[0].url.params["id"] == "ar-1"
    root = ET.fromstring(await _body(response))  # noqa: S314 - test parses server XML
    ns = "{http://subsonic.org/restapi}"
    assert root.get("type") == "subshim"
    assert root.get("serverVersion") == subshim.__version__
    assert root.find(f"{ns}artistInfo2") is None
    assert root.findtext(f"{ns}artistInfo/{ns}biography") == "Bio"
    entries = root.findall(f"{ns}artistInfo/{ns}similarArtist")
    assert entries[0].get("id") == "ar-2"
    assert entries[2].get("id") == "ar-3"


async def test_relay_legacy_get_album_info_json_uses_info2_upstream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = json.dumps(
        {
            "subsonic-response": {
                "status": "ok",
                "version": "1.16.1",
                "type": "navidrome",
                "serverVersion": "0.65.0",
                "albumInfo": {
                    "notes": "Notes",
                    "musicBrainzId": "mb-album",
                    "lastFmUrl": "https://last.fm/album",
                    "smallImageUrl": "http://img/s",
                    "mediumImageUrl": "http://img/m",
                    "largeImageUrl": "http://img/l",
                },
            }
        }
    ).encode("utf-8")
    state = _Stub(payload)
    _patch(monkeypatch, state)

    response = await relay_module.relay(
        _request("getAlbumInfo", "id=subsonic_upstream%3Aalbum%3Aal-1&f=json"),
        "getAlbumInfo",
    )

    assert isinstance(response, Response)
    assert state.requests[0].url.path == "/rest/getAlbumInfo2"
    assert state.requests[0].url.params["id"] == "al-1"
    envelope = json.loads(await _body(response))["subsonic-response"]
    assert envelope["type"] == "subshim"
    assert envelope["serverVersion"] == subshim.__version__
    assert envelope["albumInfo"] == {
        "notes": "Notes",
        "musicBrainzId": "mb-album",
        "lastFmUrl": "https://last.fm/album",
        "smallImageUrl": "http://img/s",
        "mediumImageUrl": "http://img/m",
        "largeImageUrl": "http://img/l",
    }


@pytest.mark.parametrize(
    ("endpoint", "canonical_id", "upstream_id", "upstream_path"),
    [
        (
            "getArtistInfo",
            "subsonic_upstream:artist:missing",
            "missing",
            "getArtistInfo2",
        ),
        (
            "getAlbumInfo",
            "subsonic_upstream:album:missing",
            "missing",
            "getAlbumInfo2",
        ),
    ],
)
async def test_relay_legacy_info_unknown_id_keeps_code_70(
    monkeypatch: pytest.MonkeyPatch,
    endpoint: str,
    canonical_id: str,
    upstream_id: str,
    upstream_path: str,
) -> None:
    body = (
        b'{"subsonic-response":{"status":"failed","version":"1.16.1",'
        b'"type":"subshim","serverVersion":"'
        + subshim.__version__.encode()
        + b'","error":{"code":70,"message":"data not found"}}}'
    )
    state = _Stub(body)
    _patch(monkeypatch, state)

    response = await relay_module.relay(
        _request(endpoint, f"id={canonical_id}"),
        endpoint,
    )

    assert state.requests[0].url.path == f"/rest/{upstream_path}"
    assert state.requests[0].url.params["id"] == upstream_id
    assert response.status_code == 200
    response_body = await _body(response)
    assert response_body == body
    envelope = json.loads(response_body)["subsonic-response"]
    assert envelope["status"] == "failed"
    assert envelope["error"]["code"] == 70
