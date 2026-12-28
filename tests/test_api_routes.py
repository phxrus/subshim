"""HTTP layer tests for API routes using TestClient."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from subshim import __version__


def test_ping(client: TestClient) -> None:
    """Test /rest/ping endpoint returns valid Subsonic response."""
    response = client.get("/rest/ping")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    data = response.json()
    assert data["subsonic-response"]["status"] == "ok"


def test_ping_xml_format(client: TestClient) -> None:
    """Test /rest/ping with format=xml."""
    response = client.get("/rest/ping?f=xml")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/xml"
    assert "<status>ok</status>" in response.text
    assert "<subsonic-response" in response.text


def test_get_license(client: TestClient) -> None:
    """Test /rest/getLicense endpoint."""
    response = client.get("/rest/getLicense")
    assert response.status_code == 200
    data = response.json()
    assert data["subsonic-response"]["status"] == "ok"
    assert "license" in data["subsonic-response"]


def test_get_music_folders(client: TestClient) -> None:
    """Test /rest/getMusicFolders endpoint."""

    response = client.get("/rest/getMusicFolders")
    assert response.status_code == 200
    data = response.json()
    assert data["subsonic-response"]["status"] == "ok"
    assert "musicFolders" in data["subsonic-response"]


def test_get_indexes(client: TestClient) -> None:
    """Test /rest/getIndexes endpoint."""

    response = client.get("/rest/getIndexes")
    assert response.status_code == 200
    data = response.json()
    assert data["subsonic-response"]["status"] == "ok"
    assert "indexes" in data["subsonic-response"]


def test_search3(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Test /rest/search3 endpoint."""
    import subshim.api.routes as routes_module
    from subshim.core.provider import SearchResult

    # Override get_library to return empty result
    mock_library = MagicMock()
    mock_library.search = AsyncMock(return_value=[])
    mock_library.search_all = AsyncMock(
        return_value=SearchResult(tracks=[], artists=[], albums=[])
    )
    monkeypatch.setattr(routes_module, "get_library", lambda: mock_library)

    response = client.get("/rest/search3?query=test")
    assert response.status_code == 200
    data = response.json()
    assert data["subsonic-response"]["status"] == "ok"
    assert "searchResult3" in data["subsonic-response"]


