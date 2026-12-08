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
    import subshim.api.main as main_module
    from subshim.api.auth import get_current_client

    main_module._provider_registry = None
    main_module._storage = None
    main_module._library_service = None
    main_module._stream_service = None

    app = get_app()

    def _mock_client() -> str:
        return "testuser"

    app.dependency_overrides[get_current_client] = _mock_client
    return app


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


def _mock_library(
    monkeypatch: pytest.MonkeyPatch,
    *,
    tracks: list[Track] | None = None,
    artists: list[Artist] | None = None,
    albums: list[Album] | None = None,
) -> None:
    import subshim.api.routes as routes_module

    mock_lib = MagicMock()
    mock_lib.search = AsyncMock(return_value=tracks or [])
    mock_lib.search_all = AsyncMock(
        return_value=SearchResult(
            tracks=tracks or [], artists=artists or [], albums=albums or []
        )
    )
    monkeypatch.setattr(routes_module, "get_library", lambda: mock_lib)


def test_search3_returns_artists_and_albums(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_library(
        monkeypatch,
        tracks=[
            Track(
                id="subsonic_upstream:track1",
                provider="subsonic_upstream",
                title="Test Song",
                artist="Test Artist",
                album="Test Album",
                duration_seconds=180,
            )
        ],
        artists=[
            Artist(
                id="subsonic_upstream:artist1",
                provider="subsonic_upstream",
                name="Test Artist",
            )
        ],
        albums=[
            Album(
                id="subsonic_upstream:album1",
                provider="subsonic_upstream",
                title="Test Album",
                artist="Test Artist",
                track_count=10,
                duration_seconds=1800,
            )
        ],
    )

    resp = client.get("/rest/search3?query=test")
    data = resp.json()["subsonic-response"]["searchResult3"]
    assert len(data["artist"]) == 1
    assert data["artist"][0]["id"] == "subsonic_upstream:artist1"
    assert len(data["album"]) == 1
    assert data["album"][0]["id"] == "subsonic_upstream:album1"
    assert len(data["song"]) == 1


def test_search3_respects_limits(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    artists = [
        Artist(
            id=f"subsonic_upstream:a{i}",
            provider="subsonic_upstream",
            name=f"Artist {i}",
        )
        for i in range(5)
    ]
    albums = [
        Album(
            id=f"subsonic_upstream:alb{i}",
            provider="subsonic_upstream",
            title=f"Album {i}",
            artist="A",
            track_count=10,
            duration_seconds=100,
        )
        for i in range(5)
    ]
    _mock_library(monkeypatch, artists=artists, albums=albums)

    resp = client.get("/rest/search3?query=x&artistCount=2&albumCount=3")
    data = resp.json()["subsonic-response"]["searchResult3"]
    assert len(data["artist"]) == 2
    assert len(data["album"]) == 3


def test_search_empty_result(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_library(monkeypatch)
    resp = client.get("/rest/search3?query=empty")
    data = resp.json()["subsonic-response"]["searchResult3"]
    assert data["artist"] == []
    assert data["album"] == []
    assert data["song"] == []
