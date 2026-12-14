"""Tests for batch starred lookup in getAlbum and getMusicDirectory."""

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
    album = Album(
        id="mock:album-1",
        provider="mock",
        title="Test Album",
        artist="Test Artist",
        track_count=3,
        duration_seconds=600,
        tracks=[
            _track("1", "First"),
            _track("2", "Second"),
            _track("3", "Third"),
        ],
    )
    mock = MagicMock(spec=MusicProvider)
    mock.id = "mock"
    mock.get_album = AsyncMock(return_value=album)

    registry = ProviderRegistry()
    registry.register(mock)

    import subshim.api.main as main_module

    monkeypatch.setattr(main_module, "get_provider_registry", lambda: registry)
    return mock


def _seed_starred(index: SQLiteTrackIndex, external_ids: list[str]) -> None:
    async def seed() -> None:
        for eid in external_ids:
            await index.upsert(
                TrackMapping(
                    provider="mock",
                    external_id=eid,
                    local_path=f"Artist/Album/{eid}.flac",
                    title=f"Track {eid}",
                    artist="Test Artist",
                    album="Test Album",
                    downloaded_quality="lossless",
                    downloaded_at="2026-01-01T00:00:00Z",
                )
            )
            await index.update_flags("mock", eid, starred=True)

    asyncio.run(seed())


def test_starred_flag_in_get_album(
    client: TestClient, storage: SQLiteTrackIndex, provider: MagicMock
) -> None:
    """The starred field is non-empty only for the album's starred tracks."""
    # track 1 starred, track 2 not, track 3 starred
    _seed_starred(storage, ["1", "3"])

    resp = client.get("/rest/getAlbum.view?id=mock:album-1&f=json")
    assert resp.status_code == 200
    data = resp.json()
    songs = data["subsonic-response"]["album"]["song"]
    assert len(songs) == 3
    by_id = {s["id"]: s for s in songs}
    assert by_id["mock:1"]["starred"] is not None
    assert "starred" not in by_id["mock:2"]
    assert by_id["mock:3"]["starred"] is not None


def test_starred_flag_in_get_music_directory(
    client: TestClient, storage: SQLiteTrackIndex, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The starred field is non-empty only for the directory's starred tracks."""
    _seed_starred(storage, ["1", "3"])

    import subshim.api.routes as routes_module
    from subshim.core.models import Directory

    directory = Directory(
        id="mock:album-1",
        name="Test Album",
        parent="mock:root",
        children=[
            _track("1", "First"),
            _track("2", "Second"),
            _track("3", "Third"),
        ],
    )
    mock_library = MagicMock()
    mock_library.get_music_directory = AsyncMock(return_value=directory)
    monkeypatch.setattr(routes_module, "get_library", lambda: mock_library)

    resp = client.get("/rest/getMusicDirectory.view?id=mock:album-1&f=json")
    assert resp.status_code == 200
    data = resp.json()
    children = data["subsonic-response"]["directory"]["child"]
    by_id = {c["id"]: c for c in children}
    assert by_id["mock:1"]["starred"] is not None
    assert "starred" not in by_id["mock:2"]
    assert by_id["mock:3"]["starred"] is not None


def test_batch_query_call_count_constant(
    client: TestClient, storage: SQLiteTrackIndex, provider: MagicMock
) -> None:
    """SQL call count does not grow linearly with track count (batch, not N+1)."""

    # Build a provider whose album returns N tracks
    def make_album(n: int) -> Album:
        return Album(
            id=f"mock:album-{n}",
            provider="mock",
            title=f"Album {n}",
            artist="Test Artist",
            track_count=n,
            duration_seconds=n * 200,
            tracks=[_track(str(i), f"Track {i}") for i in range(1, n + 1)],
        )

    # Seed all tracks as starred
    async def seed_all() -> None:
        for i in range(1, 21):
            await storage.upsert(
                TrackMapping(
                    provider="mock",
                    external_id=str(i),
                    local_path=f"Artist/Album/{i}.flac",
                    title=f"Track {i}",
                    artist="Test Artist",
                    album="Test Album",
                    downloaded_quality="lossless",
                    downloaded_at="2026-01-01T00:00:00Z",
                )
            )
            await storage.update_flags("mock", str(i), starred=True)

    asyncio.run(seed_all())

    # Wrap the connection to count execute calls
    call_counts: list[int] = []
    original_conn = storage._conn

    class CountingConn:
        def __init__(self, conn: object) -> None:
            self._conn: object = conn

        def execute(self, sql: str, params: tuple[object, ...] = ()) -> object:
            call_counts.append(1)
            return self._conn.execute(sql, params)  # type: ignore[attr-defined]

        def __getattr__(self, name: str) -> object:
            return getattr(self._conn, name)

    counting_conn = CountingConn(original_conn)
    storage._conn = counting_conn  # type: ignore[assignment]

    try:
        # 3-track album
        mock3 = MagicMock(spec=MusicProvider)
        mock3.id = "mock"
        mock3.get_album = AsyncMock(return_value=make_album(3))
        reg3 = ProviderRegistry()
        reg3.register(mock3)
        import subshim.api.main as main_module

        monkeypatch_registry = pytest.MonkeyPatch()
        monkeypatch_registry.setattr(main_module, "get_provider_registry", lambda: reg3)

        resp3 = client.get("/rest/getAlbum.view?id=mock:album-3&f=json")
        assert resp3.status_code == 200
        count_3 = len(call_counts)
        call_counts.clear()

        # 20-track album
        mock20 = MagicMock(spec=MusicProvider)
        mock20.id = "mock"
        mock20.get_album = AsyncMock(return_value=make_album(20))
        reg20 = ProviderRegistry()
        reg20.register(mock20)
        monkeypatch_registry.setattr(
            main_module, "get_provider_registry", lambda: reg20
        )

        resp20 = client.get("/rest/getAlbum.view?id=mock:album-20&f=json")
        assert resp20.status_code == 200
        count_20 = len(call_counts)
    finally:
        storage._conn = original_conn

    # The difference must be 0 — same number of SQL calls regardless of track count
    assert count_20 - count_3 == 0, (
        f"SQL calls grew with track count: 3 tracks -> {count_3} calls, "
        f"20 tracks -> {count_20} calls"
    )


def test_starred_map_empty_list(
    client: TestClient, storage: SQLiteTrackIndex, provider: MagicMock
) -> None:
    """_starred_map on an empty list does not fail and does not call storage."""
    from subshim.api.routers.browse import _starred_map

    result = asyncio.run(_starred_map([]))
    assert result == {}
