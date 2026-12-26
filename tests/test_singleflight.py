from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

from subshim.core.metadata_allowlist import (
    NEGATIVE_CACHE_OPERATIONS,
    SINGLEFLIGHT_OPERATIONS,
)
from subshim.core.metrics import Metrics, use_metrics
from subshim.core.models import Album, Artist, Quality, StreamHandle, Track
from subshim.core.provider import MusicProvider, ProviderRegistry
from subshim.core.singleflight import Singleflight, call_metadata
from subshim.core.storage import TrackIndex
from subshim.services.library import LibraryService

_EXPECTED_OPERATIONS = frozenset(
    {
        "search",
        "search_all",
        "search_page",
        "get_all_artists",
        "get_track",
        "get_album",
        "get_artist",
        "get_album_list",
        "get_album_list_by_year",
        "get_random_songs",
        "get_songs_by_genre",
        "get_similar_songs",
        "get_playlists",
        "get_playlist",
        "get_lyrics",
        "get_starred",
        "get_starred_all",
        "get_library_last_modified",
    }
)

_FORBIDDEN_OPERATIONS = {
    "open_stream",
    "get_cover",
    "write_track",
    "delete_track",
    "create_playlist",
    "update_playlist",
    "delete_playlist",
    "star",
    "unstar",
    "star_album",
    "unstar_album",
    "star_artist",
    "unstar_artist",
    "set_rating",
    "scrobble",
    "close",
}


class _FakeMetadataProvider(MusicProvider):
    id = "fake"
    name = "Fake"

    def __init__(self) -> None:
        self.calls = 0
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_artist(self, artist_id: str) -> Artist | None:
        return None

    async def get_album(self, album_id: str) -> Album | None:
        self.calls += 1
        self.started.set()
        await self.release.wait()
        return Album(
            id=f"{self.id}:{album_id}",
            provider=self.id,
            title=f"Album {album_id}",
        )

    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        raise NotImplementedError


def test_allowlists_cover_only_read_only_metadata_operations() -> None:
    assert SINGLEFLIGHT_OPERATIONS == _EXPECTED_OPERATIONS
    assert NEGATIVE_CACHE_OPERATIONS == _EXPECTED_OPERATIONS
    assert isinstance(SINGLEFLIGHT_OPERATIONS, frozenset)
    assert isinstance(NEGATIVE_CACHE_OPERATIONS, frozenset)
    assert SINGLEFLIGHT_OPERATIONS.isdisjoint(_FORBIDDEN_OPERATIONS)
    assert NEGATIVE_CACHE_OPERATIONS.isdisjoint(_FORBIDDEN_OPERATIONS)


def test_provider_registry_accepts_custom_singleflight() -> None:
    singleflight = Singleflight()
    registry = ProviderRegistry(singleflight=singleflight)

    assert registry.singleflight is singleflight
    assert isinstance(ProviderRegistry().singleflight, Singleflight)


async def test_concurrent_identical_calls_share_one_provider_call() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    joined = asyncio.Event()
    joined_operations: list[str] = []
    calls = 0

    def on_join(operation: str) -> None:
        joined_operations.append(operation)
        joined.set()

    async def call() -> str:
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        return "album"

    singleflight = Singleflight(on_join=on_join)
    leader = asyncio.create_task(
        singleflight.run("get_album", provider_id="p", args=("a1",), call=call)
    )
    await started.wait()
    assert singleflight.inflight_count == 1

    waiter = asyncio.create_task(
        singleflight.run("get_album", provider_id="p", args=("a1",), call=call)
    )
    await asyncio.wait_for(joined.wait(), timeout=1)
    assert singleflight.inflight_count == 1

    release.set()
    assert await leader == "album"
    assert await waiter == "album"
    assert calls == 1
    assert joined_operations == ["get_album"]
    assert singleflight.inflight_count == 0


