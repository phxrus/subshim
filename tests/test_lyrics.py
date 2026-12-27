"""Tests for getLyricsBySongId / getLyrics (LRCLIB, epic 2.8)."""

from __future__ import annotations

from collections.abc import Callable
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace
from typing import Any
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
    LyricsService,
    parse_lrc,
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


def _install_legacy_lrclib(monkeypatch: pytest.MonkeyPatch, handler: Handler) -> None:
    import subshim.api.routes as routes_module

    library = MagicMock()
    library.find_track_by_artist_title = AsyncMock(return_value=None)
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


def test_legacy_get_lyrics_miss_returns_empty_value_object(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_legacy_lrclib(monkeypatch, _handler({"message": "not found"}, status=404))

    response = client.get("/rest/getLyrics?artist=Test+Artist&title=Test+Track")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    assert data["lyrics"] == {"artist": "", "title": "", "value": ""}

    xml_response = client.get(
        "/rest/getLyrics?artist=Test+Artist&title=Test+Track&f=xml"
    )
    assert xml_response.status_code == 200
    root = ET.fromstring(xml_response.content)  # noqa: S314 - server-generated XML
    lyrics = root.find("lyrics")
    assert lyrics is not None
    assert lyrics.attrib == {"artist": "", "title": ""}
    assert lyrics.text is None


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
    body = data["subsonic-response"]
    assert body["status"] == "failed"
    assert body["error"] == {"code": 0, "message": "Internal server error"}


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


# --- LrclibClient configuration and transport behaviour ---


def _install_lyrics_settings(
    monkeypatch: pytest.MonkeyPatch, lyrics: LyricsConfig
) -> None:
    import subshim.core.config as config_module

    monkeypatch.setattr(config_module, "settings", SimpleNamespace(lyrics=lyrics))


def _track() -> Track:
    return Track(
        id="m:1", provider="m", title="T", artist="A", album="B", duration_seconds=1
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
    assert seen[0].url.params["artist_name"] == "A"
    assert seen[0].url.params["track_name"] == "T"
    assert seen[0].url.params["album_name"] == "B"
    assert seen[0].url.params["duration"] == "1"


def _invalid_json(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200, content=b"not json", headers={"content-type": "application/json"}
    )


@pytest.mark.parametrize(
    ("handler", "expected_event"),
    [
        (_handler({}, 404), None),
        (_handler({}, 503), "lrclib_bad_status"),
        (_timeout, "lrclib_request_failed"),
        (_invalid_json, "lrclib_invalid_json"),
    ],
)
async def test_lrclib_client_errors_return_none_and_log(
    handler: Handler, expected_event: str | None
) -> None:
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url=BASE_URL
    ) as http:
        with capture_logs() as events:
            result = await LrclibClient(http).fetch(_track())

    assert result is None
    names = [event["event"] for event in events]
    if expected_event is None:
        assert names == []
    else:
        assert expected_event in names


# --- LrclibClient keep-alive and path constraints ---


def _client_from_settings(
    monkeypatch: pytest.MonkeyPatch, lyrics: LyricsConfig
) -> LrclibClient:
    import subshim.core.config as config_module

    monkeypatch.setattr(config_module, "settings", SimpleNamespace(lyrics=lyrics))
    return LrclibClient.create_default()


async def test_create_default_disables_keep_alive_and_keeps_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lyrics = LyricsConfig(base_url="https://lrclib.net/api", timeout_seconds=2.5)
    client = _client_from_settings(monkeypatch, lyrics)
    try:
        http = client._client
        transport: Any = http._transport
        pool = transport._pool
        assert pool._max_keepalive_connections == 0
        assert http.timeout.as_dict()["read"] == 2.5
    finally:
        await client.aclose()


async def test_adapter_only_issues_api_get(monkeypatch: pytest.MonkeyPatch) -> None:
    """The adapter must never call /api/search — only /api/get."""

    seen_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        return httpx.Response(200, json={"plainLyrics": "Hello"})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="https://lyr.example/api"
    ) as http:
        client = LrclibClient(http)
        payload = await client.fetch(_track())

    assert payload == {"plainLyrics": "Hello"}
    assert seen_paths == ["/api/get"]


