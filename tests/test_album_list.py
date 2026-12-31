"""Tests for the getAlbumList/getAlbumList2 endpoints."""

from __future__ import annotations

import asyncio
import datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from xml.etree import ElementTree as ET

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from subshim.api.main import get_app
from subshim.api.models import album_entry_from_album
from subshim.core.models import Album, Quality, Track
from subshim.core.provider import (
    MusicProvider,
    ProviderFeature,
    ProviderRegistry,
    StreamHandle,
    UnsupportedOperation,
)
from subshim.providers.subsonic.models import to_album
from subshim.services.library import LibraryService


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


def _album(album_id: str, title: str) -> Album:
    return Album(
        id=f"mock:{album_id}",
        provider="mock",
        title=title,
        artist="Test Artist",
        artist_id=f"mock:artist-{album_id}",
        year=2020,
        genre="Rock",
        cover_url="cover.jpg",
        track_count=3,
        duration_seconds=600,
    )


def _patch_services(
    monkeypatch: pytest.MonkeyPatch, registry: ProviderRegistry
) -> None:
    import subshim.api.routes as routes_module

    monkeypatch.setattr(routes_module, "get_provider_registry", lambda: registry)
    monkeypatch.setattr(
        routes_module,
        "get_library",
        lambda: LibraryService(registry, MagicMock()),
    )


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Mock default provider returning two albums."""
    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"
    provider.get_album_list = AsyncMock(
        return_value=[_album("a1", "Album One"), _album("a2", "Album Two")]
    )

    registry = ProviderRegistry()
    registry.register(provider)
    _patch_services(monkeypatch, registry)
    return provider


def _register_provider(monkeypatch: pytest.MonkeyPatch, provider: MagicMock) -> None:
    registry = ProviderRegistry()
    registry.register(provider)
    _patch_services(monkeypatch, registry)


class _ClassYearProvider(MusicProvider):
    """Provider defining get_album_list_by_year on its class."""

    id = "mock"
    name = "Class Year Provider"
    capabilities = frozenset({ProviderFeature.ALBUM_LIST_BY_YEAR})

    def __init__(self) -> None:
        self.year_calls: list[dict[str, int | None]] = []

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Album | None:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        raise NotImplementedError

    async def get_album_list(
        self, list_type: str, *, size: int = 10, offset: int = 0
    ) -> list[Album]:
        raise AssertionError("legacy get_album_list must not be called")

    async def get_album_list_by_year(
        self,
        *,
        from_year: int | None = None,
        to_year: int | None = None,
        size: int = 10,
        offset: int = 0,
    ) -> list[Album]:
        self.year_calls.append(
            {
                "from_year": from_year,
                "to_year": to_year,
                "size": size,
                "offset": offset,
            }
        )
        return [_album("filtered", "Filtered Album")]


@pytest.fixture
def year_provider(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Fake provider declaring ALBUM_LIST_BY_YEAR."""
    provider = MagicMock()
    provider.id = "mock"
    provider.capabilities = frozenset({ProviderFeature.ALBUM_LIST_BY_YEAR})
    provider.get_album_list = AsyncMock(return_value=[_album("legacy", "Legacy Album")])
    provider.get_album_list_by_year = AsyncMock(
        return_value=[_album("filtered", "Filtered Album")]
    )
    _register_provider(monkeypatch, provider)
    return provider


@pytest.mark.parametrize(
    ("path", "container"),
    [
        ("/rest/getAlbumList", "albumList"),
        ("/rest/getAlbumList2", "albumList2"),
    ],
)
def test_album_list_returns_albums(
    client: TestClient, provider: MagicMock, path: str, container: str
) -> None:
    response = client.get(path)

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    albums = data[container]["album"]
    assert [a["name"] for a in albums] == ["Album One", "Album Two"]
    assert albums[0]["id"] == "mock:album:a1"
    assert albums[0]["artist"] == "Test Artist"
    assert albums[0]["artistId"] == "mock:artist:artist-a1"
    assert albums[0]["songCount"] == 3
    assert albums[0]["duration"] == 600
    provider.get_album_list.assert_awaited_once_with("newest", size=10, offset=0)


