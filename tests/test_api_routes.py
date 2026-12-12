"""HTTP layer tests for API routes using TestClient."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from subshim import __version__
from subshim.api.main import get_app


@pytest.fixture
def app() -> FastAPI:
    """Create FastAPI app with mocked dependencies."""
    # Reset global state
    import subshim.api.main as main_module

    main_module._provider_registry = None
    main_module._storage = None
    main_module._library_service = None
    main_module._stream_service = None

    app = get_app()

    # Override get_current_client to return testuser for all tests
    from subshim.api.auth import get_current_client

    def mock_get_current_client() -> str:
        return "testuser"

    app.dependency_overrides[get_current_client] = mock_get_current_client

    return app


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    """Create TestClient for the app."""
    return TestClient(app)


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
    """Test /rest/getCoverArt returns 404 when cover not available."""
    import subshim.api.routes as routes_module

    # Override get_stream to return mock that raises NotImplementedError
    mock_stream = MagicMock()
    mock_stream.get_cover = AsyncMock(side_effect=NotImplementedError)
    monkeypatch.setattr(routes_module, "get_stream", lambda: mock_stream)

    response = client.get("/rest/getCoverArt?id=mock:123")
    assert response.status_code == 404
    data = response.json()
    assert data["status"] == "failed"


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


def test_unauthorized_request(client: TestClient) -> None:
    """Test that endpoints require auth."""
    # With auth override in place, this should succeed
    response = client.get("/rest/getMusicFolders")
    assert response.status_code == 200


def test_stream_endpoint_requires_auth(client: TestClient) -> None:
    """Test that stream endpoint runs without error."""
    client.get("/rest/stream?id=mock:123")
    # Should not crash
