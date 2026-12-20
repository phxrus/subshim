"""Tests for getLyricsBySongId / getLyrics (LRCLIB, epic 2.8)."""

from __future__ import annotations

from collections.abc import Callable
from importlib.metadata import version
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from xml.etree import ElementTree as ET

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from structlog.testing import capture_logs

from subshim.adapters.lrclib import LrclibClient
from subshim.api.deps import _dict_to_xml
from subshim.core.config import LyricsConfig
from subshim.core.models import Track
from subshim.core.provider import ProviderRegistry
from subshim.core.storage import TrackIndex
from subshim.services.library import LibraryService
from subshim.services.lyrics import (
    LyricsResult,
    LyricsService,
    ParsedLine,
    escape_au_tag,
    lyrics_plain_text,
    parse_lrc,
    render_lrc,
)

Handler = Callable[[httpx.Request], httpx.Response]
BASE_URL = "https://lrclib.net/api"
SYNCED = {
    "syncedLyrics": (
        "[00:12.50][01:05.67]Chorus\n"
        "[00:20.00][00:21.00][00:22.00]Triple\n"
        "[00:30.00]Trailing [ar:Test Artist]\n"
    )
}
UNSYNCED = {"plainLyrics": "First line\nSecond line\n", "syncedLyrics": None}


def _handler(payload: object, status: int = 200) -> Handler:
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/get")
        return httpx.Response(status, json=payload)

    return handle


def _timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("timeout")


def _install(
    monkeypatch: pytest.MonkeyPatch, handler: Handler, track: Track | None
) -> None:
    import subshim.api.routes as routes_module

    library = MagicMock()
    library.get_track = AsyncMock(return_value=track)
    monkeypatch.setattr(routes_module, "get_library", lambda: library)
    monkeypatch.setattr(
        routes_module,
        "get_lyrics_service",
        lambda: LyricsService(
            LrclibClient(
                httpx.AsyncClient(
                    transport=httpx.MockTransport(handler), base_url=BASE_URL
                )
            )
        ),
    )