@pytest.mark.parametrize("path", ["/rest/getAlbumList", "/rest/getAlbumList2"])
def test_album_list_passes_params(
    client: TestClient, provider: MagicMock, path: str
) -> None:
    response = client.get(f"{path}?type=recent&size=5&offset=2")

    assert response.status_code == 200
    provider.get_album_list.assert_awaited_once_with("recent", size=5, offset=2)


@pytest.mark.parametrize("path", ["/rest/getAlbumList", "/rest/getAlbumList2"])
def test_album_list_unknown_type_returns_error(
    client: TestClient, provider: MagicMock, path: str
) -> None:
    response = client.get(f"{path}?type=bogus")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "failed"
    assert data["error"]["code"] == 10
    provider.get_album_list.assert_not_awaited()


@pytest.mark.parametrize(
    ("path", "container"),
    [
        ("/rest/getAlbumList", "albumList"),
        ("/rest/getAlbumList2", "albumList2"),
    ],
)
def test_album_list_accepts_by_year(
    client: TestClient, provider: MagicMock, path: str, container: str
) -> None:
    response = client.get(f"{path}?type=byYear")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    assert len(data[container]["album"]) == 2
    provider.get_album_list.assert_awaited_once_with("byYear", size=10, offset=0)


@pytest.mark.parametrize(
    ("path", "container"),
    [
        ("/rest/getAlbumList", "albumList"),
        ("/rest/getAlbumList2", "albumList2"),
    ],
)
@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_album_list_accepts_highest(
    client: TestClient,
    provider: MagicMock,
    path: str,
    container: str,
    response_format: str,
) -> None:
    response = client.get(
        path,
        params={"type": "highest", "size": 5, "offset": 1, "f": response_format},
    )

    assert response.status_code == 200
    if response_format == "json":
        body = response.json()["subsonic-response"]
        assert body["status"] == "ok"
        assert body[container]["album"][0]["name"] == "Album One"
    else:
        assert "<status>ok</status>" in response.text
        assert f"<{container}>" in response.text
    provider.get_album_list.assert_awaited_once_with("highest", size=5, offset=1)


@pytest.mark.parametrize(
    ("path", "container"),
    [
        ("/rest/getAlbumList", "albumList"),
        ("/rest/getAlbumList2", "albumList2"),
    ],
)
def test_by_year_forwards_bounds_when_capability_declared(
    client: TestClient,
    year_provider: MagicMock,
    path: str,
    container: str,
) -> None:
    response = client.get(
        path, params={"type": "byYear", "fromYear": 1990, "toYear": 1999}
    )

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert body[container]["album"][0]["name"] == "Filtered Album"
    year_provider.get_album_list_by_year.assert_awaited_once_with(
        from_year=1990, to_year=1999, size=10, offset=0
    )
    year_provider.get_album_list.assert_not_awaited()


@pytest.mark.parametrize(
    ("path", "container"),
    [
        ("/rest/getAlbumList", "albumList"),
        ("/rest/getAlbumList2", "albumList2"),
    ],
)
def test_by_year_defaults_bounds(
    client: TestClient,
    year_provider: MagicMock,
    path: str,
    container: str,
) -> None:
    response = client.get(path, params={"type": "byYear"})

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    year_provider.get_album_list_by_year.assert_awaited_once_with(
        from_year=2000,
        to_year=datetime.datetime.now(datetime.UTC).year,
        size=10,
        offset=0,
    )


