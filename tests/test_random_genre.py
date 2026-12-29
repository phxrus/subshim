"""Tests for the getRandomSongs and getSongsByGenre endpoints."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from subshim.api.main import get_app
from subshim.core.models import Track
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


def _track(track_id: str) -> Track:
    return Track(
        id=f"mock:{track_id}",
        provider="mock",
        title=f"Track {track_id}",
        artist="Test Artist",
        album="Test Album",
        duration_seconds=200,
        track_number=1,
        year=2020,
        genre="Rock",
    )


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Mock default provider returning two tracks."""
    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"
    provider.get_random_songs = AsyncMock(return_value=[_track("1"), _track("2")])
    provider.get_songs_by_genre = AsyncMock(return_value=[_track("1"), _track("2")])

    registry = ProviderRegistry()
    registry.register(provider)

    import subshim.api.routes as routes_module

    monkeypatch.setattr(routes_module, "get_provider_registry", lambda: registry)
    return provider


def test_random_songs_returns_tracks(client: TestClient, provider: MagicMock) -> None:
    response = client.get(
        "/rest/getRandomSongs?size=3&genre=Rock&fromYear=1990&toYear=2000"
    )

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    songs = data["randomSongs"]["song"]
    assert [s["title"] for s in songs] == ["Track 1", "Track 2"]
    assert songs[0]["id"] == "mock:1"
    assert songs[0]["duration"] == 200
    provider.get_random_songs.assert_awaited_once_with(
        size=3, genre="Rock", from_year=1990, to_year=2000
    )


def test_songs_by_genre_returns_tracks(client: TestClient, provider: MagicMock) -> None:
    response = client.get("/rest/getSongsByGenre?genre=Jazz&count=5&offset=2")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    songs = data["songsByGenre"]["song"]
    assert [s["artist"] for s in songs] == ["Test Artist", "Test Artist"]
    provider.get_songs_by_genre.assert_awaited_once_with("Jazz", count=5, offset=2)


@pytest.mark.parametrize(
    ("path", "container"),
    [
        ("/rest/getRandomSongs", "randomSongs"),
        ("/rest/getSongsByGenre?genre=Rock", "songsByGenre"),
    ],
)
def test_empty_response_is_valid(
    client: TestClient, provider: MagicMock, path: str, container: str
) -> None:
    provider.get_random_songs = AsyncMock(return_value=[])
    provider.get_songs_by_genre = AsyncMock(return_value=[])

    response = client.get(path)

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    assert data[container]["song"] == []


@pytest.mark.parametrize(
    ("path", "container", "method"),
    [
        ("/rest/getRandomSongs", "randomSongs", "get_random_songs"),
        ("/rest/getSongsByGenre?genre=Rock", "songsByGenre", "get_songs_by_genre"),
    ],
)
def test_listing_falls_through_empty_provider(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    container: str,
    method: str,
) -> None:
    empty = MagicMock(spec=MusicProvider)
    empty.id = "empty"
    setattr(empty, method, AsyncMock(return_value=[]))
    second = MagicMock(spec=MusicProvider)
    second.id = "second"
    setattr(second, method, AsyncMock(return_value=[_track("9")]))

    registry = ProviderRegistry()
    registry.register(empty, default=True)
    registry.register(second, default=False)
    import subshim.api.routes as routes_module

    monkeypatch.setattr(routes_module, "get_provider_registry", lambda: registry)

    response = client.get(path)

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    assert [s["title"] for s in data[container]["song"]] == ["Track 9"]
    getattr(empty, method).assert_awaited_once()
    getattr(second, method).assert_awaited_once()
