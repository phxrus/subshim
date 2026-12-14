"""Tests for degraded upstream handling in get_artist_albums."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from subshim.api.main import get_app
from subshim.core.models import Album, Artist
from subshim.core.provider import MusicProvider, ProviderRegistry
from subshim.services.library import LibraryService
from subshim.storage.sqlite import SQLiteTrackIndex


@pytest.fixture
def app(monkeypatch: pytest.MonkeyPatch) -> Generator[FastAPI, None, None]:
    import subshim.api.main as main_module

    main_module._provider_registry = None
    main_module._storage = None
    main_module._library_service = None
    main_module._stream_service = None

    app = get_app()

    from subshim.api.auth import get_current_client

    app.dependency_overrides[get_current_client] = lambda: "testuser"
    yield app
    app.dependency_overrides.pop(get_current_client, None)
    main_module._provider_registry = None
    main_module._storage = None
    main_module._library_service = None
    main_module._stream_service = None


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


def _make_provider(
    get_album_list_side_effect: AsyncMock | None = None,
) -> MagicMock:
    """Create a mock provider with the given get_album_list behaviour."""
    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"
    provider.get_artist = AsyncMock(
        return_value=Artist(id="mock:artist:1", provider="mock", name="Test Artist")
    )
    if get_album_list_side_effect is not None:
        provider.get_album_list = AsyncMock(side_effect=get_album_list_side_effect)
    else:
        provider.get_album_list = AsyncMock(return_value=[])
    return provider


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Mock provider with no albums (a successful empty response)."""
    p = _make_provider()
    registry = ProviderRegistry()
    registry.register(p)

    import subshim.api.main as main_module

    main_module._provider_registry = registry
    return p


