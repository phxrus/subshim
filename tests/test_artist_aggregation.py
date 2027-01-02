"""Cross-provider getArtists/getAlbumArtists aggregation (ADR-0034)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock
from xml.etree import ElementTree as ET

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from subshim.core.circuit_breaker import (
    CircuitBreakerRegistry,
    Outcome,
    normalize_upstream_host,
)
from subshim.core.config import get_settings
from subshim.core.models import Album, Artist, Quality, StreamHandle, Track
from subshim.core.provider import MusicProvider, ProviderRegistry
from subshim.services.library import LibraryService, ProviderUnavailableError


class AggFakeProvider(MusicProvider):
    """Provider exposing a configurable get_all_artists implementation."""

    name = "AggFake"

    def __init__(
        self,
        provider_id: str,
        artists: list[Artist] | None = None,
        *,
        error: BaseException | None = None,
        delay: float = 0.0,
        base_url: str = "",
    ) -> None:
        self.id = provider_id  # type: ignore[misc]
        self._artists = artists or []
        self._error = error
        self._delay = delay
        self.base_url = base_url
        self.calls = 0

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Album | None:
        return None

    async def get_artist(self, artist_id: str) -> Artist | None:
        return None

    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        raise NotImplementedError

    async def get_all_artists(self) -> list[Artist]:
        self.calls += 1
        if self._delay:
            await asyncio.sleep(self._delay)
        if self._error is not None:
            raise self._error
        return list(self._artists)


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


def _artist(
    name: str,
    provider: str = "p1",
    *,
    external: str | None = None,
    roles: list[str] | None = None,
) -> Artist:
    external = external if external is not None else name
    return Artist(
        id=f"{provider}:{external}",
        provider=provider,
        name=name,
        roles=roles,
    )


def _library(
    *providers: AggFakeProvider,
    defaults: set[str] | None = None,
    search_targets: dict[str, bool] | None = None,
    timeouts: dict[str, float | None] | None = None,
    registry: ProviderRegistry | None = None,
    cache: _MetadataCacheStorage | None = None,
) -> LibraryService:
    registry = registry if registry is not None else ProviderRegistry()
    defaults = defaults or set()
    search_targets = search_targets or {}
    timeouts = timeouts or {}
    for provider in providers:
        registry.register(
            provider,
            default=provider.id in defaults,
            search_target=search_targets.get(provider.id, True),
            timeout=timeouts.get(provider.id),
        )
    storage_cache = cache if cache is not None else _MetadataCacheStorage()
    return LibraryService(registry, cast(Any, storage_cache))


def _names(indexes: list) -> list[str]:  # type: ignore[type-arg]
    return [artist.name for idx in indexes for artist in idx.artists]


def _ids(indexes: list) -> list[str]:  # type: ignore[type-arg]
    from subshim.core.models import canonical_entity_id

    return [
        canonical_entity_id(artist.id, "artist")
        for idx in indexes
        for artist in idx.artists
    ]


async def test_two_providers_merge_artists_and_album_artists() -> None:
    p1 = AggFakeProvider(
        "p1",
        [
            _artist("Alpha", "p1", roles=["albumartist"]),
            _artist("Beta", "p1", roles=["artist"]),
        ],
    )
    p2 = AggFakeProvider(
        "p2",
        [
            _artist("Gamma", "p2", roles=["albumartist"]),
            _artist("Delta", "p2"),
        ],
    )
    library = _library(p1, p2)

    all_artists = await library.get_artists()
    album_artists = await library.get_album_artists()

    assert _names(all_artists) == ["Alpha", "Beta", "Delta", "Gamma"]
    assert _ids(all_artists) == [
        "p1:artist:Alpha",
        "p1:artist:Beta",
        "p2:artist:Delta",
        "p2:artist:Gamma",
    ]
    assert _names(album_artists) == ["Alpha", "Delta", "Gamma"]
    assert p1.calls == 2
    assert p2.calls == 2


async def test_same_name_artists_stay_separate_with_provider_ids() -> None:
    p1 = AggFakeProvider(
        "p1",
        [
            _artist("Same", "p1", external="1"),
            _artist("Same", "p1", external="2"),
            _artist("Duplicate", "p1"),
            _artist("Duplicate again", "p1", external="Duplicate"),
        ],
    )
    p2 = AggFakeProvider("p2", [_artist("Same", "p2", external="9")])
    library = _library(p1, p2)

    indexes = await library.get_artists()

    assert _names(indexes) == ["Duplicate", "Same", "Same", "Same"]
    assert _ids(indexes) == [
        "p1:artist:Duplicate",
        "p1:artist:1",
        "p1:artist:2",
        "p2:artist:9",
    ]


async def test_duplicate_canonical_id_keeps_first_participant_occurrence() -> None:
    first = AggFakeProvider("p1", [_artist("First", "p1", external="1")])
    second = AggFakeProvider("p2", [_artist("Second", "p2", external="1")])
    # Force an identical canonical id across participants to verify that the
    # first occurrence in participant/config order wins.
    first._artists[0] = Artist(id="same:artist:1", provider="p1", name="First")
    second._artists[0] = Artist(id="same:artist:1", provider="p2", name="Second")
    library = _library(first, second)

    assert _names(await library.get_artists()) == ["First"]


async def test_album_artists_role_filter_per_provider_before_merge() -> None:
    p1 = AggFakeProvider(
        "p1",
        [
            _artist("P1 Album", "p1", roles=["albumartist"]),
            _artist("P1 Track", "p1", roles=["artist"]),
            _artist("P1 No Roles", "p1"),
        ],
    )
    p2 = AggFakeProvider(
        "p2",
        [
            _artist("P2 Album", "p2", roles=["AlbumArtist", "artist"]),
            _artist("P2 Track", "p2", roles=["maincredit"]),
            _artist("P2 Empty Roles", "p2", roles=[]),
        ],
    )
    library = _library(p1, p2)

    assert _names(await library.get_artists()) == [
        "P1 Album",
        "P1 No Roles",
        "P1 Track",
        "P2 Album",
        "P2 Empty Roles",
        "P2 Track",
    ]
    assert _names(await library.get_album_artists()) == [
        "P1 Album",
        "P1 No Roles",
        "P2 Album",
        "P2 Empty Roles",
    ]


async def test_album_artists_without_roles_matches_get_artists() -> None:
    p1 = AggFakeProvider("p1", [_artist("Alpha", "p1")])
    p2 = AggFakeProvider("p2", [_artist("Beta", "p2")])
    library = _library(p1, p2)

    assert _names(await library.get_album_artists()) == _names(
        await library.get_artists()
    )


async def test_participants_config_order_plus_default_in_position() -> None:
    a = AggFakeProvider("a", [_artist("A", "a")])
    b = AggFakeProvider("b", [_artist("B", "b")])
    c = AggFakeProvider("c", [_artist("C", "c")])
    d = AggFakeProvider("d", [_artist("D", "d")])
    library = _library(
        a,
        b,
        c,
        d,
        defaults={"b"},
        search_targets={"a": True, "b": False, "c": True, "d": False},
    )
    registry = library._registry

    assert [p.id for p in library._artist_participants()] == ["a", "b", "c"]
    assert _names(await library.get_artists()) == ["A", "B", "C"]
    assert d.calls == 0
    assert len(registry.all()) == 4


async def test_no_search_target_falls_back_to_default_only() -> None:
    first = AggFakeProvider("first", [_artist("First", "first")])
    default = AggFakeProvider("default", [_artist("Default", "default")])
    library = _library(
        first,
        default,
        defaults={"default"},
        search_targets={"first": False, "default": False},
    )

    assert _names(await library.get_artists()) == ["Default"]
    assert first.calls == 0
    assert default.calls == 1


async def test_default_search_target_is_not_called_twice() -> None:
    default = AggFakeProvider("default", [_artist("Only", "default")])
    library = _library(default, defaults={"default"})

    assert _names(await library.get_artists()) == ["Only"]
    assert default.calls == 1


async def test_unregistered_disabled_or_failed_provider_not_called() -> None:
    ok = AggFakeProvider("ok", [_artist("Ok", "ok")])
    disabled_or_failed = AggFakeProvider("disabled", [_artist("Ghost", "disabled")])
    library = _library(ok)

    assert _names(await library.get_artists()) == ["Ok"]
    assert ok.calls == 1
    assert disabled_or_failed.calls == 0


async def test_no_loaded_provider_returns_empty() -> None:
    library = LibraryService(ProviderRegistry(), MagicMock())

    assert await library.get_artists() == []
    assert await library.get_album_artists() == []


async def test_unimplemented_provider_contributes_empty_not_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subshim.services.library as library_module

    logger = MagicMock()
    monkeypatch.setattr(library_module, "logger", logger)

    p1 = AggFakeProvider("p1", error=NotImplementedError("no artists"))
    p2 = AggFakeProvider("p2", [_artist("Ok", "p2")])
    p3 = AggFakeProvider("p3", error=type("U", (NotImplementedError,), {})())
    library = _library(p1, p2, p3)

    assert _names(await library.get_artists()) == ["Ok"]
    logger.warning.assert_not_called()


async def test_all_unimplemented_providers_return_empty_status_ok() -> None:
    p1 = AggFakeProvider("p1", error=NotImplementedError("no artists"))
    p2 = AggFakeProvider("p2", error=NotImplementedError("no artists"))
    library = _library(p1, p2)

    assert await library.get_artists() == []
    assert await library.get_album_artists() == []


async def test_provider_runtime_failure_skipped_with_warning_partial_ok(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subshim.services.library as library_module

    logger = MagicMock()
    monkeypatch.setattr(library_module, "logger", logger)

    broken = AggFakeProvider("broken", error=RuntimeError("boom"))
    ok = AggFakeProvider("ok", [_artist("Ok", "ok")])
    library = _library(broken, ok)

    assert _names(await library.get_artists()) == ["Ok"]
    logger.warning.assert_called_once()


async def test_provider_timeout_skipped_with_warning_partial_ok(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subshim.services.library as library_module

    logger = MagicMock()
    monkeypatch.setattr(library_module, "logger", logger)

    slow = AggFakeProvider("slow", [_artist("Slow", "slow")], delay=0.2)
    fast = AggFakeProvider("fast", [_artist("Fast", "fast")])
    library = _library(slow, fast, timeouts={"slow": 0.01})

    assert _names(await library.get_artists()) == ["Fast"]
    logger.warning.assert_called_once()


async def test_all_providers_fail_raises_provider_unavailable() -> None:
    broken = AggFakeProvider("broken", error=RuntimeError("boom"))
    slow = AggFakeProvider("slow", [_artist("Slow", "slow")], delay=0.2)
    library = _library(broken, slow, timeouts={"slow": 0.01})

    with pytest.raises(ProviderUnavailableError) as exc_info:
        await library.get_artists()

    assert exc_info.value.provider_ids == ["broken", "slow"]

    with pytest.raises(ProviderUnavailableError):
        await library.get_album_artists()


async def test_open_breaker_skips_provider_without_calling_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subshim.services.library as library_module

    logger = MagicMock()
    monkeypatch.setattr(library_module, "logger", logger)

    breaker_registry = CircuitBreakerRegistry(
        enabled=True, failure_threshold=1, cooldown_seconds=30.0
    )
    registry = ProviderRegistry(breaker_registry=breaker_registry)
    open_provider = AggFakeProvider(
        "open", [_artist("Open", "open")], base_url="http://open.example:4533"
    )
    ok = AggFakeProvider("ok", [_artist("Ok", "ok")])
    library = _library(
        open_provider,
        ok,
        registry=registry,
    )
    host = normalize_upstream_host(open_provider.base_url)
    breaker = breaker_registry.breaker_for("open", host)
    assert breaker is not None
    lease, _ = breaker.admit()
    breaker.record(lease, Outcome.COUNTED_FAILURE)

    assert _names(await library.get_artists()) == ["Ok"]
    assert open_provider.calls == 0
    logger.warning.assert_called_once()


async def test_open_breaker_all_open_raises_provider_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subshim.services.library as library_module

    logger = MagicMock()
    monkeypatch.setattr(library_module, "logger", logger)

    breaker_registry = CircuitBreakerRegistry(
        enabled=True, failure_threshold=1, cooldown_seconds=30.0
    )
    registry = ProviderRegistry(breaker_registry=breaker_registry)
    only = AggFakeProvider("only", base_url="http://only.example:4533")
    library = _library(only, registry=registry)
    breaker = breaker_registry.breaker_for(
        "only", normalize_upstream_host(only.base_url)
    )
    assert breaker is not None
    lease, _ = breaker.admit()
    breaker.record(lease, Outcome.COUNTED_FAILURE)

    with pytest.raises(ProviderUnavailableError) as exc_info:
        await library.get_artists()

    assert exc_info.value.provider_ids == ["only"]
    assert only.calls == 0


async def test_fanout_runs_providers_concurrently() -> None:
    started: list[str] = []
    both_started = asyncio.Event()

    class SyncProvider(AggFakeProvider):
        async def get_all_artists(self) -> list[Artist]:
            started.append(self.id)
            if len(started) == 2:
                both_started.set()
            await asyncio.wait_for(both_started.wait(), timeout=0.5)
            return await super().get_all_artists()

    p1 = SyncProvider("p1", [_artist("One", "p1")])
    p2 = SyncProvider("p2", [_artist("Two", "p2")])
    library = _library(p1, p2)

    assert _names(await library.get_artists()) == ["One", "Two"]


async def test_ordering_letter_casefold_name_canonical_id() -> None:
    p2 = AggFakeProvider(
        "p2",
        [
            _artist("alpha", "p2"),
            _artist("!!!", "p2"),
            _artist("Beta", "p2"),
        ],
    )
    p1 = AggFakeProvider(
        "p1",
        [
            _artist("Alpha", "p1"),
            _artist("2Pac", "p1"),
            _artist("beta", "p1"),
        ],
    )
    library = _library(p1, p2)

    indexes = await library.get_artists()

    assert [idx.name for idx in indexes] == ["#", "A", "B"]
    assert _ids(indexes) == [
        "p2:artist:!!!",
        "p1:artist:2Pac",
        "p1:artist:Alpha",
        "p2:artist:alpha",
        "p1:artist:beta",
        "p2:artist:Beta",
    ]


@pytest.mark.parametrize(
    ("path", "container"),
    [
        ("/rest/getArtists", "artists"),
        ("/rest/getArtists.view", "artists"),
        ("/rest/getAlbumArtists", "albumArtists"),
        ("/rest/getAlbumArtists.view", "albumArtists"),
    ],
)
def test_router_aggregates_across_providers(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    container: str,
) -> None:
    import subshim.api.routes as routes_module

    p1 = AggFakeProvider(
        "p1",
        [
            _artist("Same", "p1", external="1", roles=["albumartist"]),
            _artist("Track Only", "p1", roles=["artist"]),
        ],
    )
    p2 = AggFakeProvider(
        "p2",
        [
            _artist("Same", "p2", external="2", roles=["albumartist"]),
            _artist("No Roles", "p2"),
        ],
    )
    library = _library(p1, p2)
    monkeypatch.setattr(routes_module, "get_library", lambda: library)

    response = TestClient(app).get(path)

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    body = data[container]
    assert body["index"]
    entries = [entry for index in body["index"] for entry in index.get("artist", [])]
    ids_by_name: dict[str, list[str]] = {}
    for entry in entries:
        ids_by_name.setdefault(entry["name"], []).append(entry["id"])
    if container == "albumArtists":
        assert body["ignoredArticles"] == ""
        assert set(ids_by_name) == {"Same", "No Roles"}
        assert ids_by_name["Same"] == [
            "p1:artist:1",
            "p2:artist:2",
        ]
    else:
        assert set(ids_by_name) == {"Same", "Track Only", "No Roles"}
        assert ids_by_name["Same"] == [
            "p1:artist:1",
            "p2:artist:2",
        ]


@pytest.mark.parametrize(
    "path",
    [
        "/rest/getArtists",
        "/rest/getArtists.view",
        "/rest/getAlbumArtists",
        "/rest/getAlbumArtists.view",
    ],
)
def test_router_all_fail_returns_failed_envelope(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
) -> None:
    import subshim.api.routes as routes_module

    library = _library(AggFakeProvider("broken", error=RuntimeError("down")))
    monkeypatch.setattr(routes_module, "get_library", lambda: library)

    response = TestClient(app).get(path)

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "failed"
    assert data["error"] == {
        "code": 0,
        "message": "No search provider available",
    }


def test_router_all_fail_xml_and_view_preserved(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subshim.api.routes as routes_module

    library = _library(AggFakeProvider("broken", error=RuntimeError("down")))
    monkeypatch.setattr(routes_module, "get_library", lambda: library)
    client = TestClient(app)

    for path in (
        "/rest/getArtists.view?f=xml",
        "/rest/getAlbumArtists.view?f=xml",
    ):
        response = client.get(path)
        assert response.status_code == 200
        root = ET.fromstring(response.content)  # noqa: S314 - server XML
        assert root.findtext("status") == "failed"
        error = root.find("error")
        assert error is not None
        assert error.findtext("code") == "0"


def test_router_xml_aggregation_preserved(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subshim.api.routes as routes_module

    p1 = AggFakeProvider("p1", [_artist("Alpha", "p1")])
    p2 = AggFakeProvider("p2", [_artist("Beta", "p2")])
    library = _library(p1, p2)
    monkeypatch.setattr(routes_module, "get_library", lambda: library)
    client = TestClient(app)

    response = client.get("/rest/getArtists.view?f=xml")

    assert response.status_code == 200
    root = ET.fromstring(response.content)  # noqa: S314 - server XML
    assert root.findtext("status") == "ok"
    names = [node.findtext("name") for node in root.findall("artists/index/artist")]
    assert names == ["Alpha", "Beta"]


async def test_get_artists_caches_result_with_configured_ttl() -> None:
    p1 = AggFakeProvider("p1", [_artist("Alpha", "p1", roles=["albumartist"])])
    p2 = AggFakeProvider("p2", [_artist("Beta", "p2")])
    cache = _MetadataCacheStorage()
    library = _library(p1, p2, cache=cache)

    first = await library.get_artists()
    second = await library.get_artists()

    assert first == second
    assert _names(second) == ["Alpha", "Beta"]
    assert p1.calls == 1
    assert p2.calls == 1
    ttl = get_settings().storage.metadata_cache_ttl
    assert ttl > 0
    assert cache.set_calls == [
        (
            "__aggregate__",
            "artists",
            "all",
            json.dumps(
                [
                    {
                        "name": "A",
                        "artists": [
                            {
                                "id": "p1:Alpha",
                                "provider": "p1",
                                "name": "Alpha",
                                "roles": ["albumartist"],
                            }
                        ],
                    },
                    {
                        "name": "B",
                        "artists": [
                            {
                                "id": "p2:Beta",
                                "provider": "p2",
                                "name": "Beta",
                            }
                        ],
                    },
                ],
                ensure_ascii=False,
                separators=(",", ":"),
            ),
            ttl,
        )
    ]


async def test_get_artists_and_album_artists_use_distinct_cache_keys() -> None:
    p1 = AggFakeProvider(
        "p1",
        [
            _artist("Alpha", "p1", roles=["albumartist"]),
            _artist("Track Only", "p1", roles=["artist"]),
        ],
    )
    p2 = AggFakeProvider(
        "p2",
        [
            _artist("Beta", "p2", roles=["AlbumArtist", "artist"]),
            _artist("No Roles", "p2"),
        ],
    )
    cache = _MetadataCacheStorage()
    library = _library(p1, p2, cache=cache)

    artists = await library.get_artists()
    album_artists = await library.get_album_artists()

    assert _names(artists) == ["Alpha", "Beta", "No Roles", "Track Only"]
    assert _names(album_artists) == ["Alpha", "Beta", "No Roles"]
    assert [call[:3] for call in cache.set_calls] == [
        ("__aggregate__", "artists", "all"),
        ("__aggregate__", "album_artists", "all"),
    ]
    assert _names(await library.get_artists()) == [
        "Alpha",
        "Beta",
        "No Roles",
        "Track Only",
    ]
    assert _names(await library.get_album_artists()) == ["Alpha", "Beta", "No Roles"]
    assert p1.calls == 2
    assert p2.calls == 2


async def test_get_artists_cache_hit_survives_service_restart() -> None:
    cache = _MetadataCacheStorage()
    first_provider = AggFakeProvider(
        "p1", [_artist("Alpha", "p1", roles=["albumartist"])]
    )
    first_library = _library(first_provider, cache=cache)
    first = await first_library.get_artists()

    second_provider = AggFakeProvider(
        "p1", [_artist("Changed", "p1", roles=["albumartist"])]
    )
    second_library = _library(second_provider, cache=cache)
    second = await second_library.get_artists()

    assert second == first
    assert _names(second) == ["Alpha"]
    assert second_provider.calls == 0


async def test_get_artists_cache_expires_and_refreshes() -> None:
    p1 = AggFakeProvider("p1", [_artist("Alpha", "p1")])
    cache = _MetadataCacheStorage()
    library = _library(p1, cache=cache)
    ttl = get_settings().storage.metadata_cache_ttl
    assert ttl > 0

    assert _names(await library.get_artists()) == ["Alpha"]
    p1._artists = [_artist("Beta", "p1")]
    cache.now += ttl - 1
    assert _names(await library.get_artists()) == ["Alpha"]
    assert p1.calls == 1

    cache.now += 1
    assert _names(await library.get_artists()) == ["Beta"]
    assert p1.calls == 2
    assert len(cache.set_calls) == 2


async def test_get_artists_partial_failure_not_cached_and_retries() -> None:
    broken = AggFakeProvider("broken", error=RuntimeError("boom"))
    ok = AggFakeProvider("ok", [_artist("Ok", "ok")])
    cache = _MetadataCacheStorage()
    library = _library(broken, ok, cache=cache)

    assert _names(await library.get_artists()) == ["Ok"]
    assert cache.set_calls == []

    broken._error = None
    broken._artists = [_artist("Recovered", "broken")]
    assert _names(await library.get_artists()) == ["Ok", "Recovered"]
    assert len(cache.set_calls) == 1
    assert broken.calls == 2
    assert ok.calls == 2

    assert _names(await library.get_artists()) == ["Ok", "Recovered"]
    assert broken.calls == 2
    assert ok.calls == 2


async def test_get_artists_all_providers_failed_raises_and_does_not_cache() -> None:
    p1 = AggFakeProvider("p1", error=RuntimeError("p1 down"))
    p2 = AggFakeProvider("p2", error=RuntimeError("p2 down"))
    cache = _MetadataCacheStorage()
    library = _library(p1, p2, cache=cache)

    for method in (library.get_artists, library.get_album_artists):
        with pytest.raises(ProviderUnavailableError) as exc_info:
            await method()
        assert exc_info.value.provider_ids == ["p1", "p2"]
    assert cache.set_calls == []


@pytest.mark.parametrize(
    "payload",
    [
        "not-json",
        "{}",
        "[1]",
        '[{"name": 1, "artists": []}]',
        '[{"name": "A", "artists": {}}]',
        '[{"name": "A", "artists": [1]}]',
        '[{"name": "A", "artists": [{"id": 1, "provider": "p1", "name": "Alpha"}]}]',
        (
            '[{"name": "A", "artists": [{"id": "p1:Alpha", "provider": "p1",'
            ' "name": "Alpha", "album_count": true}]}]'
        ),
        (
            '[{"name": "A", "artists": [{"id": "p1:Alpha", "provider": "p1",'
            ' "name": "Alpha", "roles": "albumartist"}]}]'
        ),
    ],
)
async def test_get_artists_invalid_cache_payload_is_refreshed(payload: str) -> None:
    p1 = AggFakeProvider("p1", [_artist("Alpha", "p1")])
    cache = _MetadataCacheStorage()
    cache.entries[("__aggregate__", "artists", "all")] = (payload, 100)
    library = _library(p1, cache=cache)

    assert _names(await library.get_artists()) == ["Alpha"]
    assert p1.calls == 1
    assert len(cache.set_calls) == 1


@pytest.mark.parametrize("ttl", [0, -1])
async def test_get_artists_cache_disabled_when_ttl_nonpositive(
    monkeypatch: pytest.MonkeyPatch, ttl: int
) -> None:
    import subshim.services.library as library_module

    settings = SimpleNamespace(storage=SimpleNamespace(metadata_cache_ttl=ttl))
    monkeypatch.setattr(library_module, "get_settings", lambda: settings)
    p1 = AggFakeProvider("p1", [_artist("Alpha", "p1")])
    cache = _MetadataCacheStorage()
    cache.entries[("__aggregate__", "artists", "all")] = (
        '[{"name": "C", "artists": [{"id": "p1:Cached", "provider": "p1",'
        ' "name": "Cached"}]}]',
        100,
    )
    library = _library(p1, cache=cache)

    assert _names(await library.get_artists()) == ["Alpha"]
    assert p1.calls == 1
    assert cache.set_calls == []


async def test_get_artists_cold_cache_miss_preserves_singleflight() -> None:
    p1 = AggFakeProvider("p1", [_artist("Alpha", "p1")], delay=0.05)
    library = _library(p1)

    first, second = await asyncio.gather(library.get_artists(), library.get_artists())

    assert _names(first) == ["Alpha"]
    assert _names(second) == ["Alpha"]
    assert p1.calls == 1


async def test_get_artists_music_folder_filter_bypasses_cache() -> None:
    p1 = AggFakeProvider("p1", [_artist("Alpha", "p1")])
    p2 = AggFakeProvider("p2", [_artist("Beta", "p2")])
    cache = _MetadataCacheStorage()
    library = _library(p1, p2, cache=cache)

    assert _names(await library.get_artists(music_folder_ids=["p1"])) == ["Alpha"]
    assert cache.set_calls == []

    assert _names(await library.get_artists()) == ["Alpha", "Beta"]
    assert len(cache.set_calls) == 1
