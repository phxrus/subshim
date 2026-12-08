"""Tests for the getPlaylists and getPlaylist endpoints."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from subshim.api.main import get_app
from subshim.core.models import Playlist, Track
from subshim.core.provider import MusicProvider, ProviderRegistry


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


def _track(external_id: str) -> Track:
    return Track(
        id=f"mock:{external_id}",
        provider="mock",
        title=f"Track {external_id}",
        artist="Test Artist",
        album="Test Album",
        duration_seconds=200,
    )


def _playlist() -> Playlist:
    return Playlist(
        id="mock:pl-1",
        provider="mock",
        name="My Mix",
        comment="Best of",
        owner="testuser",
        public=True,
        song_count=2,
        duration_seconds=400,
        created="2026-01-01T00:00:00Z",
        changed="2026-01-02T00:00:00Z",
        entries=[_track("1"), _track("2")],
    )


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Mock default provider with one playlist of two tracks."""
    mock = MagicMock(spec=MusicProvider)
    mock.id = "mock"
    mock.get_playlists = AsyncMock(return_value=[_playlist()])
    mock.get_playlist = AsyncMock(return_value=_playlist())

    registry = ProviderRegistry()
    registry.register(mock)

    import subshim.api.routes as routes_module

    monkeypatch.setattr(routes_module, "get_provider_registry", lambda: registry)
    return mock


def test_get_playlists_returns_playlist(
    client: TestClient, provider: MagicMock
) -> None:
    response = client.get("/rest/getPlaylists?username=test&offset=0&size=10")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    playlists = data["playlists"]["playlist"]
    assert len(playlists) == 1
    assert playlists[0]["id"] == "mock:pl-1"
    assert playlists[0]["name"] == "My Mix"
    assert playlists[0]["songCount"] == 2
    assert playlists[0]["duration"] == 400


def test_get_playlist_returns_entries(client: TestClient, provider: MagicMock) -> None:
    response = client.get("/rest/getPlaylist?id=mock:pl-1")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    playlist = data["playlist"]
    assert playlist["id"] == "mock:pl-1"
    assert playlist["name"] == "My Mix"
    assert [entry["id"] for entry in playlist["entry"]] == ["mock:1", "mock:2"]
    provider.get_playlist.assert_awaited_once_with("pl-1")


def test_get_playlist_not_found_returns_error(
    client: TestClient, provider: MagicMock
) -> None:
    provider.get_playlist = AsyncMock(return_value=None)

    response = client.get("/rest/getPlaylist?id=mock:missing")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "failed"
    assert data["error"]["code"] == 70


def test_get_playlists_empty_is_valid(client: TestClient, provider: MagicMock) -> None:
    provider.get_playlists = AsyncMock(return_value=[])

    response = client.get("/rest/getPlaylists")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    assert data["playlists"]["playlist"] == []