def test_provider_error_returns_api_error(
    client: TestClient, storage: SQLiteTrackIndex, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test A: the provider raises RuntimeError -> the API returns an error,
    not an empty list."""
    p = _make_provider(AsyncMock(side_effect=RuntimeError("upstream down")))
    registry = ProviderRegistry()
    registry.register(p)

    import subshim.api.main as main_module

    main_module._provider_registry = registry

    resp = client.get("/rest/getMusicDirectory.view?id=mock:artist:artist:1&f=json")
    assert resp.status_code == 200
    data = resp.json()["subsonic-response"]
    assert data["status"] == "failed"
    assert "error" in data
    assert data["error"]["code"] == 0
    assert "Upstream provider error" in data["error"]["message"]


def test_empty_list_is_not_degraded(
    client: TestClient, storage: SQLiteTrackIndex, provider: MagicMock
) -> None:
    """Test B: the provider returns [] without raising -> degraded=False,
    a successful response."""
    resp = client.get("/rest/getMusicDirectory.view?id=mock:artist:artist:1&f=json")
    assert resp.status_code == 200
    data = resp.json()["subsonic-response"]
    assert data["status"] == "ok"
    directory = data["directory"]
    assert directory["child"] == []


def test_albums_returned_healthy(
    client: TestClient, storage: SQLiteTrackIndex, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test C: the provider returns albums -> degraded=False, albums are present."""
    album = Album(
        id="mock:album:1",
        provider="mock",
        title="Test Album",
        artist="Test Artist",
        artist_id="mock:artist:1",
        year=2020,
        cover_url="cover.jpg",
        track_count=1,
        duration_seconds=180,
    )
    p = _make_provider(AsyncMock(return_value=[album]))
    registry = ProviderRegistry()
    registry.register(p)

    import subshim.api.main as main_module

    main_module._provider_registry = registry

    resp = client.get("/rest/getMusicDirectory.view?id=mock:artist:artist:1&f=json")
    assert resp.status_code == 200
    data = resp.json()["subsonic-response"]
    assert data["status"] == "ok"
    directory = data["directory"]
    subs = directory["child"]
    assert len(subs) == 1
    assert subs[0]["id"] == "mock:album:1"
    assert subs[0]["title"] == "Test Album"


def test_recovered_after_one_type_failure_is_not_degraded(
    client: TestClient, storage: SQLiteTrackIndex, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first type raises, the second returns an album -> ok, degraded=False."""
    album = Album(
        id="mock:album:1",
        provider="mock",
        title="Test Album",
        artist="Test Artist",
        artist_id="mock:artist:1",
        year=2020,
        cover_url="cover.jpg",
        track_count=1,
        duration_seconds=180,
    )

    async def flaky_album_list(
        list_type: str, *, size: int = 10, offset: int = 0
    ) -> list[Album]:
        if list_type == "alphabeticalByName":
            raise RuntimeError("first type fails")
        return [album]

    p = _make_provider(AsyncMock(side_effect=flaky_album_list))
    registry = ProviderRegistry()
    registry.register(p)

    import subshim.api.main as main_module

    main_module._provider_registry = registry

    resp = client.get("/rest/getMusicDirectory.view?id=mock:artist:artist:1&f=json")
    assert resp.status_code == 200
    data = resp.json()["subsonic-response"]
    assert data["status"] == "ok"
    directory = data["directory"]
    assert directory["child"][0]["id"] == "mock:album:1"


def test_first_type_fails_second_returns_empty_is_not_degraded(
    client: TestClient, storage: SQLiteTrackIndex, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first type raises, the second returns [] successfully -> ok,
    degraded=False, child empty."""

    async def flaky_album_list(
        list_type: str, *, size: int = 10, offset: int = 0
    ) -> list[Album]:
        if list_type == "alphabeticalByName":
            raise RuntimeError("first type fails")
        return []

    p = _make_provider(AsyncMock(side_effect=flaky_album_list))
    registry = ProviderRegistry()
    registry.register(p)

    import subshim.api.main as main_module

    main_module._provider_registry = registry

    resp = client.get("/rest/getMusicDirectory.view?id=mock:artist:artist:1&f=json")
    assert resp.status_code == 200
    data = resp.json()["subsonic-response"]
    assert data["status"] == "ok"
    directory = data["directory"]
    assert directory["child"] == []


def test_all_types_fail_is_degraded(
    client: TestClient, storage: SQLiteTrackIndex, monkeypatch: pytest.MonkeyPatch
) -> None:
    """All types raise an exception -> failed, code=0."""

    async def always_fail(
        list_type: str, *, size: int = 10, offset: int = 0
    ) -> list[Album]:
        raise RuntimeError("all types fail")

    p = _make_provider(AsyncMock(side_effect=always_fail))
    registry = ProviderRegistry()
    registry.register(p)

    import subshim.api.main as main_module

    main_module._provider_registry = registry

    resp = client.get("/rest/getMusicDirectory.view?id=mock:artist:artist:1&f=json")
    assert resp.status_code == 200
    data = resp.json()["subsonic-response"]
    assert data["status"] == "failed"
    assert "error" in data
    assert data["error"]["code"] == 0
    assert "Upstream provider error" in data["error"]["message"]


def test_service_level_degraded_flag() -> None:
    """Direct LibraryService check: degraded=True when the provider fails."""
    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"
    provider.get_artist = AsyncMock(
        return_value=Artist(id="mock:artist:1", provider="mock", name="Test Artist")
    )
    provider.get_album_list = AsyncMock(side_effect=RuntimeError("boom"))

    registry = ProviderRegistry()
    registry.register(provider)

    service = LibraryService(registry, storage=MagicMock())
    directory = asyncio.run(service.get_music_directory("mock:artist:1"))
    assert directory is not None
    assert directory.degraded is True
    assert directory.subdirectories == []


def test_service_level_healthy_no_degradation() -> None:
    """Direct LibraryService check: degraded=False on a successful response."""
    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"
    provider.get_artist = AsyncMock(
        return_value=Artist(id="mock:artist:1", provider="mock", name="Test Artist")
    )
    provider.get_album_list = AsyncMock(return_value=[])

    registry = ProviderRegistry()
    registry.register(provider)

    service = LibraryService(registry, storage=MagicMock())
    directory = asyncio.run(service.get_music_directory("mock:artist:1"))
    assert directory is not None
    assert directory.degraded is False
    assert directory.subdirectories == []
