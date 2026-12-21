"""Tests for the getAlbumList/getAlbumList2 endpoints."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from subshim.api.main import get_app
from subshim.core.models import Album
from subshim.core.provider import MusicProvider, ProviderRegistry
from subshim.providers.subsonic.models import to_album


@pytest.fixture
def app() -> FastAPI:
    """Create FastAPI app with a clean global state and auth override."""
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


def _album(album_id: str, title: str) -> Album:
    return Album(
        id=f"mock:{album_id}",
        provider="mock",
        title=title,
        artist="Test Artist",
        artist_id=f"mock:artist-{album_id}",
        year=2020,
        genre="Rock",
        cover_url="cover.jpg",
        track_count=3,
        duration_seconds=600,
    )


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Mock default provider returning two albums."""
    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"
    provider.get_album_list = AsyncMock(
        return_value=[_album("a1", "Album One"), _album("a2", "Album Two")]
    )

    registry = ProviderRegistry()
    registry.register(provider)

    import subshim.api.routes as routes_module

    monkeypatch.setattr(routes_module, "get_provider_registry", lambda: registry)
    return provider


@pytest.mark.parametrize(
    ("path", "container"),
    [
        ("/rest/getAlbumList", "albumList"),
        ("/rest/getAlbumList2", "albumList2"),
    ],
)
def test_album_list_returns_albums(
    client: TestClient, provider: MagicMock, path: str, container: str
) -> None:
    response = client.get(path)

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    albums = data[container]["album"]
    assert [a["name"] for a in albums] == ["Album One", "Album Two"]
    assert albums[0]["id"] == "mock:album:a1"
    assert albums[0]["artist"] == "Test Artist"
    assert albums[0]["artistId"] == "mock:artist:artist-a1"
    assert albums[0]["songCount"] == 3
    assert albums[0]["duration"] == 600
    provider.get_album_list.assert_awaited_once_with("newest", size=10, offset=0)


@pytest.mark.parametrize("path", ["/rest/getAlbumList", "/rest/getAlbumList2"])
def test_album_list_passes_params(
    client: TestClient, provider: MagicMock, path: str
) -> None:
    response = client.get(f"{path}?type=recent&size=5&offset=2")

    assert response.status_code == 200
    provider.get_album_list.assert_awaited_once_with("recent", size=5, offset=2)


@pytest.mark.parametrize("path", ["/rest/getAlbumList", "/rest/getAlbumList2"])
def test_album_list_unknown_type_returns_error(
    client: TestClient, provider: MagicMock, path: str
) -> None:
    response = client.get(f"{path}?type=bogus")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "failed"
    assert data["error"]["code"] == 10
    provider.get_album_list.assert_not_awaited()


@pytest.mark.parametrize(
    ("path", "container"),
    [
        ("/rest/getAlbumList", "albumList"),
        ("/rest/getAlbumList2", "albumList2"),
    ],
)
def test_album_list_accepts_by_year(
    client: TestClient, provider: MagicMock, path: str, container: str
) -> None:
    response = client.get(f"{path}?type=byYear")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    assert len(data[container]["album"]) == 2
    provider.get_album_list.assert_awaited_once_with("byYear", size=10, offset=0)


def test_to_album_without_songs_uses_album_fields() -> None:
    album = to_album(
        {
            "id": "42",
            "name": "No Songs",
            "songCount": 7,
            "duration": 1234,
            "year": 1999,
            "genre": "Jazz",
        },
        "mock",
    )

    assert album.track_count == 7
    assert album.duration_seconds == 1234
    assert album.title == "No Songs"
    assert album.tracks == []