def test_adapter_source_uses_get_only() -> None:
    """Static audit: the adapter code references only /api/get, never /api/search."""
    source = (
        Path(__file__).resolve().parent.parent
        / "src"
        / "subshim"
        / "adapters"
        / "lrclib.py"
    )
    text = source.read_text(encoding="utf-8")
    assert "/get" in text
    assert "/search" not in text


# --- Sidecar lyrics (getLyricsBySongId) ---


def test_lyrics_from_sidecar_in_downloads_dir(
    client: TestClient,
    sample_track: Track,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Sidecar next to a downloads-dir track is parsed as synced lines; no network."""
    import subshim.core.config as config_module

    downloads_dir = tmp_path / "downloads"
    track_dir = downloads_dir / "Artist" / "Album"
    track_dir.mkdir(parents=True)
    sidecar = track_dir / (Path(sample_track.local_path).name.replace(".flac", ".lrc"))  # type: ignore[arg-type]
    sidecar.write_text("[00:12.50]Chorus\n[00:20.00]Triple\n", encoding="utf-8")

    track = sample_track.model_copy(
        update={
            "local_path": str(
                Path("Artist/Album") / Path(sample_track.local_path).name  # type: ignore[arg-type]
            )
        }
    )
    settings = config_module.Settings(
        upstreams=[{"name": "test", "type": "local", "default": True}],  # type: ignore[list-item]
        clients=[{"username": "u", "password": "p"}],  # type: ignore[list-item]
        storage={"sqlite_path": str(tmp_path / "library.db")},  # type: ignore[arg-type]
        download={"downloads_dir": str(downloads_dir), "enabled": False},  # type: ignore[arg-type]
    )
    monkeypatch.setattr(config_module, "settings", settings)
    _install(monkeypatch, _handler(SYNCED), track)
    response = client.get("/rest/getLyricsBySongId?id=mock:123")

    assert response.status_code == 200
    lyrics = response.json()["subsonic-response"]["lyricsList"]["structuredLyrics"][0]
    assert lyrics["synced"] is True
    assert lyrics["line"] == [
        {"value": "Chorus", "start": 12500},
        {"value": "Triple", "start": 20000},
    ]


def _write_sidecar(base_dir: str, local_path: str, text: str) -> None:
    p = Path(base_dir) / Path(local_path).with_suffix(".lrc")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def test_lyrics_sidecar_persisted_dir(
    client: TestClient,
    sample_track: Track,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Sidecar next to a persisted-dir track is served (persisted checked first)."""
    import subshim.core.config as config_module

    persisted_dir = tmp_path / "persisted"
    _write_sidecar(str(persisted_dir), sample_track.local_path, "[00:05.00]Persisted\n")  # type: ignore[arg-type]

    settings = config_module.Settings(
        upstreams=[{"name": "test", "type": "local", "default": True}],  # type: ignore[list-item]
        clients=[{"username": "u", "password": "p"}],  # type: ignore[list-item]
        storage={"sqlite_path": str(tmp_path / "library.db")},  # type: ignore[arg-type]
        download={"persisted_dir": str(persisted_dir), "enabled": False},  # type: ignore[arg-type]
    )
    monkeypatch.setattr(config_module, "settings", settings)
    _install(monkeypatch, _handler(SYNCED), sample_track)
    response = client.get("/rest/getLyricsBySongId?id=mock:123")

    assert response.status_code == 200
    lyrics = response.json()["subsonic-response"]["lyricsList"]["structuredLyrics"][0]
    assert lyrics["synced"] is True
    assert lyrics["line"] == [{"value": "Persisted", "start": 5000}]


def test_lyrics_sidecar_plain_fallback(
    client: TestClient,
    sample_track: Track,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Sidecar with no stamped lines falls back to plain per-line text."""
    import subshim.core.config as config_module

    downloads_dir = tmp_path / "downloads"
    _write_sidecar(
        str(downloads_dir),
        sample_track.local_path,  # type: ignore[arg-type]
        "Just a plain line\nAnother plain line\n",
    )

    settings = config_module.Settings(
        upstreams=[{"name": "test", "type": "local", "default": True}],  # type: ignore[list-item]
        clients=[{"username": "u", "password": "p"}],  # type: ignore[list-item]
        storage={"sqlite_path": str(tmp_path / "library.db")},  # type: ignore[arg-type]
        download={"downloads_dir": str(downloads_dir), "enabled": False},  # type: ignore[arg-type]
    )
    monkeypatch.setattr(config_module, "settings", settings)
    _install(monkeypatch, _handler(SYNCED), sample_track)
    response = client.get("/rest/getLyricsBySongId?id=mock:123")

    assert response.status_code == 200
    lyrics = response.json()["subsonic-response"]["lyricsList"]["structuredLyrics"][0]
    assert lyrics["synced"] is False
    assert lyrics["line"] == [
        {"value": "Just a plain line"},
        {"value": "Another plain line"},
    ]


def test_lyrics_no_sidecar_falls_back_to_service(
    client: TestClient, sample_track: Track, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No sidecar → LRCLIB service fetch (existing behavior)."""
    _install(monkeypatch, _handler(SYNCED), sample_track)
    response = client.get("/rest/getLyricsBySongId?id=mock:123")

    assert response.status_code == 200
    lyrics = response.json()["subsonic-response"]["lyricsList"]["structuredLyrics"][0]
    assert lyrics["synced"] is True


def test_legacy_get_lyrics_sidecar_in_library(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Legacy getLyrics: library track with .lrc sidecar returns its lyrics."""
    import asyncio

    import subshim.api.routes as routes_module
    import subshim.core.config as config_module
    from subshim.core.provider import ProviderRegistry
    from subshim.core.storage import TrackMapping
    from subshim.services.library import LibraryService

    downloads_dir = tmp_path / "downloads"
    _write_sidecar(
        str(downloads_dir),
        "Artist/Album/01 - Track.flac",
        "[00:10.00]Legacy line\n",
    )

    settings = config_module.Settings(
        upstreams=[{"name": "test", "type": "local", "default": True}],  # type: ignore[list-item]
        clients=[{"username": "u", "password": "p"}],  # type: ignore[list-item]
        storage={"sqlite_path": str(tmp_path / "library.db")},  # type: ignore[arg-type]
        download={"downloads_dir": str(downloads_dir), "enabled": False},  # type: ignore[arg-type]
    )
    monkeypatch.setattr(config_module, "settings", settings)

    from subshim.storage.sqlite import SQLiteTrackIndex

    index = SQLiteTrackIndex(str(tmp_path / "library.db"))
    asyncio.run(index.initialize())
    try:
        asyncio.run(
            index.upsert(
                TrackMapping(
                    provider="mock",
                    external_id="1",
                    local_path="Artist/Album/01 - Track.flac",
                    title="Track",
                    artist="Artist",
                    downloaded_at="2026-01-01T00:00:00Z",
                )
            )
        )

        library = LibraryService(ProviderRegistry(), index)
        monkeypatch.setattr(routes_module, "get_library", lambda: library)

        response = client.get("/rest/getLyrics?artist=Artist&title=Track")

        assert response.status_code == 200
        data = response.json()["subsonic-response"]
        assert data["lyrics"]["artist"] == "Artist"
        assert data["lyrics"]["title"] == "Track"
        assert data["lyrics"]["value"] == "Legacy line"

        xml_response = client.get("/rest/getLyrics?artist=Artist&title=Track&f=xml")
        assert xml_response.status_code == 200
        root = ET.fromstring(xml_response.content)  # noqa: S314 - server-generated XML
        lyrics = root.find("lyrics")
        assert lyrics is not None
        assert lyrics.attrib == {"artist": "Artist", "title": "Track"}
        assert lyrics.text == "Legacy line"

        _write_sidecar(
            str(downloads_dir),
            "Artist/Album/01 - Track.flac",
            "Plain line\nSecond plain line\n",
        )
        plain_response = client.get("/rest/getLyrics?artist=Artist&title=Track")
        assert plain_response.status_code == 200
        plain_data = plain_response.json()["subsonic-response"]
        assert plain_data["lyrics"]["value"] == "Plain line\nSecond plain line"
    finally:
        asyncio.run(index.close())


def test_legacy_get_lyrics_not_in_library_calls_lrclib(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Legacy getLyrics: not in library → lrclib /get called with artist/title."""
    import subshim.api.routes as routes_module
    from subshim.services.lyrics import LyricsService

    seen: list[dict[str, str]] = []

    class _Fetcher:
        async def fetch(self, track: Track) -> None:
            seen.append({"artist": track.artist, "title": track.title})

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(
        routes_module,
        "get_lyrics_service",
        lambda: LyricsService(_Fetcher()),
    )
    library = MagicMock()
    library.find_track_by_artist_title = AsyncMock(return_value=None)
    monkeypatch.setattr(routes_module, "get_library", lambda: library)

    response = client.get("/rest/getLyrics?artist=Unknown+Artist&title=Unknown+Track")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["lyrics"] == {"artist": "", "title": "", "value": ""}
    assert seen == [{"artist": "Unknown Artist", "title": "Unknown Track"}]


@pytest.mark.parametrize(
    ("payload", "expected_value"),
    [
        (
            {
                "syncedLyrics": "[00:01.00]First line\n[00:02.50]Second line\n",
                "plainLyrics": None,
                "artistName": "LRCLIB Artist",
            },
            "First line\nSecond line",
        ),
        (
            {
                "syncedLyrics": None,
                "plainLyrics": "Plain line\nAnother plain line\n",
                "artistName": "LRCLIB Artist",
            },
            "Plain line\nAnother plain line",
        ),
        (
            {
                "syncedLyrics": "[00:01.00]First line\n[00:02.50]Second line\n",
                "plainLyrics": "Plain line\nAnother plain line\n",
                "artistName": "LRCLIB Artist",
            },
            "First line\nSecond line",
        ),
    ],
)
def test_legacy_get_lyrics_lrclib_hit_json(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    payload: dict[str, object],
    expected_value: str,
) -> None:
    _install_legacy_lrclib(monkeypatch, _handler(payload))

    response = client.get("/rest/getLyrics?artist=Req+Artist&title=Req+Track")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    assert data["lyrics"] == {
        "artist": "Req Artist",
        "title": "Req Track",
        "value": expected_value,
    }


def test_legacy_get_lyrics_lrclib_hit_xml_escapes_text_and_attributes(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = {
        "syncedLyrics": None,
        "plainLyrics": 'Line <1> & "two"\nSecond line\n',
        "artistName": "LRCLIB Artist",
    }
    _install_legacy_lrclib(monkeypatch, _handler(payload))

    response = client.get(
        "/rest/getLyrics",
        params={
            "artist": 'Artist & <One> "A"',
            "title": "Track <Two> & 'B'",
            "f": "xml",
        },
    )

    assert response.status_code == 200
    raw = response.content.decode("utf-8")
    assert "&amp;" in raw
    assert "&lt;" in raw
    assert "&gt;" in raw
    assert "&quot;" in raw
    root = ET.fromstring(response.content)  # noqa: S314 - server-generated XML
    lyrics = root.find("lyrics")
    assert lyrics is not None
    assert lyrics.attrib == {
        "artist": 'Artist & <One> "A"',
        "title": "Track <Two> & 'B'",
    }
    assert lyrics.text == 'Line <1> & "two"\nSecond line'


# --- Serialization: openSubsonic flag ---


def test_response_base_includes_open_subsonic_true(client: TestClient) -> None:
    """Every /rest response carries openSubsonic: true."""
    response = client.get("/rest/ping")
    assert response.status_code == 200
    env = response.json()["subsonic-response"]
    assert env["openSubsonic"] is True

    response = client.get("/rest/getOpenSubsonicExtensions")
    env = response.json()["subsonic-response"]
    assert env["openSubsonic"] is True
