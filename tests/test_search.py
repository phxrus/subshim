"""Tests for search endpoints with artists and albums."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from subshim.api.main import get_app
from subshim.core.models import Album, Artist, Track
from subshim.core.provider import SearchResult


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


def test_search3_returns_artists_and_albums(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test /rest/search3 returns artists and albums in addition to tracks."""
    import subshim.api.routes as routes_module

    # Create mock data
    mock_tracks = [
        Track(
            id="subsonic_upstream:track1",
            provider="subsonic_upstream",
            title="Test Song",
            artist="Test Artist",
            album="Test Album",
            duration_seconds=180,
            track_number=1,
            year=2020,
            genre="Electronic",
            cover_url="https://example.com/cover.jpg",
            file_size=1024,
            bitrate=320,
            codec="mp3",
            local_path="/music/test.mp3",
        )
    ]
    mock_artists = [
        Artist(
            id="subsonic_upstream:artist1",
            provider="subsonic_upstream",
            name="Test Artist",
            cover_url="https://example.com/artist.jpg",
            album_count=5,
            track_count=50,
        )
    ]
    mock_albums = [
        Album(
            id="subsonic_upstream:album1",
            provider="subsonic_upstream",
            title="Test Album",
            artist="Test Artist",
            year=2020,
            genre="Electronic",
            cover_url="https://example.com/album.jpg",
            track_count=10,
            duration_seconds=1800,
        )
    ]

    mock_library = MagicMock()
    mock_library.search = AsyncMock(return_value=mock_tracks)
    mock_library.search_all = AsyncMock(
        return_value=SearchResult(
            tracks=mock_tracks, artists=mock_artists, albums=mock_albums
        )
    )
    monkeypatch.setattr(routes_module, "get_library", lambda: mock_library)

    response = client.get("/rest/search3?query=test")
    assert response.status_code == 200
    data = response.json()
    assert data["subsonic-response"]["status"] == "ok"
    assert "searchResult3" in data["subsonic-response"]

    search_result = data["subsonic-response"]["searchResult3"]
    assert "artist" in search_result
    assert "album" in search_result
    assert "song" in search_result

    # Verify artists are returned
    assert len(search_result["artist"]) == 1
    artist = search_result["artist"][0]
    assert artist["id"] == "subsonic_upstream:artist1"
    assert artist["name"] == "Test Artist"

    # Verify albums are returned
    assert len(search_result["album"]) == 1
    album = search_result["album"][0]
    assert album["id"] == "subsonic_upstream:album1"
    assert album["name"] == "Test Album"
    assert album["artist"] == "Test Artist"

    # Verify songs are returned
    assert len(search_result["song"]) == 1
    song = search_result["song"][0]
    assert song["id"] == "subsonic_upstream:track1"
    assert song["title"] == "Test Song"


def test_search3_respects_artist_count(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test /rest/search3 respects artistCount parameter."""
    import subshim.api.routes as routes_module

    mock_artists = [
        Artist(
            id=f"subsonic_upstream:artist{i}",
            provider="subsonic_upstream",
            name=f"Artist {i}",
        )
        for i in range(5)
    ]

    mock_library = MagicMock()
    mock_library.search = AsyncMock(return_value=[])
    mock_library.search_all = AsyncMock(
        return_value=SearchResult(tracks=[], artists=mock_artists, albums=[])
    )
    monkeypatch.setattr(routes_module, "get_library", lambda: mock_library)

    response = client.get("/rest/search3?query=test&artistCount=2")
    assert response.status_code == 200
    data = response.json()

    search_result = data["subsonic-response"]["searchResult3"]
    assert len(search_result["artist"]) == 2


def test_search3_respects_album_count(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test /rest/search3 respects albumCount parameter."""
    import subshim.api.routes as routes_module

    mock_albums = [
        Album(
            id=f"subsonic_upstream:album{i}",
            provider="subsonic_upstream",
            title=f"Album {i}",
            artist="Test Artist",
            track_count=10,
            duration_seconds=1800,
        )
        for i in range(5)
    ]

    mock_library = MagicMock()
    mock_library.search = AsyncMock(return_value=[])
    mock_library.search_all = AsyncMock(
        return_value=SearchResult(tracks=[], artists=[], albums=mock_albums)
    )
    monkeypatch.setattr(routes_module, "get_library", lambda: mock_library)

    response = client.get("/rest/search3?query=test&albumCount=3")
    assert response.status_code == 200
    data = response.json()

    search_result = data["subsonic-response"]["searchResult3"]
    assert len(search_result["album"]) == 3


def test_search2_returns_artists_and_albums(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test /rest/search2 (legacy) also returns artists and albums."""
    import subshim.api.routes as routes_module

    mock_tracks = [
        Track(
            id="subsonic_upstream:track1",
            provider="subsonic_upstream",
            title="Test Song",
            artist="Test Artist",
            album="Test Album",
            duration_seconds=180,
        )
    ]
    mock_artists = [
        Artist(
            id="subsonic_upstream:artist1",
            provider="subsonic_upstream",
            name="Test Artist",
        )
    ]
    mock_albums = [
        Album(
            id="subsonic_upstream:album1",
            provider="subsonic_upstream",
            title="Test Album",
            artist="Test Artist",
            track_count=10,
            duration_seconds=1800,
        )
    ]

    mock_library = MagicMock()
    mock_library.search = AsyncMock(return_value=mock_tracks)
    mock_library.search_all = AsyncMock(
        return_value=SearchResult(
            tracks=mock_tracks, artists=mock_artists, albums=mock_albums
        )
    )
    monkeypatch.setattr(routes_module, "get_library", lambda: mock_library)

    response = client.get("/rest/search2?query=test")
    assert response.status_code == 200
    data = response.json()

    search_result = data["subsonic-response"]["searchResult3"]
    assert len(search_result["artist"]) == 1
    assert len(search_result["album"]) == 1
    assert len(search_result["song"]) == 1


def test_search_returns_artists_and_albums(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test /rest/search (legacy) also returns artists and albums."""
    import subshim.api.routes as routes_module

    mock_tracks = [
        Track(
            id="subsonic_upstream:track1",
            provider="subsonic_upstream",
            title="Test Song",
            artist="Test Artist",
            album="Test Album",
            duration_seconds=180,
        )
    ]
    mock_artists = [
        Artist(
            id="subsonic_upstream:artist1",
            provider="subsonic_upstream",
            name="Test Artist",
        )
    ]
    mock_albums = [
        Album(
            id="subsonic_upstream:album1",
            provider="subsonic_upstream",
            title="Test Album",
            artist="Test Artist",
            track_count=10,
            duration_seconds=1800,
        )
    ]

    mock_library = MagicMock()
    mock_library.search = AsyncMock(return_value=mock_tracks)
    mock_library.search_all = AsyncMock(
        return_value=SearchResult(
            tracks=mock_tracks, artists=mock_artists, albums=mock_albums
        )
    )
    monkeypatch.setattr(routes_module, "get_library", lambda: mock_library)

    response = client.get("/rest/search?query=test")
    assert response.status_code == 200
    data = response.json()

    search_result = data["subsonic-response"]["searchResult3"]
    assert len(search_result["artist"]) == 1
    assert len(search_result["album"]) == 1
    assert len(search_result["song"]) == 1
