"""Tests for the starred flag in getMusicDirectory and getAlbum."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from subshim.api.main import get_app
from subshim.core.models import Album, Track
from subshim.core.provider import MusicProvider, ProviderRegistry
from subshim.core.storage import TrackMapping
from subshim.storage.sqlite import SQLiteTrackIndex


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


@pytest.fixture
def storage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Generator[SQLiteTrackIndex, None, None]:
    """Real SQLite index in tmp_path, wired into the API."""
    index = SQLiteTrackIndex(str(tmp_path / "library.db"))
    asyncio.run(index.initialize())

    import subshim.api.main as main_module

    monkeypatch.setattr(main_module, "get_storage", lambda: index)
    yield index
    asyncio.run(index.close())


def _track(external_id: str, title: str) -> Track:
    return Track(
        id=f"mock:{external_id}",
        provider="mock",
        title=title,
        artist="Test Artist",
        album="Test Album",
        duration_seconds=200,
    )


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Mock provider whose album has two tracks."""
    album = Album(
        id="mock:album-1",
        provider="mock",
        title="Test Album",
        artist="Test Artist",
        track_count=2,
        duration_seconds=400,
        tracks=[_track("1", "First"), _track("2", "Second")],
    )
    mock = MagicMock(spec=MusicProvider)
    mock.id = "mock"
    mock.get_album = AsyncMock(return_value=album)

    registry = ProviderRegistry()
    registry.register(mock)

    import subshim.api.main as main_module

    monkeypatch.setattr(main_module, "get_provider_registry", lambda: registry)
    return mock


def _seed(index: SQLiteTrackIndex) -> None:
    """Insert track 1 and mark it starred."""

    async def seed() -> None:
        await index.upsert(
            TrackMapping(
                provider="mock",
                external_id="1",
                local_path="Artist/Album/1.flac",
                title="First",
                artist="Test Artist",
                album="Test Album",
                downloaded_quality="lossless",
                downloaded_at="2026-01-01T00:00:00Z",
            )
        )
        await index.update_flags("mock", "1", starred=True)

    asyncio.run(seed())


def _starred_at(index: SQLiteTrackIndex) -> str | None:
    async def read() -> str | None:
        for mapping in await index.list_starred():
            if mapping.provider == "mock" and mapping.external_id == "1":
                return mapping.updated_at
        return None

    return asyncio.run(read())


def test_get_album_marks_only_starred_track(
    client: TestClient, storage: SQLiteTrackIndex, provider: MagicMock
) -> None:
    _seed(storage)

    response = client.get("/rest/getAlbum?id=mock:album-1")

    assert response.status_code == 200
    songs = response.json()["subsonic-response"]["album"]["song"]
    assert len(songs) == 2
    assert songs[0]["id"] == "mock:1"
    assert songs[0]["starred"] == _starred_at(storage)
    assert "starred" not in songs[1]


def test_get_music_directory_marks_only_starred_track(
    client: TestClient, storage: SQLiteTrackIndex, provider: MagicMock
) -> None:
    _seed(storage)

    response = client.get("/rest/getMusicDirectory?id=mock:album:1")

    assert response.status_code == 200
    children = response.json()["subsonic-response"]["directory"]["child"]
    assert len(children) == 2
    assert children[0]["id"] == "mock:1"
    assert children[0]["starred"] == _starred_at(storage)
    assert "starred" not in children[1]
