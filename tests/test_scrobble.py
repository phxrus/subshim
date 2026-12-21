"""Tests for the scrobble endpoint."""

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
    asyncio.run(index.upsert(_mapping("1")))


async def _get_row(
    index: SQLiteTrackIndex, external_id: str
) -> dict[str, int | str | None]:
    conn = index._conn
    assert conn is not None
    row = conn.execute(
        "SELECT play_count, last_played FROM track_flags"
        " WHERE provider = 'mock' AND external_id = ?",
        (external_id,),
    ).fetchone()
    return {"play_count": row["play_count"], "last_played": row["last_played"]}


def test_scrobble_increments_play_count(
    client: TestClient, storage: SQLiteTrackIndex
) -> None:
    _seed(storage)

    response = client.get("/rest/scrobble?id=mock:1")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    assert asyncio.run(_get_row(storage, "1"))["play_count"] == 1

    client.get("/rest/scrobble?id=mock:1")
    row = asyncio.run(_get_row(storage, "1"))
    assert row["play_count"] == 2
    assert row["last_played"]


def test_scrobble_unknown_track_is_ok(
    client: TestClient, storage: SQLiteTrackIndex
) -> None:
    _seed(storage)

    response = client.get("/rest/scrobble?id=mock:1,mock:2")

    assert response.status_code == 200
    assert response.json()["subsonic-response"]["status"] == "ok"
    assert asyncio.run(_get_row(storage, "1"))["play_count"] == 1


def test_scrobble_submission_false_is_ok(
    client: TestClient, storage: SQLiteTrackIndex
) -> None:
    _seed(storage)

    response = client.get("/rest/scrobble?id=mock:1&submission=false")

    assert response.status_code == 200
    assert response.json()["subsonic-response"]["status"] == "ok"
    assert asyncio.run(_get_row(storage, "1"))["play_count"] == 1