async def test_call_key_normalizes_kwargs_and_isolates_distinct_keys() -> None:
    token = object()
    started = asyncio.Event()
    release = asyncio.Event()
    joined = asyncio.Event()
    calls = 0

    async def slow() -> int:
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        return 1

    singleflight = Singleflight(on_join=lambda _operation: joined.set())
    args = ([1, {"a": True}], {2, 3}, None, b"x", 1.5, token)
    first = asyncio.create_task(
        singleflight.run(
            "get_album",
            provider_id="p",
            args=args,
            kwargs={"limit": 5, "meta": {"b": 2, "a": 1}},
            call=slow,
        )
    )
    await started.wait()
    second = asyncio.create_task(
        singleflight.run(
            "get_album",
            provider_id="p",
            args=args,
            kwargs={"meta": {"a": 1, "b": 2}, "limit": 5},
            call=slow,
        )
    )
    await asyncio.wait_for(joined.wait(), timeout=1)
    release.set()

    normalized_results = await asyncio.gather(first, second)
    assert normalized_results[0] == normalized_results[1] == 1
    assert calls == 1

    distinct_calls = 0

    async def fast() -> int:
        nonlocal distinct_calls
        distinct_calls += 1
        return distinct_calls

    results = await asyncio.gather(
        singleflight.run("get_album", provider_id="p", call=fast),
        singleflight.run("get_album", provider_id="other", call=fast),
        singleflight.run("get_artist", provider_id="p", call=fast),
        singleflight.run("get_album", provider_id="p", args=("a2",), call=fast),
        singleflight.run(
            "get_album",
            provider_id="p",
            kwargs={"limit": 1},
            call=fast,
        ),
    )
    assert distinct_calls == 5
    assert sorted(results) == [1, 2, 3, 4, 5]


async def test_unhashable_argument_falls_back_to_repr_key() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    joined = asyncio.Event()
    calls = 0

    async def call() -> str:
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        return "ok"

    singleflight = Singleflight(on_join=lambda _operation: joined.set())
    first = asyncio.create_task(
        singleflight.run(
            "get_album",
            provider_id="p",
            args=(bytearray(b"x"),),
            call=call,
        )
    )
    await started.wait()
    second = asyncio.create_task(
        singleflight.run(
            "get_album",
            provider_id="p",
            args=(bytearray(b"x"),),
            call=call,
        )
    )
    await asyncio.wait_for(joined.wait(), timeout=1)
    release.set()

    repr_results = await asyncio.gather(first, second)
    assert repr_results[0] == repr_results[1] == "ok"
    assert calls == 1


async def test_failure_propagates_to_all_waiters_and_is_not_cached() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    joined = asyncio.Event()
    calls = 0

    async def failing() -> str:
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        raise ValueError("provider failed")

    singleflight = Singleflight(on_join=lambda _operation: joined.set())
    first = asyncio.create_task(
        singleflight.run("get_album", provider_id="p", args=("a1",), call=failing)
    )
    await started.wait()
    second = asyncio.create_task(
        singleflight.run("get_album", provider_id="p", args=("a1",), call=failing)
    )
    await asyncio.wait_for(joined.wait(), timeout=1)
    release.set()

    results = await asyncio.gather(first, second, return_exceptions=True)
    assert isinstance(results[0], ValueError)
    assert isinstance(results[1], ValueError)
    assert str(results[0]) == "provider failed"
    assert singleflight.inflight_count == 0

    async def fresh() -> str:
        return "fresh"

    assert (
        await singleflight.run("get_album", provider_id="p", args=("a1",), call=fresh)
        == "fresh"
    )


async def test_cancelled_waiter_does_not_cancel_shared_call() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    joined = asyncio.Event()
    calls = 0

    async def slow() -> str:
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        return "ok"

    singleflight = Singleflight(on_join=lambda _operation: joined.set())
    leader = asyncio.create_task(
        singleflight.run("get_album", provider_id="p", args=("a1",), call=slow)
    )
    await started.wait()
    waiter = asyncio.create_task(
        singleflight.run("get_album", provider_id="p", args=("a1",), call=slow)
    )
    await asyncio.wait_for(joined.wait(), timeout=1)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter

    assert not leader.done()
    assert singleflight.inflight_count == 1
    release.set()
    assert await leader == "ok"
    assert calls == 1
    assert singleflight.inflight_count == 0


