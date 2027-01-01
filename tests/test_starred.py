"""Tests for the getStarred2 and getStarred endpoints."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Generator
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from subshim.api.main import get_app
from subshim.core.models import Album, Artist, Track
from subshim.core.provider import (
    MusicProvider,
    ProviderFeature,
    ProviderRegistry,
    SearchResult,
)
from subshim.core.storage import TrackMapping
from subshim.services.library import LibraryService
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


def _mapping(
    external_id: str, album_id: str | None = None, artist_id: str | None = None
) -> TrackMapping:
    return TrackMapping(
        provider="mock",
        external_id=external_id,
        local_path=f"Artist/Album/{external_id}.flac",
        title=f"Track {external_id}",
        artist="Test Artist",
        album="Test Album",
        album_id=album_id,
        artist_id=artist_id,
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
        await index.upsert(_mapping("1", album_id="album:1", artist_id="artist:1"))
        await index.upsert(_mapping("2", album_id="album:2", artist_id="artist:2"))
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


def test_star_unknown_track_does_not_create_tracks_row(
    client: TestClient, storage: SQLiteTrackIndex
) -> None:
    """Starring an unknown track stores only flags, never a partial tracks row."""
    response = client.get("/rest/star?id=mock:9")

    assert response.status_code == 200
    assert response.json()["subsonic-response"]["status"] == "ok"

    assert asyncio.run(storage.get("mock", "9")) is None
    assert asyncio.run(storage.count()) == 0
    assert storage._conn is not None
    flags = storage._conn.execute(
        "SELECT starred FROM track_flags WHERE provider = 'mock' AND external_id = '9'"
    ).fetchone()
    assert flags is not None
    assert flags["starred"] == 1

    starred = client.get("/rest/getStarred2").json()["subsonic-response"]
    assert [s["id"] for s in starred["starred2"]["song"]] == ["mock:9"]


def test_star_existing_track_keeps_path(
    client: TestClient, storage: SQLiteTrackIndex
) -> None:
    """Starring an existing track does not touch local_path/state."""
    _seed(storage)

    client.get("/rest/star?id=mock:2")

    record = asyncio.run(storage.get("mock", "2"))
    assert record is not None
    assert record.state == "tmp"
    assert record.local_path == "Artist/Album/2.flac"
    assert record.starred is True


def test_starred2_artist_id_format(
    client: TestClient,
    storage: SQLiteTrackIndex,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """getStarred2 returns artistId with the real ID from tracks:
    provider:artist:{artist_id}."""
    _seed(storage)

    import subshim.api.main as main_module
    from subshim.api.auth import get_current_client

    # The mock provider resolves the artist by the real ID (no provider:artist: prefix)
    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"
    provider.name = "Mock Provider"
    provider.get_artist = AsyncMock(
        return_value=Artist(
            id="mock:artist:artist:1", provider="mock", name="Test Artist"
        )
    )

    registry = main_module.get_provider_registry()
    registry.register(provider, default=True)

    app.dependency_overrides[get_current_client] = lambda: "testuser"

    response = client.get("/rest/getStarred2")
    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    artists = data["starred2"]["artist"]
    assert len(artists) == 1
    assert artists[0]["id"] == "mock:artist:artist:1"
    assert artists[0]["name"] == "Test Artist"


def test_starred2_artist_navigates_via_get_music_directory(
    client: TestClient,
    storage: SQLiteTrackIndex,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """artistId from getStarred2 goes through getMusicDirectory (not None)."""
    _seed(storage)

    import subshim.api.main as main_module
    from subshim.api.auth import get_current_client

    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"
    provider.name = "Mock Provider"
    provider.get_artist = AsyncMock(
        return_value=Artist(
            id="mock:artist:artist:1", provider="mock", name="Test Artist"
        )
    )
    provider.get_album_list = AsyncMock(return_value=[])

    registry = main_module.get_provider_registry()
    registry.register(provider, default=True)

    app.dependency_overrides[get_current_client] = lambda: "testuser"

    response = client.get("/rest/getStarred2")
    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    artist_id = data["starred2"]["artist"][0]["id"]

    dir_response = client.get(f"/rest/getMusicDirectory?id={artist_id}")
    assert dir_response.status_code == 200
    dir_data = dir_response.json()["subsonic-response"]
    assert dir_data["status"] == "ok"
    assert dir_data["directory"]["id"] == artist_id


def test_starred2_album_id_format(
    client: TestClient, storage: SQLiteTrackIndex, app: FastAPI
) -> None:
    """getStarred2 returns albumId with the real ID from tracks:
    provider:album:{album_id}."""
    _seed(storage)

    from subshim.api.auth import get_current_client

    app.dependency_overrides[get_current_client] = lambda: "testuser"

    response = client.get("/rest/getStarred2")
    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    albums = data["starred2"]["album"]
    assert len(albums) == 1
    assert albums[0]["id"] == "mock:album:album:1"
    assert albums[0]["name"] == "Test Album"


def test_starred2_album_navigates_via_get_music_directory(
    client: TestClient, storage: SQLiteTrackIndex, app: FastAPI
) -> None:
    """albumId from getStarred2 goes through getMusicDirectory (not None)."""
    _seed(storage)

    import subshim.api.main as main_module
    from subshim.api.auth import get_current_client

    # The mock provider resolves the album by the real ID
    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"
    provider.name = "Mock Provider"
    provider.get_album = AsyncMock(
        return_value=Album(
            id="mock:album:album:1",
            provider="mock",
            title="Test Album",
            artist_id="mock:artist:artist:1",
            tracks=[
                Track(
                    id="mock:1",
                    provider="mock",
                    title="Track 1",
                    artist="Test Artist",
                )
            ],
        )
    )

    registry = main_module.get_provider_registry()
    registry.register(provider, default=True)

    app.dependency_overrides[get_current_client] = lambda: "testuser"

    response = client.get("/rest/getStarred2")
    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    album_id = data["starred2"]["album"][0]["id"]

    dir_response = client.get(f"/rest/getMusicDirectory?id={album_id}")
    assert dir_response.status_code == 200
    dir_data = dir_response.json()["subsonic-response"]
    assert dir_data["status"] == "ok"
    assert dir_data["directory"]["id"] == album_id


def test_starred2_fallback_when_ids_null(
    client: TestClient, storage: SQLiteTrackIndex, app: FastAPI
) -> None:
    """If album_id/artist_id are NULL - the external ID is synthetic
    (a limitation of old rows)."""

    async def seed_null() -> None:
        await storage.upsert(
            _mapping("9")  # no album_id/artist_id
        )
        await storage.update_flags("mock", "9", starred=True)

    asyncio.run(seed_null())

    from subshim.api.auth import get_current_client

    app.dependency_overrides[get_current_client] = lambda: "testuser"

    response = client.get("/rest/getStarred2")
    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    artists = data["starred2"]["artist"]
    albums = data["starred2"]["album"]
    # Synthetic fallback: provider:name (no artist:/album: prefix inside)
    assert artists[0]["id"] == "mock:artist:mock:Test Artist"
    assert albums[0]["id"] == "mock:album:mock:Test Album"


def test_legacy_starred_has_artist_and_album_lists(
    client: TestClient, storage: SQLiteTrackIndex
) -> None:
    """Legacy getStarred also returns artist[] and album[]."""
    _seed(storage)

    response = client.get("/rest/getStarred")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    assert "artist" in data["starred"]
    assert "album" in data["starred"]
    assert "song" in data["starred"]
    assert [s["id"] for s in data["starred"]["song"]] == ["mock:1"]


def _starred_track(track_id: str, provider: str = "p1") -> Track:
    return Track(id=track_id, provider=provider, title=track_id, artist="Artist")


def _starred_provider(
    provider_id: str,
    tracks: list[Track] | None = None,
    *,
    error: Exception | None = None,
    delay: float = 0.0,
    barrier: asyncio.Event | None = None,
    expected: int = 1,
    started: list[str] | None = None,
    starred: bool = True,
) -> MusicProvider:
    provider = MagicMock(spec=MusicProvider)
    provider.id = provider_id
    provider.capabilities = (
        frozenset({ProviderFeature.STARRED}) if starred else frozenset()
    )

    async def _get_starred_all() -> SearchResult:
        if started is not None:
            started.append(provider_id)
            if barrier is not None and len(started) == expected:
                barrier.set()
        if barrier is not None:
            await asyncio.wait_for(barrier.wait(), timeout=0.5)
        if delay:
            await asyncio.sleep(delay)
        if error is not None:
            raise error
        return SearchResult(tracks=list(tracks or []))

    provider.get_starred_all = AsyncMock(side_effect=_get_starred_all)
    return cast(MusicProvider, provider)


def _starred_library(
    providers: list[MusicProvider],
    local: list[TrackMapping] | None = None,
) -> LibraryService:
    registry = ProviderRegistry()
    for index, provider in enumerate(providers):
        registry.register(provider, default=index == 0)
    storage = MagicMock()
    storage.list_starred = AsyncMock(return_value=local or [])
    storage.list_starred_albums = AsyncMock(return_value=[])
    storage.list_starred_artists = AsyncMock(return_value=[])
    return LibraryService(registry, cast(Any, storage))


async def test_get_starred_fans_out_concurrently_in_provider_order() -> None:
    started: list[str] = []
    barrier = asyncio.Event()
    p1 = _starred_provider(
        "p1",
        [_starred_track("p1:a"), _starred_track("p1:b")],
        delay=0.12,
        barrier=barrier,
        expected=3,
        started=started,
    )
    p2 = _starred_provider(
        "p2",
        [_starred_track("p1:b", "p2"), _starred_track("p2:c", "p2")],
        delay=0.06,
        barrier=barrier,
        expected=3,
        started=started,
    )
    p3 = _starred_provider(
        "p3",
        [_starred_track("p3:d", "p3")],
        delay=0.02,
        barrier=barrier,
        expected=3,
        started=started,
    )
    library = _starred_library([p1, p2, p3])

    started_at = time.perf_counter()
    result = await library.get_starred()
    elapsed = time.perf_counter() - started_at

    assert sorted(started) == ["p1", "p2", "p3"]
    assert elapsed < 0.35
    assert [t.id for t in result.tracks] == ["p1:a", "p1:b", "p2:c", "p3:d"]


async def test_get_starred_partial_failure_keeps_successful_and_local() -> None:
    failed = _starred_provider("failed", error=RuntimeError("boom"), delay=0.01)
    p1 = _starred_provider("p1", [_starred_track("p1:1")])
    p2 = _starred_provider("p2", [_starred_track("p2:1", "p2")], delay=0.05)
    library = _starred_library([p1, failed, p2], local=[_mapping("9")])

    result = await library.get_starred()

    assert [t.id for t in result.tracks] == ["p1:1", "p2:1", "mock:9"]


async def test_get_starred_all_providers_fail_returns_local_flags() -> None:
    p1 = _starred_provider("p1", error=RuntimeError("p1 down"))
    p2 = _starred_provider("p2", error=RuntimeError("p2 down"))
    library = _starred_library([p1, p2], local=[_mapping("9")])

    result = await library.get_starred()

    assert [t.id for t in result.tracks] == ["mock:9"]
    assert result.albums == []
    assert result.artists == []


async def test_get_starred_empty_participants_and_local_flags() -> None:
    started: list[str] = []
    plain = _starred_provider(
        "plain",
        error=AssertionError("non-STARRED provider must not be called"),
        started=started,
        starred=False,
    )
    with_local = _starred_library([plain], local=[_mapping("9")])

    result = await with_local.get_starred()

    assert [t.id for t in result.tracks] == ["mock:9"]
    assert started == []
    assert await _starred_library([]).get_starred() == SearchResult()
