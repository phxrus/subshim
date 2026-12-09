"""End-to-end API smoke test: full app + fake provider (item 32.2)."""

from __future__ import annotations

import asyncio
from collections.abc import Generator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from smoke.fake_provider import STREAM_CHUNK, FakeProvider

from subshim.api.main import get_app
from subshim.core.provider import ProviderRegistry
from subshim.core.storage import TrackMapping
from subshim.storage.sqlite import SQLiteTrackIndex


@pytest.fixture
def fake_provider() -> FakeProvider:
    return FakeProvider()


@pytest.fixture
def app(
    api_storage: SQLiteTrackIndex,
    fake_provider: FakeProvider,
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[FastAPI, None, None]:
    """App with FakeProvider registered and auth overridden."""
    import subshim.api.main as main_module

    registry = ProviderRegistry()
    registry.register(fake_provider, default=True)

    monkeypatch.setattr(main_module, "_provider_registry", registry)
    monkeypatch.setattr(main_module, "_library_service", None)
    monkeypatch.setattr(main_module, "_stream_service", None)
    monkeypatch.setattr(main_module, "_storage", None)

    application = get_app()

    from subshim.api.auth import get_current_client

    application.dependency_overrides[get_current_client] = lambda: "testuser"
    try:
        yield application
    finally:
        application.dependency_overrides.clear()


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


def _params(**extra: str) -> dict[str, str]:
    """Subsonic client params; u/p/v/c/f accepted but ignored by the server."""
    params = {
        "u": "testuser",
        "p": "testpass",
        "v": "1.16.1",
        "c": "smoke",
        "f": "json",
    }
    params.update(extra)
    return params


def _seed_track(index: SQLiteTrackIndex, provider: FakeProvider) -> None:
    mapping = TrackMapping(
        provider="fake",
        external_id="track-1",
        local_path="",
        title=provider.track_1.title,
        artist=provider.track_1.artist,
        album=provider.track_1.album,
        duration_seconds=provider.track_1.duration_seconds,
        track_number=provider.track_1.track_number,
        downloaded_at="2026-01-01T00:00:00Z",
    )
    asyncio.run(index.upsert(mapping))


def test_full_api_smoke(
    client: TestClient,
    api_storage: SQLiteTrackIndex,
    fake_provider: FakeProvider,
) -> None:
    # 1. ping
    response = client.get("/rest/ping.view", params=_params())
    assert response.status_code == 200
    assert response.json()["subsonic-response"]["status"] == "ok"

    # 2. getMusicFolders
    response = client.get("/rest/getMusicFolders.view", params=_params())
    assert response.status_code == 200
    folders = response.json()["subsonic-response"]["musicFolders"]["musicFolder"]
    assert len(folders) >= 1
    assert folders[0]["id"] == "fake"
    assert folders[0]["name"] == "Fake Provider"

    # 3. getIndexes — structural check only: LibraryService.get_indexes is still a
    # stub returning [], artists stay empty until item 45 is implemented.
    response = client.get(
        "/rest/getIndexes.view", params=_params(musicFolderId=folders[0]["id"])
    )
    assert response.status_code == 200
    indexes = response.json()["subsonic-response"]["indexes"]
    assert isinstance(indexes["index"], list)

    # 4. search3
    response = client.get("/rest/search3.view", params=_params(query="Fake Song One"))
    assert response.status_code == 200
    songs = response.json()["subsonic-response"]["searchResult3"]["song"]
    assert songs[0]["id"] == fake_provider.track_1.id

    # 5. getAlbum
    response = client.get(
        "/rest/getAlbum.view", params=_params(id=fake_provider.album.id)
    )
    assert response.status_code == 200
    album = response.json()["subsonic-response"]["album"]
    assert len(album["song"]) == 2
    assert album["song"][0]["coverArt"] == fake_provider.track_1.cover_url

    # 6. stream
    response = client.get(
        "/rest/stream.view",
        params=_params(id=fake_provider.track_1.id, maxBitRate="0"),
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("audio/")
    assert len(response.content) >= len(STREAM_CHUNK)

    # 7. getCoverArt
    cover_id = fake_provider.track_1.cover_url
    assert cover_id is not None
    response = client.get("/rest/getCoverArt.view", params=_params(id=cover_id))
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content.startswith(b"\x89PNG")

    # 8. scrobble (track must exist in storage for play_count to increment)
    _seed_track(api_storage, fake_provider)
    response = client.get(
        "/rest/scrobble.view",
        params=_params(id=fake_provider.track_1.id, submission="true"),
    )
    assert response.status_code == 200
    assert response.json()["subsonic-response"]["status"] == "ok"
    stored = asyncio.run(api_storage.get("fake", "track-1"))
    assert stored is not None
    assert stored.play_count == 1

    # 9. error path: getAlbum with unknown id -> code 70 (not found)
    response = client.get("/rest/getAlbum.view", params=_params(id="does-not-exist"))
    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "failed"
    assert data["error"]["code"] == 70