async def test_wait_for_timeout_leaves_shared_call_running() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    joined = asyncio.Event()
    calls = 0

    async def slow() -> str:
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        return "ok"

    singleflight = Singleflight(on_join=lambda _operation: joined.set())
    leader = asyncio.create_task(
        singleflight.run("get_album", provider_id="p", args=("a1",), call=slow)
    )
    await started.wait()

    async def wait_once() -> str:
        return await singleflight.run(
            "get_album", provider_id="p", args=("a1",), call=slow
        )

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(wait_once(), timeout=0.01)
    assert singleflight.inflight_count == 1
    release.set()
    assert await leader == "ok"
    assert calls == 1


async def test_cancelled_shared_call_propagates_and_cleans_up() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    joined = asyncio.Event()

    async def cancelled() -> str:
        started.set()
        await release.wait()
        raise asyncio.CancelledError

    singleflight = Singleflight(on_join=lambda _operation: joined.set())
    first = asyncio.create_task(
        singleflight.run("get_album", provider_id="p", args=("a1",), call=cancelled)
    )
    await started.wait()
    second = asyncio.create_task(
        singleflight.run("get_album", provider_id="p", args=("a1",), call=cancelled)
    )
    await asyncio.wait_for(joined.wait(), timeout=1)
    release.set()

    results = await asyncio.gather(first, second, return_exceptions=True)
    assert all(isinstance(result, asyncio.CancelledError) for result in results)
    await asyncio.sleep(0)
    assert singleflight.inflight_count == 0


async def test_non_allowlisted_operation_is_not_coalesced() -> None:
    both_started = asyncio.Event()
    release = asyncio.Event()
    join_operations: list[str] = []
    calls = 0

    async def call() -> int:
        nonlocal calls
        calls += 1
        current = calls
        if calls == 2:
            both_started.set()
        await release.wait()
        return current

    singleflight = Singleflight(on_join=join_operations.append)
    first = asyncio.create_task(
        singleflight.run("write_track", provider_id="p", args=("t1",), call=call)
    )
    second = asyncio.create_task(
        singleflight.run("write_track", provider_id="p", args=("t1",), call=call)
    )
    await asyncio.wait_for(both_started.wait(), timeout=1)
    assert singleflight.inflight_count == 0
    assert join_operations == []

    release.set()
    assert sorted(await asyncio.gather(first, second)) == [1, 2]
    assert calls == 2


async def test_completed_calls_are_not_cached() -> None:
    calls = 0

    async def call() -> int:
        nonlocal calls
        calls += 1
        return calls

    singleflight = Singleflight()
    assert (
        await singleflight.run("get_album", provider_id="p", args=("a1",), call=call)
        == 1
    )
    assert (
        await singleflight.run("get_album", provider_id="p", args=("a1",), call=call)
        == 2
    )
    assert calls == 2
    assert singleflight.inflight_count == 0


async def test_call_metadata_coalesces_through_registry_singleflight() -> None:
    provider = _FakeMetadataProvider()
    registry = ProviderRegistry()
    registry.register(provider)
    joined = asyncio.Event()
    registry.singleflight.on_join = lambda _operation: joined.set()

    first = asyncio.create_task(call_metadata(registry, provider, "get_album", "a1"))
    await provider.started.wait()
    second = asyncio.create_task(call_metadata(registry, provider, "get_album", "a1"))
    await asyncio.wait_for(joined.wait(), timeout=1)

    provider.release.set()
    first_result, second_result = await asyncio.gather(first, second)
    assert provider.calls == 1
    assert first_result == second_result
    assert isinstance(first_result, Album)
    assert first_result.id == "fake:a1"


async def test_coalesced_join_records_metric_without_on_join_hook() -> None:
    """Regression (1.5.1 D-4): a default registry counts coalesced followers."""
    provider = _FakeMetadataProvider()
    registry = ProviderRegistry()
    registry.register(provider)
    assert registry.singleflight.on_join is None
    metrics = Metrics(enabled=True)
    assert metrics.registry is not None

    def coalesced_count() -> float:
        assert metrics.registry is not None
        value = metrics.registry.get_sample_value(
            "subshim_singleflight_coalesced_total", {"operation": "get_album"}
        )
        return float(value or 0.0)

    with use_metrics(metrics):
        first = asyncio.create_task(
            call_metadata(registry, provider, "get_album", "a1")
        )
        await provider.started.wait()
        second = asyncio.create_task(
            call_metadata(registry, provider, "get_album", "a1")
        )
        # Wait until the second caller has joined the in-flight call before
        # releasing the leader; the registry has no on_join hook, so the
        # coalesced metric is the join signal.
        for _ in range(100):
            if coalesced_count() == 1.0:
                break
            await asyncio.sleep(0)
        assert coalesced_count() == 1.0

        provider.release.set()
        first_result, second_result = await asyncio.gather(first, second)

    assert provider.calls == 1
    assert isinstance(first_result, Album)
    assert second_result == first_result
    assert coalesced_count() == 1.0


