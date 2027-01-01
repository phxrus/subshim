"""Tests for getGenres and getAlbumList2 type=byGenre."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from subshim.core.config import get_settings
from subshim.core.models import Album
from subshim.core.provider import MusicProvider, ProviderRegistry
from subshim.services.library import (
    GENRE_ALBUM_LIST_SIZE,
    GenreSummary,
    LibraryService,
    ProviderUnavailableError,
    aggregate_genres,
)


def _album(
    album_id: str,
    title: str,
    genre: str | None,
    *,
    track_count: int = 1,
) -> Album:
    return Album(
        id=f"mock:{album_id}",
        provider="mock",
        title=title,
        artist="Test Artist",
        genre=genre,
        track_count=track_count,
    )


def test_aggregate_genres_counts_sort_and_skips_missing() -> None:
    albums = [
        _album("a1", "Album 1", "Rock", track_count=3),
        _album("a2", "Album 2", "rock", track_count=2),
        _album("a3", "Album 3", "Jazz", track_count=1),
        _album("a4", "Album 4", "BLUES", track_count=4),
        _album("a5", "Album 5", None, track_count=9),
        _album("a6", "Album 6", "  ", track_count=9),
    ]

    assert aggregate_genres(albums) == [
        GenreSummary(value="Rock", song_count=5, album_count=2),
        GenreSummary(value="BLUES", song_count=4, album_count=1),
        GenreSummary(value="Jazz", song_count=1, album_count=1),
    ]


def test_aggregate_genres_tie_break_is_casefolded_value() -> None:
    albums = [
        _album("a1", "Album 1", "beta"),
        _album("a2", "Album 2", "Alpha"),
    ]

    assert [summary.value for summary in aggregate_genres(albums)] == [
        "Alpha",
        "beta",
    ]


class _MetadataCacheStorage:
    """In-memory metadata cache with a controllable clock for TTL tests."""

    def __init__(self) -> None:
        self.entries: dict[tuple[str, str, str], tuple[str, int]] = {}
        self.set_calls: list[tuple[str, str, str, str, int]] = []
        self.now = 0

    async def cache_get(
        self, provider: str, entity_type: str, external_id: str
    ) -> str | None:
        entry = self.entries.get((provider, entity_type, external_id))
        if entry is None:
            return None
        payload, expires_at = entry
        if expires_at <= self.now:
            return None
        return payload

    async def cache_set(
        self,
        provider: str,
        entity_type: str,
        external_id: str,
        payload: str,
        ttl_seconds: int,
    ) -> None:
        self.set_calls.append(
            (provider, entity_type, external_id, payload, ttl_seconds)
        )
        self.entries[(provider, entity_type, external_id)] = (
            payload,
            self.now + ttl_seconds,
        )


def _build_library(
    provider_call: AsyncMock,
    cache: _MetadataCacheStorage | None = None,
) -> tuple[LibraryService, _MetadataCacheStorage]:
    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"
    provider.get_album_list = provider_call
    registry = ProviderRegistry()
    registry.register(provider)
    storage_cache = cache if cache is not None else _MetadataCacheStorage()
    library = LibraryService(registry, cast(Any, storage_cache))
    return library, storage_cache


def _build_multi_provider_library(
    providers: list[tuple[str, AsyncMock]],
    cache: _MetadataCacheStorage | None = None,
) -> tuple[LibraryService, _MetadataCacheStorage]:
    registry = ProviderRegistry()
    for index, (provider_id, provider_call) in enumerate(providers):
        provider = MagicMock(spec=MusicProvider)
        provider.id = provider_id
        provider.get_album_list = provider_call
        registry.register(provider, default=index == 0)
    storage_cache = cache if cache is not None else _MetadataCacheStorage()
    library = LibraryService(registry, cast(Any, storage_cache))
    return library, storage_cache


def _patched_library(
    monkeypatch: pytest.MonkeyPatch,
    albums: list[Album],
) -> tuple[AsyncMock, _MetadataCacheStorage]:
    provider_call = AsyncMock(return_value=albums)
    library, storage_cache = _build_library(provider_call)
    import subshim.api.routes as routes_module

    monkeypatch.setattr(routes_module, "get_library", lambda: library)
    return provider_call, storage_cache


def test_get_genres_endpoint_json_and_xml(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    albums = [
        _album("a1", "Album 1", "Rock", track_count=3),
        _album("a2", "Album 2", "rock", track_count=2),
        _album("a3", "Album 3", "Jazz", track_count=1),
    ]
    provider_call, cache = _patched_library(monkeypatch, albums)

    response = client.get("/rest/getGenres.view")
    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert body["genres"]["genre"] == [
        {"value": "Rock", "songCount": 5, "albumCount": 2},
        {"value": "Jazz", "songCount": 1, "albumCount": 1},
    ]
    provider_call.assert_awaited_once_with(
        "alphabeticalByName", size=GENRE_ALBUM_LIST_SIZE, offset=0
    )

    xml_response = client.get("/rest/getGenres?f=xml")
    assert xml_response.status_code == 200
    assert "<subsonic-response" in xml_response.text
    assert "<value>Rock</value>" in xml_response.text
    assert "<songCount>5</songCount>" in xml_response.text
    assert "<albumCount>2</albumCount>" in xml_response.text
    assert "<value>Jazz</value>" in xml_response.text
    provider_call.assert_awaited_once_with(
        "alphabeticalByName", size=GENRE_ALBUM_LIST_SIZE, offset=0
    )
    assert len(cache.set_calls) == 1


def test_get_genres_empty_envelope_http_200(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider_call, cache = _patched_library(monkeypatch, [])

    response = client.get("/rest/getGenres")

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert body["genres"]["genre"] == []

    repeat = client.get("/rest/getGenres")
    assert repeat.status_code == 200
    assert repeat.json()["subsonic-response"]["genres"]["genre"] == []
    provider_call.assert_awaited_once_with(
        "alphabeticalByName", size=GENRE_ALBUM_LIST_SIZE, offset=0
    )
    assert len(cache.set_calls) == 1


@pytest.mark.asyncio
async def test_get_genres_caches_result_with_configured_ttl() -> None:
    albums = [
        _album("a1", "Album 1", "Rock", track_count=3),
        _album("a2", "Album 2", "Jazz", track_count=1),
    ]
    provider_call = AsyncMock(return_value=albums)
    library, cache = _build_library(provider_call)

    first = await library.get_genres()
    second = await library.get_genres()

    expected = [
        GenreSummary(value="Jazz", song_count=1, album_count=1),
        GenreSummary(value="Rock", song_count=3, album_count=1),
    ]
    assert first == expected
    assert second == expected
    provider_call.assert_awaited_once_with(
        "alphabeticalByName", size=GENRE_ALBUM_LIST_SIZE, offset=0
    )
    ttl = get_settings().storage.metadata_cache_ttl
    assert ttl > 0
    assert cache.set_calls == [
        (
            "__aggregate__",
            "genres",
            "all",
            '[{"value":"Jazz","song_count":1,"album_count":1},'
            '{"value":"Rock","song_count":3,"album_count":1}]',
            ttl,
        )
    ]


@pytest.mark.asyncio
async def test_get_genres_partial_provider_failure_not_cached_and_retries() -> None:
    recovered = Album(
        id="zvuk:a1",
        provider="zvuk",
        title="Album 1",
        artist="Test Artist",
        genre="Rock",
        track_count=3,
    )
    zvuk_call = AsyncMock(side_effect=[RuntimeError("boom"), [recovered]])
    yandex_call = AsyncMock(return_value=[])
    library, cache = _build_multi_provider_library(
        [("zvuk", zvuk_call), ("yandex", yandex_call)]
    )

    assert await library.get_genres() == []
    assert cache.set_calls == []

    expected = [GenreSummary(value="Rock", song_count=3, album_count=1)]
    assert await library.get_genres() == expected
    ttl = get_settings().storage.metadata_cache_ttl
    assert ttl > 0
    assert cache.set_calls == [
        (
            "__aggregate__",
            "genres",
            "all",
            '[{"value":"Rock","song_count":3,"album_count":1}]',
            ttl,
        )
    ]
    assert await library.get_genres() == expected
    assert zvuk_call.await_count == 2


@pytest.mark.asyncio
async def test_get_genres_all_providers_failed_raises_and_does_not_cache() -> None:
    zvuk_call = AsyncMock(side_effect=RuntimeError("zvuk down"))
    yandex_call = AsyncMock(side_effect=RuntimeError("yandex down"))
    library, cache = _build_multi_provider_library(
        [("zvuk", zvuk_call), ("yandex", yandex_call)]
    )

    with pytest.raises(ProviderUnavailableError) as exc_info:
        await library.get_genres()

    assert exc_info.value.provider_ids == ["zvuk", "yandex"]
    assert cache.set_calls == []


@pytest.mark.asyncio
async def test_get_genres_cache_hit_survives_service_restart() -> None:
    cache = _MetadataCacheStorage()
    first_provider_call = AsyncMock(
        return_value=[_album("a1", "Album 1", "Rock", track_count=2)]
    )
    first_library, _ = _build_library(first_provider_call, cache)
    first = await first_library.get_genres()

    second_provider_call = AsyncMock(
        return_value=[_album("a2", "Album 2", "Jazz", track_count=5)]
    )
    second_library, _ = _build_library(second_provider_call, cache)
    second = await second_library.get_genres()

    assert second == first == [GenreSummary(value="Rock", song_count=2, album_count=1)]
    second_provider_call.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_genres_cache_expires_and_refreshes() -> None:
    provider_call = AsyncMock(
        side_effect=[
            [_album("a1", "Album 1", "Rock")],
            [_album("a2", "Album 2", "Jazz")],
        ]
    )
    library, cache = _build_library(provider_call)
    ttl = get_settings().storage.metadata_cache_ttl
    assert ttl > 0

    assert await library.get_genres() == [
        GenreSummary(value="Rock", song_count=1, album_count=1)
    ]
    cache.now += ttl - 1
    assert await library.get_genres() == [
        GenreSummary(value="Rock", song_count=1, album_count=1)
    ]
    assert provider_call.await_count == 1

    cache.now += 1
    assert await library.get_genres() == [
        GenreSummary(value="Jazz", song_count=1, album_count=1)
    ]
    assert provider_call.await_count == 2
    assert len(cache.set_calls) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        "not-json",
        "{}",
        "[1]",
        '[{"value": 1, "song_count": 1, "album_count": 1}]',
        '[{"value": "Rock", "song_count": "1", "album_count": 1}]',
        '[{"value": "Rock", "song_count": true, "album_count": 1}]',
        '[{"value": "Rock", "song_count": 1, "album_count": "1"}]',
        '[{"value": "Rock", "song_count": 1, "album_count": false}]',
    ],
)
async def test_get_genres_invalid_cache_payload_is_refreshed(payload: str) -> None:
    provider_call = AsyncMock(
        return_value=[_album("a1", "Album 1", "Rock", track_count=2)]
    )
    library, cache = _build_library(provider_call)
    cache.entries[("__aggregate__", "genres", "all")] = (payload, 100)

    genres = await library.get_genres()

    assert genres == [GenreSummary(value="Rock", song_count=2, album_count=1)]
    provider_call.assert_awaited_once_with(
        "alphabeticalByName", size=GENRE_ALBUM_LIST_SIZE, offset=0
    )
    assert len(cache.set_calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("ttl", [0, -1])
async def test_get_genres_cache_disabled_when_ttl_nonpositive(
    monkeypatch: pytest.MonkeyPatch, ttl: int
) -> None:
    import subshim.services.library as library_module

    settings = SimpleNamespace(storage=SimpleNamespace(metadata_cache_ttl=ttl))
    monkeypatch.setattr(library_module, "get_settings", lambda: settings)
    provider_call = AsyncMock(
        return_value=[_album("a1", "Album 1", "Rock", track_count=2)]
    )
    library, cache = _build_library(provider_call)
    cache.entries[("__aggregate__", "genres", "all")] = (
        '[{"value":"Cached","song_count":9,"album_count":9}]',
        100,
    )

    genres = await library.get_genres()

    assert genres == [GenreSummary(value="Rock", song_count=2, album_count=1)]
    provider_call.assert_awaited_once_with(
        "alphabeticalByName", size=GENRE_ALBUM_LIST_SIZE, offset=0
    )
    assert cache.set_calls == []


def test_album_list2_bygenre_filters_case_insensitively(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    albums = [
        _album("a1", "Alpha", "Rock", track_count=3),
        _album("a2", "Beta", "rock", track_count=2),
        _album("a3", "Gamma", "Jazz", track_count=1),
        _album("a4", "No Genre", None),
    ]
    provider_call, _ = _patched_library(monkeypatch, albums)

    response = client.get(
        "/rest/getAlbumList2", params={"type": "byGenre", "genre": "ROCK"}
    )

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert [a["name"] for a in body["albumList2"]["album"]] == ["Alpha", "Beta"]
    provider_call.assert_awaited_once_with(
        "alphabeticalByName", size=GENRE_ALBUM_LIST_SIZE, offset=0
    )


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"size": 1, "offset": 1}, ["Beta"]),
        ({"size": 0}, []),
        ({"offset": 99}, []),
        ({"genre": "unknown"}, []),
        ({}, []),
    ],
)
def test_album_list2_bygenre_slicing_and_missing_genre(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    params: dict[str, str | int],
    expected: list[str],
) -> None:
    albums = [
        _album("a1", "Alpha", "Rock"),
        _album("a2", "Beta", "rock"),
        _album("a3", "Gamma", "Jazz"),
    ]
    _patched_library(monkeypatch, albums)
    query: dict[str, str | int] = {"type": "byGenre", **params}
    if params != {}:
        query.setdefault("genre", "rock")

    response = client.get("/rest/getAlbumList2", params=query)

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert [a["name"] for a in body["albumList2"]["album"]] == expected


def test_album_list2_bygenre_missing_genre_skips_provider(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider_call, _ = _patched_library(monkeypatch, [_album("a1", "Alpha", "Rock")])

    response = client.get("/rest/getAlbumList2", params={"type": "byGenre"})

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert body["albumList2"]["album"] == []
    provider_call.assert_not_awaited()
