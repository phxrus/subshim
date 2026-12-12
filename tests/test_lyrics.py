"""Tests for getLyricsBySongId / getLyrics (LRCLIB, epic 2.8)."""

from __future__ import annotations

from collections.abc import Callable
from unittest.mock import AsyncMock, MagicMock
from xml.etree import ElementTree as ET

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from subshim.api.main import get_app
from subshim.core.models import Track
from subshim.services.lyrics import LRCLIB_BASE_URL, LyricsService

Handler = Callable[[httpx.Request], httpx.Response]
SYNCED = {
    "syncedLyrics": "[00:12.50]First line\n[01:05.00]Second line\n[ar:Test Artist]",
}
UNSYNCED = {"plainLyrics": "First line\nSecond line\n", "syncedLyrics": None}


@pytest.fixture
def app() -> FastAPI:
    import subshim.api.main as main_module

    main_module._provider_registry = None
    main_module._storage = None
    main_module._library_service = None
    main_module._stream_service = None
    app = get_app()
    from subshim.api.auth import get_current_client

    app.dependency_overrides[get_current_client] = lambda: "testuser"
    return app


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


def _handler(payload: object, status: int = 200) -> Handler:
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/get")
        return httpx.Response(status, json=payload)

    return handle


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
            httpx.AsyncClient(
                transport=httpx.MockTransport(handler), base_url=LRCLIB_BASE_URL
            )
        ),
    )


def test_synced_fixture_returns_start_values(
    client: TestClient, sample_track: Track, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=SYNCED)

    _install(monkeypatch, handle, sample_track)
    response = client.get("/rest/getLyricsBySongId?id=mock:123")

    assert response.status_code == 200
    lyrics = response.json()["subsonic-response"]["lyricsList"]["structuredLyrics"][0]
    assert lyrics["displayArtist"] == "Test Artist"
    assert lyrics["displayTitle"] == "Test Track"
    assert lyrics["lang"] == ""
    assert lyrics["synced"] is True
    assert lyrics["line"] == [
        {"value": "First line", "start": 12500},
        {"value": "Second line", "start": 65000},
    ]
    params = seen[0].url.params
    assert (params["artist_name"], params["track_name"]) == (
        "Test Artist",
        "Test Track",
    )
    assert (params["album_name"], params["duration"]) == ("Test Album", "180")


def test_unsynced_fixture_has_no_start(
    client: TestClient, sample_track: Track, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(monkeypatch, _handler(UNSYNCED), sample_track)
    response = client.get("/rest/getLyricsBySongId?id=mock:123")

    lyrics = response.json()["subsonic-response"]["lyricsList"]["structuredLyrics"][0]
    assert lyrics["synced"] is False
    assert lyrics["line"] == [{"value": "First line"}, {"value": "Second line"}]
    assert all("start" not in line for line in lyrics["line"])


@pytest.mark.parametrize(
    "handler",
    [
        _handler({"message": "not found"}, status=404),
        _handler({"message": "boom"}, status=500),
        lambda request: (_ for _ in ()).throw(httpx.ReadTimeout("timeout")),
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


def test_xml_output_is_parsed(
    client: TestClient, sample_track: Track, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(monkeypatch, _handler(SYNCED), sample_track)
    response = client.get("/rest/getLyricsBySongId?id=mock:123&f=xml")

    assert response.status_code == 200
    root = ET.fromstring(response.content)  # noqa: S314 - server-generated XML
    assert root.tag == "subsonic-response"
    # render_response's generic dict->XML helper wraps nested lists once more.
    lyrics = root.find("lyricsList/structuredLyrics/structuredLyrics")
    assert lyrics is not None
    assert lyrics.findtext("displayArtist") == "Test Artist"
    assert lyrics.findtext("displayTitle") == "Test Track"
    assert (lyrics.findtext("synced") or "").lower() == "true"
    lines = lyrics.findall("line/line")
    assert [line.findtext("value") for line in lines] == [
        "First line",
        "Second line",
    ]
    assert [line.findtext("start") for line in lines] == ["12500", "65000"]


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