async def test_call_metadata_falls_back_without_real_singleflight() -> None:
    provider = _FakeMetadataProvider()
    provider.release.set()

    class _StringSingleflightRegistry:
        singleflight = "not a Singleflight"

    album = await call_metadata(None, provider, "get_album", "a1")
    assert isinstance(album, Album)
    assert album.id == "fake:a1"

    album2 = await call_metadata(object(), provider, "get_album", "a2")
    assert isinstance(album2, Album)
    assert album2.id == "fake:a2"

    album3 = await call_metadata(
        _StringSingleflightRegistry(), provider, "get_album", "a3"
    )
    assert isinstance(album3, Album)
    assert album3.id == "fake:a3"
    assert provider.calls == 3


async def test_library_get_album_coalesces_concurrent_identical_lookups() -> None:
    provider = _FakeMetadataProvider()
    registry = ProviderRegistry()
    registry.register(provider)
    storage = MagicMock(spec=TrackIndex)
    library = LibraryService(provider_registry=registry, storage=storage)
    joined = asyncio.Event()
    registry.singleflight.on_join = lambda _operation: joined.set()

    first = asyncio.create_task(library.get_album("fake:a1"))
    await provider.started.wait()
    second = asyncio.create_task(library.get_album("fake:a1"))
    await asyncio.wait_for(joined.wait(), timeout=1)
    assert registry.singleflight.inflight_count == 1

    provider.release.set()
    first_result, second_result = await asyncio.gather(first, second)
    assert provider.calls == 1
    assert isinstance(first_result, Album)
    assert first_result.id == "fake:a1"
    assert second_result == first_result
    assert registry.singleflight.inflight_count == 0


async def test_library_get_album_does_not_coalesce_different_ids() -> None:
    provider = _FakeMetadataProvider()
    provider.release.set()
    registry = ProviderRegistry()
    registry.register(provider)
    storage = MagicMock(spec=TrackIndex)
    library = LibraryService(provider_registry=registry, storage=storage)

    first, second = await asyncio.gather(
        library.get_album("fake:a1"),
        library.get_album("fake:a2"),
    )

    assert provider.calls == 2
    assert isinstance(first, Album)
    assert isinstance(second, Album)
    assert first.id == "fake:a1"
    assert second.id == "fake:a2"


async def test_singleflight_shutdown_cancels_inflight_calls() -> None:
    """shutdown cancels in-flight calls so provider work cannot outlive shutdown."""
    singleflight = Singleflight()

    async def slow() -> str:
        await asyncio.sleep(3600)
        return "result"

    runner = asyncio.create_task(
        singleflight.run("get_album", provider_id="p", args=("a1",), call=slow)
    )
    await asyncio.sleep(0.05)
    assert singleflight.inflight_count == 1

    singleflight.shutdown()

    with pytest.raises(asyncio.CancelledError):
        await runner
    assert singleflight.inflight_count == 0


async def test_provider_registry_close_all_cancels_singleflight_first() -> None:
    """close_all cancels singleflight before closing providers (shutdown order)."""
    singleflight = Singleflight()
    registry = ProviderRegistry(singleflight=singleflight)

    closed: list[str] = []

    class _FakeProvider:
        id = "fake"

        async def close(self) -> None:
            closed.append("fake")

    registry.register(_FakeProvider())  # type: ignore[arg-type]

    async def slow() -> str:
        await asyncio.sleep(3600)
        return "result"

    runner = asyncio.create_task(singleflight.run("search", provider_id="p", call=slow))
    await asyncio.sleep(0.05)
    assert singleflight.inflight_count == 1

    await registry.close_all()

    assert closed == ["fake"]
    with pytest.raises(asyncio.CancelledError):
        await runner
    assert singleflight.inflight_count == 0
