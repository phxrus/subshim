"""Tests for the getStarred2 and getStarred endpoints."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from subshim.api.main import get_app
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


def _mapping(external_id: str) -> TrackMapping:
    return TrackMapping(
        provider="mock",
        external_id=external_id,
        local_path=f"Artist/Album/{external_id}.flac",
        title=f"Track {external_id}",
        artist="Test Artist",
        album="Test Album",
        duration_seconds=200,
        track_number=1,
        year=2020,
        genre="Rock",
        cover_url="cover.jpg",
        file_size=1000,
        bitrate=320,
        codec="flac",
        downloaded_quality="lossless",
        downloaded_at="2026-01-01T00:00:00Z",
    )


def _seed(index: SQLiteTrackIndex) -> None:
    async def seed() -> None:
        await index.upsert(_mapping("1"))
        await index.upsert(_mapping("2"))
        await index.update_flags("mock", "1", starred=True)

    asyncio.run(seed())


def test_starred2_returns_only_starred(
    client: TestClient, storage: SQLiteTrackIndex
) -> None:
    _seed(storage)

    response = client.get("/rest/getStarred2")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    songs = data["starred2"]["song"]
    assert [s["id"] for s in songs] == ["mock:1"]
    assert songs[0]["title"] == "Track 1"
    assert songs[0]["artist"] == "Test Artist"
    assert songs[0]["album"] == "Test Album"
    assert songs[0]["duration"] == 200
    assert songs[0]["bitRate"] == 320


def test_starred2_empty_database(client: TestClient, storage: SQLiteTrackIndex) -> None:
    response = client.get("/rest/getStarred2")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    assert data["starred2"]["song"] == []


def test_legacy_starred_returns_starred(
    client: TestClient, storage: SQLiteTrackIndex
) -> None:
    _seed(storage)

    response = client.get("/rest/getStarred")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    assert [s["id"] for s in data["starred"]["song"]] == ["mock:1"]


def test_star_unknown_track_creates_known_placeholder(
    client: TestClient, storage: SQLiteTrackIndex
) -> None:
    """Star трека без локальной записи создаёт placeholder state='known'."""
    response = client.get("/rest/star?id=mock:9")

    assert response.status_code == 200
    assert response.json()["subsonic-response"]["status"] == "ok"

    record = asyncio.run(storage.get("mock", "9"))
    assert record is not None
    assert record.state == "known"
    assert record.local_path == ""
    assert record.starred is True

    starred = client.get("/rest/getStarred2").json()["subsonic-response"]
    assert [s["id"] for s in starred["starred2"]["song"]] == ["mock:9"]


def test_star_existing_track_keeps_path(
    client: TestClient, storage: SQLiteTrackIndex
) -> None:
    """Star существующего трека не трогает local_path/state."""
    _seed(storage)

    client.get("/rest/star?id=mock:2")

    record = asyncio.run(storage.get("mock", "2"))
    assert record is not None
    assert record.state == "tmp"
    assert record.local_path == "Artist/Album/2.flac"
    assert record.starred is True