def test_by_year_forwards_to_class_defined_method(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = _ClassYearProvider()
    registry = ProviderRegistry()
    registry.register(provider)
    _patch_services(monkeypatch, registry)

    response = client.get(
        "/rest/getAlbumList2",
        params={
            "type": "byYear",
            "fromYear": 1995,
            "toYear": 1996,
            "size": 3,
            "offset": 1,
        },
    )

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert body["albumList2"]["album"][0]["name"] == "Filtered Album"
    assert provider.year_calls == [
        {"from_year": 1995, "to_year": 1996, "size": 3, "offset": 1}
    ]


@pytest.mark.parametrize(
    ("path", "container"),
    [
        ("/rest/getAlbumList", "albumList"),
        ("/rest/getAlbumList2", "albumList2"),
    ],
)
def test_album_list_falls_through_empty_provider(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    container: str,
) -> None:
    empty = MagicMock(spec=MusicProvider)
    empty.id = "empty"
    empty.get_album_list = AsyncMock(return_value=[])
    second = MagicMock(spec=MusicProvider)
    second.id = "second"
    second.get_album_list = AsyncMock(return_value=[_album("b1", "Second Album")])

    registry = ProviderRegistry()
    registry.register(empty, default=True)
    registry.register(second, default=False)
    _patch_services(monkeypatch, registry)

    response = client.get(path)

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert [a["name"] for a in body[container]["album"]] == ["Second Album"]
    empty.get_album_list.assert_awaited_once_with("newest", size=10, offset=0)
    second.get_album_list.assert_awaited_once_with("newest", size=10, offset=0)


@pytest.mark.parametrize("path", ["/rest/getAlbumList", "/rest/getAlbumList2"])
@pytest.mark.parametrize(
    ("params", "expected_from", "expected_to"),
    [
        ({"fromYear": 0, "toYear": 0}, 0, 0),
        ({"fromYear": 2025, "toYear": 0}, 2025, 0),
        ({"fromYear": 2020}, 2020, datetime.datetime.now(datetime.UTC).year),
        ({"toYear": 1980}, 2000, 1980),
    ],
)
def test_by_year_passes_explicit_zero_and_reversed_bounds(
    client: TestClient,
    year_provider: MagicMock,
    path: str,
    params: dict[str, int],
    expected_from: int,
    expected_to: int,
) -> None:
    response = client.get(path, params={"type": "byYear", **params})

    assert response.status_code == 200
    year_provider.get_album_list_by_year.assert_awaited_once_with(
        from_year=expected_from, to_year=expected_to, size=10, offset=0
    )


@pytest.mark.parametrize("path", ["/rest/getAlbumList", "/rest/getAlbumList2"])
@pytest.mark.parametrize(
    "params",
    [
        {"type": "byYear", "fromYear": -1},
        {"type": "byYear", "toYear": -2},
        {"type": "byYear", "fromYear": "abc"},
        {"type": "byYear", "toYear": "1.5"},
    ],
)
def test_by_year_invalid_year_returns_code_10(
    client: TestClient,
    year_provider: MagicMock,
    path: str,
    params: dict[str, str | int],
) -> None:
    response = client.get(path, params=params)

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "failed"
    assert body["error"]["code"] == 10
    year_provider.get_album_list_by_year.assert_not_awaited()
    year_provider.get_album_list.assert_not_awaited()


@pytest.mark.parametrize("path", ["/rest/getAlbumList", "/rest/getAlbumList2"])
def test_year_bounds_ignored_for_non_by_year_types(
    client: TestClient, year_provider: MagicMock, path: str
) -> None:
    response = client.get(
        path,
        params={"type": "newest", "fromYear": -5, "toYear": 1999},
    )

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    year_provider.get_album_list.assert_awaited_once_with("newest", size=10, offset=0)
    year_provider.get_album_list_by_year.assert_not_awaited()


@pytest.mark.parametrize("path", ["/rest/getAlbumList", "/rest/getAlbumList2"])
def test_by_year_falls_back_without_capability(
    client: TestClient, provider: MagicMock, path: str
) -> None:
    response = client.get(
        path, params={"type": "byYear", "fromYear": 1990, "toYear": 1999}
    )

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    provider.get_album_list.assert_awaited_once_with("byYear", size=10, offset=0)


def test_to_album_without_songs_uses_album_fields() -> None:
    album = to_album(
        {
            "id": "42",
            "name": "No Songs",
            "songCount": 7,
            "duration": 1234,
            "year": 1999,
            "genre": "Jazz",
        },
        "mock",
    )

    assert album.track_count == 7
    assert album.duration_seconds == 1234
    assert album.title == "No Songs"
    assert album.tracks == []


def _mock_album_provider(
    provider_id: str,
    albums: list[Album] | None = None,
    *,
    error: Exception | None = None,
) -> MagicMock:
    provider = MagicMock(spec=MusicProvider)
    provider.id = provider_id
    if error is not None:
        provider.get_album_list = AsyncMock(side_effect=error)
    else:
        provider.get_album_list = AsyncMock(return_value=list(albums or []))
    return provider


@pytest.mark.parametrize(
    ("path", "container"),
    [
        ("/rest/getAlbumList", "albumList"),
        ("/rest/getAlbumList2", "albumList2"),
    ],
)
def test_album_list_uses_adr0034_participants_in_order(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    container: str,
) -> None:
    target = _mock_album_provider("target", [_album("t1", "Target Album")])
    excluded = _mock_album_provider("excluded", [_album("x1", "Excluded Album")])
    default = _mock_album_provider("default", [_album("d1", "Default Album")])
    unregistered = _mock_album_provider("unregistered", [_album("u1", "Unlisted")])

    registry = ProviderRegistry()
    registry.register(target, default=False, search_target=True)
    registry.register(excluded, default=False, search_target=False)
    registry.register(default, default=True, search_target=False)
    _patch_services(monkeypatch, registry)

    response = client.get(path)

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert [a["name"] for a in body[container]["album"]] == [
        "Target Album",
        "Default Album",
    ]
    target.get_album_list.assert_awaited_once_with("newest", size=10, offset=0)
    default.get_album_list.assert_awaited_once_with("newest", size=10, offset=0)
    excluded.get_album_list.assert_not_awaited()
    unregistered.get_album_list.assert_not_awaited()


def test_album_list_default_only_fallback(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    default = _mock_album_provider("default", [_album("d1", "Default Album")])
    registry = ProviderRegistry()
    registry.register(default, default=True, search_target=False)
    _patch_services(monkeypatch, registry)

    response = client.get("/rest/getAlbumList")

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert [a["name"] for a in body["albumList"]["album"]] == ["Default Album"]
    default.get_album_list.assert_awaited_once_with("newest", size=10, offset=0)


def test_album_list_no_provider_returns_empty(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_services(monkeypatch, ProviderRegistry())

    response = client.get("/rest/getAlbumList")

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert body["albumList"]["album"] == []


@pytest.mark.parametrize(
    ("path", "container"),
    [
        ("/rest/getAlbumList", "albumList"),
        ("/rest/getAlbumList2", "albumList2"),
    ],
)
def test_album_list_merges_dedupes_and_truncates(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    container: str,
) -> None:
    first = _mock_album_provider(
        "first", [_album("a1", "First"), _album("a2", "Second")]
    )
    second = _mock_album_provider(
        "second", [_album("a2", "Duplicate"), _album("b1", "Third")]
    )
    registry = ProviderRegistry()
    registry.register(first, default=True, search_target=True)
    registry.register(second, default=False, search_target=True)
    _patch_services(monkeypatch, registry)

    response = client.get(path, params={"size": 3, "offset": 1})

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert [a["name"] for a in body[container]["album"]] == [
        "First",
        "Third",
        "Second",
    ]
    first.get_album_list.assert_awaited_once_with("newest", size=3, offset=1)
    second.get_album_list.assert_awaited_once_with("newest", size=3, offset=1)


def test_album_list_truncates_to_size(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _mock_album_provider("first", [_album("a1", "A1"), _album("a2", "A2")])
    second = _mock_album_provider("second", [_album("b1", "B1"), _album("b2", "B2")])
    registry = ProviderRegistry()
    registry.register(first, default=True, search_target=True)
    registry.register(second, default=False, search_target=True)
    _patch_services(monkeypatch, registry)

    response = client.get("/rest/getAlbumList2", params={"size": 2, "offset": 1})

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert [a["name"] for a in body["albumList2"]["album"]] == ["A1", "B1"]
    first.get_album_list.assert_awaited_once_with("newest", size=2, offset=1)
    second.get_album_list.assert_awaited_once_with("newest", size=2, offset=1)


def test_album_list_interleaves_full_quota_providers(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _mock_album_provider(
        "first", [_album("a1", "A1"), _album("a2", "A2"), _album("a3", "A3")]
    )
    second = _mock_album_provider(
        "second", [_album("b1", "B1"), _album("b2", "B2"), _album("b3", "B3")]
    )
    registry = ProviderRegistry()
    registry.register(first, default=True, search_target=True)
    registry.register(second, default=False, search_target=True)
    _patch_services(monkeypatch, registry)

    response = client.get("/rest/getAlbumList2", params={"size": 4})

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert [a["name"] for a in body["albumList2"]["album"]] == [
        "A1",
        "B1",
        "A2",
        "B2",
    ]


def test_album_list_single_participant_keeps_provider_order(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    only = _mock_album_provider(
        "only",
        [_album("a2", "A2"), _album("a1", "A1"), _album("a2", "Duplicate")],
    )
    registry = ProviderRegistry()
    registry.register(only, default=True, search_target=True)
    _patch_services(monkeypatch, registry)

    response = client.get("/rest/getAlbumList", params={"size": 10})

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert [a["name"] for a in body["albumList"]["album"]] == ["A2", "A1"]


def test_album_list_random_merges_participant_slices(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _mock_album_provider("first", [_album("a1", "A1"), _album("a2", "A2")])
    second = _mock_album_provider(
        "second", [_album("a2", "Duplicate"), _album("b1", "B1")]
    )
    registry = ProviderRegistry()
    registry.register(first, default=True, search_target=True)
    registry.register(second, default=False, search_target=True)
    _patch_services(monkeypatch, registry)

    response = client.get(
        "/rest/getAlbumList", params={"type": "random", "size": 3, "offset": 0}
    )

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert [a["name"] for a in body["albumList"]["album"]] == ["A1", "B1", "A2"]
    first.get_album_list.assert_awaited_once_with("random", size=3, offset=0)
    second.get_album_list.assert_awaited_once_with("random", size=3, offset=0)


def test_album_list_fans_out_concurrently(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    active = 0
    max_active = 0

    def _fetcher(title: str) -> Any:
        async def fetch(*args: Any, **kwargs: Any) -> list[Album]:
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.02)
            active -= 1
            return [_album(title, title)]

        return fetch

    first = MagicMock(spec=MusicProvider)
    first.id = "first"
    first.get_album_list = AsyncMock(side_effect=_fetcher("a1"))
    second = MagicMock(spec=MusicProvider)
    second.id = "second"
    second.get_album_list = AsyncMock(side_effect=_fetcher("b1"))
    registry = ProviderRegistry()
    registry.register(first, default=True, search_target=True)
    registry.register(second, default=False, search_target=True)
    _patch_services(monkeypatch, registry)

    response = client.get("/rest/getAlbumList")

    assert response.status_code == 200
    assert response.json()["subsonic-response"]["status"] == "ok"
    assert max_active == 2


def test_album_list_partial_failure_returns_ok(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = _mock_album_provider("broken", error=RuntimeError("boom"))
    ok = _mock_album_provider("ok", [_album("ok1", "OK Album")])
    registry = ProviderRegistry()
    registry.register(broken, default=True, search_target=True)
    registry.register(ok, default=False, search_target=True)
    _patch_services(monkeypatch, registry)

    response = client.get("/rest/getAlbumList")

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert [a["name"] for a in body["albumList"]["album"]] == ["OK Album"]


def test_album_list_provider_timeout_is_skipped(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def slow(*args: Any, **kwargs: Any) -> list[Album]:
        await asyncio.sleep(0.5)
        return [_album("slow1", "Slow Album")]

    slow_provider = MagicMock(spec=MusicProvider)
    slow_provider.id = "slow"
    slow_provider.get_album_list = AsyncMock(side_effect=slow)
    fast = _mock_album_provider("fast", [_album("fast1", "Fast Album")])
    registry = ProviderRegistry()
    registry.register(fast, default=True, search_target=True)
    registry.register(slow_provider, default=False, search_target=True, timeout=0.01)
    _patch_services(monkeypatch, registry)

    response = client.get("/rest/getAlbumList")

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert [a["name"] for a in body["albumList"]["album"]] == ["Fast Album"]


@pytest.mark.parametrize(
    "error",
    [NotImplementedError("no album list"), UnsupportedOperation("no album list")],
)
def test_album_list_unsupported_provider_counts_as_empty(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    unsupported = _mock_album_provider("unsupported", error=error)
    ok = _mock_album_provider("ok", [_album("ok1", "OK Album")])
    registry = ProviderRegistry()
    registry.register(unsupported, default=True, search_target=True)
    registry.register(ok, default=False, search_target=True)
    _patch_services(monkeypatch, registry)

    response = client.get("/rest/getAlbumList")

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert [a["name"] for a in body["albumList"]["album"]] == ["OK Album"]


def test_album_list_only_unsupported_providers_returns_empty_ok(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _mock_album_provider("first", error=NotImplementedError("no list"))
    second = _mock_album_provider("second", error=UnsupportedOperation("no list"))
    registry = ProviderRegistry()
    registry.register(first, default=True, search_target=True)
    registry.register(second, default=False, search_target=True)
    _patch_services(monkeypatch, registry)

    response = client.get("/rest/getAlbumList")

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert body["albumList"]["album"] == []


@pytest.mark.parametrize("path", ["/rest/getAlbumList", "/rest/getAlbumList2"])
def test_album_list_all_fail_returns_failed_envelope(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
) -> None:
    first = _mock_album_provider("first", error=RuntimeError("first failed"))
    second = _mock_album_provider("second", error=TimeoutError("second timed out"))
    registry = ProviderRegistry()
    registry.register(first, default=True, search_target=True)
    registry.register(second, default=False, search_target=True)
    _patch_services(monkeypatch, registry)

    response = client.get(path)

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "failed"
    assert body["error"]["code"] == 0
    assert body["error"]["message"] == "No search provider available"


def test_album_list_by_year_mixed_capabilities(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    year = MagicMock()
    year.id = "year"
    year.capabilities = frozenset({ProviderFeature.ALBUM_LIST_BY_YEAR})
    year.get_album_list = AsyncMock(return_value=[_album("legacy", "Legacy Album")])
    year.get_album_list_by_year = AsyncMock(
        return_value=[_album("year1", "Year Album")]
    )
    plain = _mock_album_provider("plain", [_album("plain1", "Plain Album")])
    registry = ProviderRegistry()
    registry.register(year, default=True, search_target=True)
    registry.register(plain, default=False, search_target=True)
    _patch_services(monkeypatch, registry)

    response = client.get(
        "/rest/getAlbumList2",
        params={
            "type": "byYear",
            "fromYear": 1990,
            "toYear": 1999,
            "size": 4,
            "offset": 2,
        },
    )

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert [a["name"] for a in body["albumList2"]["album"]] == [
        "Year Album",
        "Plain Album",
    ]
    year.get_album_list_by_year.assert_awaited_once_with(
        from_year=1990, to_year=1999, size=4, offset=2
    )
    year.get_album_list.assert_not_awaited()
    plain.get_album_list.assert_awaited_once_with("byYear", size=4, offset=2)


@pytest.mark.parametrize(
    ("path", "container"),
    [
        ("/rest/getAlbumList", "albumList"),
        ("/rest/getAlbumList2", "albumList2"),
    ],
)
def test_album_list_bygenre_returns_empty_without_provider_call(
    client: TestClient,
    provider: MagicMock,
    path: str,
    container: str,
) -> None:
    response = client.get(path, params={"type": "byGenre"})

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert body[container]["album"] == []
    provider.get_album_list.assert_not_awaited()


@pytest.mark.parametrize(
    ("path", "container"),
    [
        ("/rest/getAlbumList", "albumList"),
        ("/rest/getAlbumList2", "albumList2"),
    ],
)
def test_aggregated_album_entries_emit_open_subsonic_fields_json_and_xml(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    container: str,
) -> None:
    first = _mock_album_provider("first", [_album("a1", "Album One")])
    second = _mock_album_provider("second", [_album("b1", "Album Two")])
    registry = ProviderRegistry()
    registry.register(first, default=True, search_target=True)
    registry.register(second, default=False, search_target=True)
    _patch_services(monkeypatch, registry)

    response = client.get(path)

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    albums = body[container]["album"]
    assert [a["name"] for a in albums] == ["Album One", "Album Two"]
    entry = albums[0]
    assert entry["album"] == "Album One"
    assert entry["title"] == "Album One"
    assert entry["parent"] == "mock:artist:artist-a1"
    assert entry["isDir"] is True
    assert entry["isVideo"] is False
    assert entry["artists"] == [{"id": "mock:artist:artist-a1", "name": "Test Artist"}]
    assert entry["song"] == []
    assert entry["created"] == "2020-01-01T00:00:00Z"

    xml_response = client.get(path, params={"f": "xml"})

    assert xml_response.status_code == 200
    root = ET.fromstring(xml_response.text)  # noqa: S314 - server XML
    xml_albums = root.findall(f"{container}/album")
    assert len(xml_albums) == 2
    xml_entry = xml_albums[0]
    assert xml_entry.findtext("name") == "Album One"
    assert xml_entry.findtext("album") == "Album One"
    assert xml_entry.findtext("title") == "Album One"
    assert xml_entry.findtext("parent") == "mock:artist:artist-a1"
    assert xml_entry.findtext("isDir") == "true"
    assert xml_entry.findtext("isVideo") == "false"
    assert xml_entry.findtext("artists/id") == "mock:artist:artist-a1"
    assert xml_entry.findtext("artists/name") == "Test Artist"
    assert xml_entry.findtext("created") == "2020-01-01T00:00:00Z"


@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_bygenre_album_entries_emit_open_subsonic_fields(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    response_format: str,
) -> None:
    provider = _mock_album_provider("mock", [_album("a1", "Rock Album")])
    registry = ProviderRegistry()
    registry.register(provider, default=True, search_target=True)
    _patch_services(monkeypatch, registry)
    params = {"type": "byGenre", "genre": "Rock", "f": response_format}

    response = client.get("/rest/getAlbumList2", params=params)

    assert response.status_code == 200
    if response_format == "json":
        body = response.json()["subsonic-response"]
        assert body["status"] == "ok"
        entry = body["albumList2"]["album"][0]
        assert entry["album"] == "Rock Album"
        assert entry["title"] == "Rock Album"
        assert entry["parent"] == "mock:artist:artist-a1"
        assert entry["isDir"] is True
        assert entry["isVideo"] is False
        assert entry["artists"] == [
            {"id": "mock:artist:artist-a1", "name": "Test Artist"}
        ]
        assert entry["song"] == []
    else:
        root = ET.fromstring(response.text)  # noqa: S314 - server XML
        xml_entry = root.find("albumList2/album")
        assert xml_entry is not None
        assert xml_entry.findtext("album") == "Rock Album"
        assert xml_entry.findtext("title") == "Rock Album"
        assert xml_entry.findtext("parent") == "mock:artist:artist-a1"
        assert xml_entry.findtext("isDir") == "true"
        assert xml_entry.findtext("isVideo") == "false"
        assert xml_entry.findtext("artists/id") == "mock:artist:artist-a1"
        assert xml_entry.findtext("artists/name") == "Test Artist"


def test_album_entry_without_artist_id_omits_parent_and_artists() -> None:
    album = Album(id="mock:a1", provider="mock", title="No Artist", track_count=1)

    dumped = album_entry_from_album(album).model_dump(
        mode="json", by_alias=True, exclude_none=True
    )

    assert dumped["album"] == "No Artist"
    assert dumped["title"] == "No Artist"
    assert dumped["artist"] == ""
    assert dumped["artistId"] == ""
    assert "parent" not in dumped
    assert dumped["artists"] == []
    assert dumped["song"] == []
    assert dumped["isDir"] is True
    assert dumped["isVideo"] is False