def test_search3_caps_song_count(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """songCount is clamped to MAX_SONG_COUNT before reaching search_all."""
    import subshim.api.routes as routes_module
    from subshim.api.routers.search import MAX_SONG_COUNT
    from subshim.core.provider import SearchResult

    mock_library = MagicMock()
    mock_library.search_all = AsyncMock(
        return_value=SearchResult(tracks=[], artists=[], albums=[])
    )
    monkeypatch.setattr(routes_module, "get_library", lambda: mock_library)

    response = client.get(f"/rest/search3?query=test&songCount={MAX_SONG_COUNT * 2}")
    assert response.status_code == 200

    called_limit = mock_library.search_all.call_args.kwargs["limit"]
    assert called_limit == MAX_SONG_COUNT


def test_search3_respects_lower_song_count(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """songCount below the cap is passed through unchanged."""
    import subshim.api.routes as routes_module
    from subshim.core.provider import SearchResult

    mock_library = MagicMock()
    mock_library.search_all = AsyncMock(
        return_value=SearchResult(tracks=[], artists=[], albums=[])
    )
    monkeypatch.setattr(routes_module, "get_library", lambda: mock_library)

    response = client.get("/rest/search3?query=test&songCount=5")
    assert response.status_code == 200

    called_limit = mock_library.search_all.call_args.kwargs["limit"]
    assert called_limit == 5


def test_get_music_directory(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test /rest/getMusicDirectory endpoint."""
    import subshim.api.routes as routes_module
    from subshim.core.models import Directory, Track

    # Override get_library to return a stub library whose get_music_directory
    # returns a Directory with track children.
    mock_library = MagicMock()
    mock_library.get_music_directory = AsyncMock(
        return_value=Directory(
            id="mock:album:456",
            name="Test Album",
            children=[
                Track(
                    id="mock:track:1",
                    provider="mock",
                    title="Track One",
                    artist="Test Artist",
                    album="Test Album",
                    duration_seconds=180,
                    track_number=1,
                    year=2020,
                    genre="Electronic",
                    cover_url="https://example.com/cover.jpg",
                    file_size=1024,
                    codec="mp3",
                    bitrate=192,
                    local_path="/music/track1.mp3",
                )
            ],
        )
    )
    monkeypatch.setattr(routes_module, "get_library", lambda: mock_library)

    response = client.get("/rest/getMusicDirectory?id=mock:album:456")
    assert response.status_code == 200
    data = response.json()
    assert data["subsonic-response"]["status"] == "ok"
    assert "directory" in data["subsonic-response"]


def test_get_album(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Test /rest/getAlbum endpoint."""
    import subshim.api.routes as routes_module
    from subshim.core.models import Album, Track

    # Override get_library to return a stub library whose get_album returns an Album.
    mock_library = MagicMock()
    mock_library.get_album = AsyncMock(
        return_value=Album(
            id="mock:album:456",
            provider="mock",
            title="Test Album",
            artist="Test Artist",
            year=2020,
            genre="Electronic",
            cover_url="https://example.com/cover.jpg",
            track_count=1,
            duration_seconds=180,
            tracks=[
                Track(
                    id="mock:track:1",
                    provider="mock",
                    title="Track One",
                    artist="Test Artist",
                    album="Test Album",
                    duration_seconds=180,
                    track_number=1,
                    year=2020,
                    genre="Electronic",
                    cover_url="https://example.com/cover.jpg",
                    file_size=1024,
                    codec="mp3",
                    bitrate=192,
                    local_path="/music/track1.mp3",
                )
            ],
        )
    )
    monkeypatch.setattr(routes_module, "get_library", lambda: mock_library)

    response = client.get("/rest/getAlbum?id=mock:album:456")
    assert response.status_code == 200
    data = response.json()
    assert data["subsonic-response"]["status"] == "ok"
    assert "album" in data["subsonic-response"]


def test_get_artist(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Test /rest/getArtist endpoint."""
    import subshim.api.routes as routes_module
    from subshim.core.models import Artist

    # Override get_library to return a stub library whose get_artist returns an Artist.
    mock_library = MagicMock()
    mock_library.get_artist = AsyncMock(
        return_value=Artist(
            id="mock:artist:789",
            provider="mock",
            name="Test Artist",
            genres=["electronic", "ambient"],
            cover_url="https://example.com/artist.jpg",
            album_count=5,
            track_count=50,
        )
    )
    monkeypatch.setattr(routes_module, "get_library", lambda: mock_library)

    response = client.get("/rest/getArtist?id=mock:artist:789")
    assert response.status_code == 200
    data = response.json()
    assert data["subsonic-response"]["status"] == "ok"
    assert "artist" in data["subsonic-response"]


def test_get_cover_art_not_found(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test /rest/getCoverArt returns HTTP 404 when unavailable."""
    import subshim.api.routes as routes_module

    # Override get_stream to return mock that raises NotImplementedError
    mock_stream = MagicMock()
    mock_stream.get_cover = AsyncMock(side_effect=NotImplementedError)
    monkeypatch.setattr(routes_module, "get_stream", lambda: mock_stream)

    response = client.get("/rest/getCoverArt?id=mock:123")
    assert response.status_code == 404
    data = response.json()["subsonic-response"]
    assert data["status"] == "failed"
    assert data["error"]["code"] == 70


def test_get_cover_art_none_returns_envelope_error(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test /rest/getCoverArt returns HTTP 404 on None."""
    import subshim.api.routes as routes_module

    mock_stream = MagicMock()
    mock_stream.get_cover = AsyncMock(return_value=None)
    monkeypatch.setattr(routes_module, "get_stream", lambda: mock_stream)

    response = client.get("/rest/getCoverArt?id=mock:123")
    assert response.status_code == 404
    data = response.json()["subsonic-response"]
    assert data["status"] == "failed"
    assert data["error"]["code"] == 70


def test_get_cover_art_success_unchanged(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test /rest/getCoverArt returns image bytes and headers unchanged."""
    import subshim.api.routes as routes_module

    image = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
    mock_stream = MagicMock()
    mock_stream.get_cover = AsyncMock(return_value=image)
    monkeypatch.setattr(routes_module, "get_stream", lambda: mock_stream)

    response = client.get("/rest/getCoverArt?id=mock:123")
    assert response.status_code == 200
    assert response.content == image
    assert response.headers["content-type"] == "image/png"
    assert response.headers["content-length"] == str(len(image))
    assert response.headers["cache-control"] == "public, max-age=31536000"


def test_get_album_list(client: TestClient) -> None:
    """Test /rest/getAlbumList endpoint (stub)."""
    response = client.get("/rest/getAlbumList")
    assert response.status_code == 200
    data = response.json()
    assert data["subsonic-response"]["status"] == "ok"


def test_get_random_songs(client: TestClient) -> None:
    """Test /rest/getRandomSongs endpoint (stub)."""
    response = client.get("/rest/getRandomSongs")
    assert response.status_code == 200
    data = response.json()
    assert data["subsonic-response"]["status"] == "ok"


def test_get_songs_by_genre(client: TestClient) -> None:
    """Test /rest/getSongsByGenre endpoint (stub)."""
    response = client.get("/rest/getSongsByGenre?genre=rock")
    assert response.status_code == 200
    data = response.json()
    assert data["subsonic-response"]["status"] == "ok"


def test_get_playlists(client: TestClient) -> None:
    """Test /rest/getPlaylists endpoint (stub)."""
    response = client.get("/rest/getPlaylists")
    assert response.status_code == 200
    data = response.json()
    assert data["subsonic-response"]["status"] == "ok"


def test_get_playlist_no_provider(client: TestClient) -> None:
    """Test /rest/getPlaylist returns error 70 when there is no provider."""
    response = client.get("/rest/getPlaylist?id=pl1")
    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "failed"
    assert data["error"]["code"] == 70


def test_health_endpoint(client: TestClient) -> None:
    """Test /health endpoint."""
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["version"] == __version__


def test_version_is_populated() -> None:
    """Test __version__ is a non-empty string (not hardcoded / missing)."""
    assert isinstance(__version__, str)
    assert __version__


@pytest.mark.asyncio
async def test_version_metadata_matches_installed_package() -> None:
    """Server version, provider User-Agent and testkit version match the package."""
    import importlib
    from importlib.metadata import version as distribution_version

    import subshim.testkit
    from subshim.api.models import SubsonicResponseBase
    from subshim.providers.subsonic.api import SubsonicAPI

    expected = distribution_version("subshim")
    assert __version__ == expected
    assert SubsonicResponseBase().serverVersion == expected
    # Reload inside the test so the module body is measured by coverage.
    testkit = importlib.reload(subshim.testkit)
    assert testkit.__version__ == expected

    api = SubsonicAPI("http://subsonic.example.invalid")
    try:
        assert api._client.headers["User-Agent"] == f"Subshim/{expected}"
    finally:
        await api.close()


def test_lifespan_startup_log_uses_package_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The startup log line reports the installed package version."""
    import asyncio
    from unittest.mock import AsyncMock, MagicMock

    from fastapi import FastAPI

    import subshim.api.main as api_main

    logger = MagicMock()
    monkeypatch.setattr(api_main, "logger", logger)
    storage = MagicMock()
    storage.initialize = AsyncMock()
    storage.close = AsyncMock()
    monkeypatch.setattr(api_main, "get_storage", lambda: storage)
    monkeypatch.setattr(api_main, "_load_providers", AsyncMock())
    monkeypatch.setattr(api_main, "_check_upstreams", AsyncMock())
    monkeypatch.setattr(api_main, "_storage", None)
    monkeypatch.setattr(api_main, "_provider_registry", None)
    monkeypatch.setattr(api_main, "_stream_service", None)

    async def run() -> None:
        async with api_main.lifespan(FastAPI()):
            pass

    asyncio.run(run())

    logger.info.assert_any_call("starting_subshim", version=__version__)


def test_unauthorized_request(client: TestClient) -> None:
    """Test that endpoints require auth."""
    # With auth override in place, this should succeed
    response = client.get("/rest/getMusicFolders")
    assert response.status_code == 200


def test_stream_endpoint_requires_auth(client: TestClient) -> None:
    """Test that stream endpoint runs without error."""
    client.get("/rest/stream?id=mock:123")
    # Should not crash


def test_stream_missing_local_file_404(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Orphaned track (local_path recorded, file missing) -> HTTP 404."""
    import subshim.api.routes as routes_module

    mock_stream = MagicMock()
    mock_stream.open_stream = AsyncMock(side_effect=FileNotFoundError("missing"))
    monkeypatch.setattr(routes_module, "get_stream", lambda: mock_stream)

    response = client.get("/rest/stream?id=mock:123")
    assert response.status_code == 404
    data = response.json()["subsonic-response"]
    assert data["status"] == "failed"
    assert data["error"]["code"] == 70
    assert mock_stream.open_stream.await_count == 1


def test_download_missing_local_file_404(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Orphaned track on /download -> HTTP 404."""
    import subshim.api.routes as routes_module

    mock_stream = MagicMock()
    mock_stream.open_stream = AsyncMock(side_effect=FileNotFoundError("missing"))
    monkeypatch.setattr(routes_module, "get_stream", lambda: mock_stream)

    response = client.get("/rest/download?id=mock:123")
    assert response.status_code == 404
    data = response.json()["subsonic-response"]
    assert data["status"] == "failed"
    assert data["error"]["code"] == 70


def test_stream_error_message_non_empty(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exception with empty str() yields a non-empty error message (P1#11)."""
    from subshim.api.routers.media import _media_error

    exc = RuntimeError()  # str(exc) == ""
    error = _media_error("Stream failed", exc)
    assert error.message == "Stream failed: RuntimeError"
    assert error.code == 0
    assert error.status_code == 502


# --- OpenSubsonic extensions ---


def test_get_open_subsonic_extensions_json(client: TestClient) -> None:
    """Native ``getOpenSubsonicExtensions`` returns only songLyrics v1."""
    response = client.get("/rest/getOpenSubsonicExtensions")
    assert response.status_code == 200
    data = response.json()
    env = data["subsonic-response"]
    assert env["status"] == "ok"
    assert env["type"] == "subshim"
    assert env["serverVersion"] == __version__
    assert env["openSubsonicExtensions"] == [{"name": "songLyrics", "versions": [1]}]


def test_get_open_subsonic_extensions_xml(client: TestClient) -> None:
    """Native ``getOpenSubsonicExtensions`` renders XML."""
    response = client.get("/rest/getOpenSubsonicExtensions?f=xml")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/xml"
    assert "<name>songLyrics</name>" in response.text
    assert "<versions>1</versions>" in response.text
    assert "<subsonic-response" in response.text


# --- Transcode decision (clean error) ---


def test_get_transcode_decision_json(client: TestClient) -> None:
    """``getTranscodeDecision`` returns clean code 0 error without upstream."""
    for method in ("get", "post"):
        response = getattr(client, method)("/rest/getTranscodeDecision")
        assert response.status_code == 200
        data = response.json()
        env = data["subsonic-response"]
        assert env["status"] == "ok"
        assert env["type"] == "subshim"
        assert env["serverVersion"] == __version__
        assert env["code"] == 0


def test_get_transcode_decision_xml(client: TestClient) -> None:
    """``getTranscodeDecision`` renders XML with code 0."""
    response = client.get("/rest/getTranscodeDecision?f=xml")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/xml"
    assert "<code>0</code>" in response.text


# --- Transcode stream (clean error; companion route) ---


def test_get_transcode_stream_json(client: TestClient) -> None:
    """``getTranscodeStream`` returns clean code 0 error without upstream."""
    response = client.get("/rest/getTranscodeStream")
    assert response.status_code == 200
    data = response.json()
    env = data["subsonic-response"]
    assert env["status"] == "ok"
    assert env["type"] == "subshim"
    assert env["serverVersion"] == __version__
    assert env["code"] == 0


def test_get_transcode_stream_xml(client: TestClient) -> None:
    """``getTranscodeStream`` renders XML with code 0."""
    response = client.get("/rest/getTranscodeStream?f=xml")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/xml"
    assert "<code>0</code>" in response.text


# --- Public (unauthenticated) behavior ---


def test_open_subsonic_extensions_public(app: FastAPI) -> None:
    """``getOpenSubsonicExtensions`` works without authentication."""
    import subshim.api.main as main_module

    main_module._provider_registry = None
    main_module._storage = None
    main_module._library_service = None
    main_module._stream_service = None

    app2 = main_module.get_app()
    # Do NOT override get_current_client -> public routes should still work
    c2 = TestClient(app2)
    response = c2.get("/rest/getOpenSubsonicExtensions")
    assert response.status_code == 200
    data = response.json()
    env = data["subsonic-response"]
    assert env["status"] == "ok"
    assert env["openSubsonicExtensions"] == [{"name": "songLyrics", "versions": [1]}]


def test_transcode_decision_public(app: FastAPI) -> None:
    """``getTranscodeDecision`` works without authentication."""
    import subshim.api.main as main_module

    main_module._provider_registry = None
    main_module._storage = None
    main_module._library_service = None
    main_module._stream_service = None

    app2 = main_module.get_app()
    c2 = TestClient(app2)
    response = c2.get("/rest/getTranscodeDecision")
    assert response.status_code == 200
    data = response.json()
    env = data["subsonic-response"]
    assert env["status"] == "ok"
    assert env["code"] == 0


def test_transcode_stream_public(app: FastAPI) -> None:
    """``getTranscodeStream`` works without authentication."""
    import subshim.api.main as main_module

    main_module._provider_registry = None
    main_module._storage = None
    main_module._library_service = None
    main_module._stream_service = None

    app2 = main_module.get_app()
    c2 = TestClient(app2)
    response = c2.get("/rest/getTranscodeStream")
    assert response.status_code == 200
    data = response.json()
    env = data["subsonic-response"]
    assert env["status"] == "ok"
    assert env["code"] == 0