def test_synced_parsing_uses_millisecond_starts(
    client: TestClient, sample_track: Track, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(monkeypatch, _handler(SYNCED), sample_track)
    response = client.get("/rest/getLyricsBySongId?id=mock:123")

    assert response.status_code == 200
    lyrics = response.json()["subsonic-response"]["lyricsList"]["structuredLyrics"][0]
    assert lyrics["synced"] is True
    assert lyrics["line"] == [
        {"value": "Chorus", "start": 12500},
        {"value": "Triple", "start": 20000},
        {"value": "Triple", "start": 21000},
        {"value": "Triple", "start": 22000},
        {"value": "Trailing", "start": 30000},
        {"value": "Chorus", "start": 65670},
    ]


def test_parse_lrc_mid_line_metadata_leaves_single_space() -> None:
    lines = parse_lrc(
        "[00:10.00]Hello [ar:Test Artist] world\n[00:20.00]A [ar:X][ti:Y] B"
    )

    assert [(line.value, line.start) for line in lines] == [
        ("Hello world", 10000),
        ("A B", 20000),
    ]


def test_json_includes_display_fields(
    client: TestClient, sample_track: Track, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(monkeypatch, _handler(SYNCED), sample_track)
    response = client.get("/rest/getLyricsBySongId?id=mock:123")

    assert response.status_code == 200
    lyrics = response.json()["subsonic-response"]["lyricsList"]["structuredLyrics"][0]
    assert lyrics["synced"] is True
    assert lyrics["displayArtist"] == "Test Artist"
    assert lyrics["displayTitle"] == "Test Track"
    assert lyrics["lang"] == ""
    assert lyrics["line"] == [
        {"value": "Chorus", "start": 12500},
        {"value": "Triple", "start": 20000},
        {"value": "Triple", "start": 21000},
        {"value": "Triple", "start": 22000},
        {"value": "Trailing", "start": 30000},
        {"value": "Chorus", "start": 65670},
    ]


def test_unsynced_has_no_start(
    client: TestClient, sample_track: Track, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(monkeypatch, _handler(UNSYNCED), sample_track)
    response = client.get("/rest/getLyricsBySongId?id=mock:123")

    lyrics = response.json()["subsonic-response"]["lyricsList"]["structuredLyrics"][0]
    assert lyrics["synced"] is False
    assert lyrics["displayArtist"] == "Test Artist"
    assert lyrics["displayTitle"] == "Test Track"
    assert lyrics["lang"] == ""
    assert lyrics["line"] == [{"value": "First line"}, {"value": "Second line"}]


def test_whitespace_only_lyrics_produce_empty_result(
    client: TestClient, sample_track: Track, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = {"syncedLyrics": "   \n   \t\n", "plainLyrics": None}
    _install(monkeypatch, _handler(payload), sample_track)
    response = client.get("/rest/getLyricsBySongId?id=mock:123")

    assert response.status_code == 200
    assert response.json()["subsonic-response"]["lyricsList"] == {}


@pytest.mark.parametrize(
    "handler",
    [
        _handler({"message": "not found"}, status=404),
        _handler({"message": "boom"}, status=500),
        _timeout,
    ],
)
def test_lrclib_failure_returns_empty_list(
    client: TestClient,
    sample_track: Track,
    monkeypatch: pytest.MonkeyPatch,
    handler: Handler,
) -> None:
    _install(monkeypatch, handler, sample_track)
    response = client.get("/rest/getLyricsBySongId?id=mock:123")

    assert response.status_code == 200
    assert response.json()["subsonic-response"]["lyricsList"] == {}


def test_xml_has_single_wrapped_elements(
    client: TestClient, sample_track: Track, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(monkeypatch, _handler(SYNCED), sample_track)
    response = client.get("/rest/getLyricsBySongId?id=mock:123&f=xml")

    assert response.status_code == 200
    root = ET.fromstring(response.content)  # noqa: S314 - server-generated XML
    assert root.find("lyricsList/structuredLyrics/structuredLyrics") is None
    structured = root.findall("lyricsList/structuredLyrics")
    assert len(structured) == 1
    assert structured[0].findtext("displayArtist") == "Test Artist"
    assert structured[0].findtext("displayTitle") == "Test Track"
    assert structured[0].findtext("synced") == "true"
    lines = structured[0].findall("line")
    assert [line.findtext("value") for line in lines] == [
        "Chorus",
        "Triple",
        "Triple",
        "Triple",
        "Trailing",
        "Chorus",
    ]
    assert [line.findtext("start") for line in lines] == [
        "12500",
        "20000",
        "21000",
        "22000",
        "30000",
        "65670",
    ]


def test_legacy_get_lyrics_returns_empty_element(client: TestClient) -> None:
    response = client.get("/rest/getLyrics?artist=Test+Artist&title=Test+Track")

    assert response.status_code == 200
    assert response.json()["subsonic-response"]["lyrics"] == {}


def test_unknown_song_id_returns_not_found(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(monkeypatch, _handler(SYNCED), None)
    response = client.get("/rest/getLyricsBySongId?id=does-not-exist")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "failed"
    assert data["error"]["code"] == 70


async def test_get_track_unknown_provider_raises_value_error(
    provider_registry: ProviderRegistry, api_storage: TrackIndex
) -> None:
    """A ``provider:id`` whose provider is not registered fails loudly."""
    library = LibraryService(provider_registry, api_storage)

    with pytest.raises(ValueError, match="Provider not found: nosuch"):
        await library.get_track("nosuch:123")


def test_unknown_provider_prefix_returns_subsonic_500(
    app: FastAPI,
    provider_registry: ProviderRegistry,
    api_storage: TrackIndex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The global handler turns that ValueError into a Subsonic 500 envelope."""
    import subshim.api.routes as routes_module

    library = LibraryService(provider_registry, api_storage)
    monkeypatch.setattr(routes_module, "get_library", lambda: library)
    client = TestClient(app, raise_server_exceptions=False)

    response = client.get("/rest/getLyricsBySongId?id=nosuch:123")

    assert response.status_code == 500
    data = response.json()
    assert data["status"] == "failed"
    assert data["error"] == {"code": 0, "message": "Internal server error"}


def test_lyrics_artist_name_non_string_falls_back_to_none(
    client: TestClient, sample_track: Track, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = {
        "syncedLyrics": "[00:12.50]Chorus",
        "plainLyrics": None,
        "artistName": 123,
    }
    _install(monkeypatch, _handler(payload), sample_track)
    response = client.get("/rest/getLyricsBySongId?id=mock:123")

    assert response.status_code == 200
    lyrics = response.json()["subsonic-response"]["lyricsList"]["structuredLyrics"][0]
    assert lyrics["synced"]
    assert "displayArtist" not in lyrics


def test_transport_programming_error_propagates(
    client: TestClient, sample_track: Track, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An AttributeError in the adapter is a bug, not an empty lyrics result."""

    def broken(request: httpx.Request) -> httpx.Response:
        raise AttributeError("bug inside the adapter")

    _install(monkeypatch, broken, sample_track)
    with pytest.raises(AttributeError, match="bug inside the adapter"):
        client.get("/rest/getLyricsBySongId?id=mock:123")


def test_xml_renders_booleans_lowercase_and_attributes() -> None:
    root = ET.Element("song")
    _dict_to_xml(
        root, {"@id": "42", "isDir": True, "downloadable": False, "title": "Hello"}
    )

    assert root.attrib == {"id": "42"}
    assert root.findtext("isDir") == "true"
    assert root.findtext("downloadable") == "false"
    assert root.findtext("title") == "Hello"


# --- Shared LRC renderer and plain-text helper ---


def test_render_lrc_synced_with_artist_is_byte_identical() -> None:
    result = LyricsResult(
        synced=True,
        lines=[ParsedLine(value="Chorus", start=12500), ParsedLine("End", 65670)],
        artist="Test Artist",
        artist_provided=True,
    )

    assert render_lrc(result) == (
        "[au:Test Artist]\n[00:12.50] Chorus\n[01:05.67] End\n"
    )


def test_render_lrc_synced_without_artist() -> None:
    result = LyricsResult(
        synced=True,
        lines=[ParsedLine(value="Chorus", start=12500)],
        artist=None,
    )

    assert render_lrc(result) == "[00:12.50] Chorus\n"


def test_render_lrc_plain_with_artist_keeps_plain_lines() -> None:
    result = LyricsResult(
        synced=False,
        lines=[ParsedLine(value="First line"), ParsedLine(value="Second line")],
        artist="Test Artist",
        artist_provided=True,
    )

    assert render_lrc(result) == "[au:Test Artist]\nFirst line\nSecond line\n"


def test_render_lrc_plain_without_artist() -> None:
    result = LyricsResult(
        synced=False,
        lines=[ParsedLine(value="First line"), ParsedLine(value="Second line")],
        artist=None,
    )

    assert render_lrc(result) == "First line\nSecond line\n"


def test_escape_au_tag_strips_bracket_and_controls() -> None:
    assert escape_au_tag("Te]st\x00\n") == "Test"


def test_lyrics_plain_text_joins_synced_lines_without_trailing_newline() -> None:
    result = LyricsResult(
        synced=True,
        lines=[ParsedLine(value="Chorus", start=12500), ParsedLine("End", 65670)],
        artist="Test Artist",
    )

    assert lyrics_plain_text(result) == "Chorus\nEnd"


def test_lyrics_plain_text_joins_plain_lines() -> None:
    result = LyricsResult(
        synced=False,
        lines=[ParsedLine(value="First line"), ParsedLine(value="Second line")],
    )

    assert lyrics_plain_text(result) == "First line\nSecond line"


def test_lyrics_plain_text_returns_none_for_empty_lines() -> None:
    assert lyrics_plain_text(LyricsResult(synced=False, lines=[])) is None


# --- LrclibClient configuration and transport behaviour ---


def _install_lyrics_settings(
    monkeypatch: pytest.MonkeyPatch, lyrics: LyricsConfig
) -> None:
    import subshim.core.config as config_module

    monkeypatch.setattr(config_module, "settings", SimpleNamespace(lyrics=lyrics))


def _track() -> Track:
    return Track(
        id="mock:1",
        provider="mock",
        title="Title",
        artist="Artist",
        album="Album",
        duration_seconds=123,
    )


async def test_create_default_reads_lyrics_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lyrics = LyricsConfig(
        base_url="https://lyrics.example.com/api",
        timeout_seconds=1.5,
        user_agent="CustomAgent/1.0",
    )
    _install_lyrics_settings(monkeypatch, lyrics)

    client = LrclibClient.create_default()
    try:
        http = client._client
        assert str(http.base_url).rstrip("/") == "https://lyrics.example.com/api"
        assert http.timeout.as_dict() == {
            "connect": 1.5,
            "read": 1.5,
            "write": 1.5,
            "pool": 1.5,
        }
        assert http.headers["User-Agent"] == "CustomAgent/1.0"
    finally:
        await client.aclose()


async def test_create_default_user_agent_uses_package_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_lyrics_settings(monkeypatch, LyricsConfig())

    try:
        expected_version = version("subshim")
    except Exception:  # pragma: no cover - metadata present in test env
        expected_version = "0.0.0"

    client = LrclibClient.create_default()
    try:
        assert client._client.headers["User-Agent"] == (f"Subshim/{expected_version}")
    finally:
        await client.aclose()


async def test_lrclib_client_uses_configured_base_and_query_params() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"plainLyrics": "Hello"})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="https://lyr.example/api"
    ) as http:
        client = LrclibClient(http)
        payload = await client.fetch(_track())

    assert payload == {"plainLyrics": "Hello"}
    assert seen[0].url.path == "/api/get"
    assert seen[0].url.params["artist_name"] == "Artist"
    assert seen[0].url.params["track_name"] == "Title"
    assert seen[0].url.params["album_name"] == "Album"
    assert seen[0].url.params["duration"] == "123"


async def test_lrclib_client_404_returns_none_without_warning() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"message": "not found"})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url=BASE_URL
    ) as http:
        with capture_logs() as events:
            result = await LrclibClient(http).fetch(_track())

    assert result is None
    assert events == []


async def test_lrclib_client_timeout_logs_request_failed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout")

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url=BASE_URL
    ) as http:
        with capture_logs() as events:
            result = await LrclibClient(http).fetch(_track())

    assert result is None
    assert any(event["event"] == "lrclib_request_failed" for event in events)


async def test_lrclib_client_bad_status_logs_status() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"message": "unavailable"})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url=BASE_URL
    ) as http:
        with capture_logs() as events:
            result = await LrclibClient(http).fetch(_track())

    assert result is None
    bad = [event for event in events if event["event"] == "lrclib_bad_status"]
    assert len(bad) == 1
    assert bad[0]["status"] == 503


async def test_lrclib_client_invalid_json_logs_event() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"not json",
            headers={"content-type": "application/json"},
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url=BASE_URL
    ) as http:
        with capture_logs() as events:
            result = await LrclibClient(http).fetch(_track())

    assert result is None
    assert any(event["event"] == "lrclib_invalid_json" for event in events)
