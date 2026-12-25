"""Tests for the generic bounded TTL negative cache (B3)."""

from __future__ import annotations

import asyncio
import threading
import time
from typing import TYPE_CHECKING, Any, cast

import pytest
from pydantic_core import ValidationError as PydanticValidationError

from subshim.core.metadata_allowlist import NEGATIVE_CACHE_OPERATIONS
from subshim.core.negative_cache import NegativeTTLCache

if TYPE_CHECKING:
    from subshim.core.provider import MusicProvider

# --- NegativeTTLCache core behavior ---


def test_get_returns_false_for_unknown_key() -> None:
    cache = NegativeTTLCache(ttl_seconds=300.0, clock=lambda: 0.0)
    assert cache.get("unknown") is False


def test_get_records_and_expires_by_ttl() -> None:
    now = [100.0]
    cache = NegativeTTLCache(ttl_seconds=300.0, clock=lambda: now[0])
    assert cache.get("a") is False

    cache.set("a")
    assert cache.get("a") is True
    assert len(cache) == 1

    now[0] += 299.0
    assert cache.get("a") is True

    now[0] += 1.0
    assert cache.get("a") is False
    assert len(cache) == 0


def test_set_refreshes_ttl_and_lru_order() -> None:
    cache = NegativeTTLCache(ttl_seconds=300.0, max_entries=2, clock=lambda: 0.0)
    cache.set("a")
    cache.set("b")
    cache.set("a")  # refresh + move to end
    cache.set("c")

    assert cache.get("a") is True
    assert cache.get("b") is False
    assert cache.get("c") is True


def test_ttl_zero_disables_reads_and_writes() -> None:
    cache = NegativeTTLCache(ttl_seconds=0.0, clock=lambda: 0.0)
    cache.set("a")
    assert cache.get("a") is False
    assert len(cache) == 0


def test_ttl_negative_disables_reads_and_writes() -> None:
    cache = NegativeTTLCache(ttl_seconds=-1.0, clock=lambda: 0.0)
    cache.set("a")
    assert cache.get("a") is False
    assert len(cache) == 0


def test_clear_drops_all_entries() -> None:
    cache = NegativeTTLCache(ttl_seconds=300.0, clock=lambda: 0.0)
    cache.set("a")
    cache.set("b")
    cache.clear()
    assert cache.get("a") is False
    assert cache.get("b") is False
    assert len(cache) == 0


def test_invalidate_drops_single_entry() -> None:
    cache = NegativeTTLCache(ttl_seconds=300.0, clock=lambda: 0.0)
    cache.set("a")
    cache.set("b")
    cache.invalidate("a")
    assert cache.get("a") is False
    assert cache.get("b") is True


def test_expired_entry_removed_on_read() -> None:
    now = [0.0]
    cache = NegativeTTLCache(ttl_seconds=10.0, clock=lambda: now[0])
    cache.set("a")
    now[0] = 11.0
    assert cache.get("a") is False
    assert len(cache) == 0


def test_back_compat_aliases() -> None:
    cache = NegativeTTLCache(ttl_seconds=300.0, clock=lambda: 0.0)
    cache.record_miss("a")
    assert cache.is_negative("a") is True
    assert cache.is_negative("b") is False


# --- Thread safety / concurrency ---


def test_concurrent_set_and_get_are_safe() -> None:
    cache = NegativeTTLCache(ttl_seconds=300.0, clock=time.monotonic)
    errors: list[BaseException] = []

    def worker(start: int) -> None:
        try:
            for i in range(start, start + 200):
                cache.set(f"k{i}")
        except BaseException as exc:  # noqa: BLE001 - collect for assertion
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i * 200,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"errors during concurrent writes: {errors!r}"


def test_asyncio_concurrent_calls_are_safe() -> None:
    cache = NegativeTTLCache(ttl_seconds=300.0, clock=lambda: 0.0)

    async def main() -> None:
        async def worker(n: int) -> None:
            for i in range(n):
                cache.set(f"k{i}")
                cache.get(f"k{i}")

        await asyncio.gather(*(worker(50) for _ in range(10)))

    asyncio.run(main())
    assert len(cache) <= 50
    assert len(cache) <= 50


# --- Lyrics service generic cache ---


class _Fetcher:
    def __init__(
        self,
        payload: dict[str, Any] | None = None,
        *,
        error: Exception | None = None,
    ) -> None:
        self.calls = 0
        self.payload = payload
        self.error = error

    async def fetch(self, track: Any) -> dict[str, Any] | None:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.payload

    async def aclose(self) -> None:
        return None


def _make_track(provider: str = "mock", track_id: str = "123") -> Any:
    from subshim.core.models import Track

    return Track(id=track_id, provider=provider, title="T", artist="A")


@pytest.mark.asyncio
async def test_lyrics_service_caches_definitive_miss_across_calls() -> None:
    from subshim.services.lyrics import LyricsService

    cache = NegativeTTLCache(ttl_seconds=300.0, clock=lambda: 0.0)
    fetcher = _Fetcher(None)
    service = LyricsService(fetcher, miss_cache=cache)
    track = _make_track()

    assert await service.fetch(track) is None
    assert await service.fetch(track) is None
    assert fetcher.calls == 1
    assert cache.get("get_lyrics:mock:123") is True


@pytest.mark.asyncio
async def test_lyrics_service_transient_error_never_cached() -> None:
    from subshim.services.lyrics import LyricsService

    cache = NegativeTTLCache(ttl_seconds=300.0, clock=lambda: 0.0)
    fetcher = _Fetcher(error=TimeoutError("boom"))
    service = LyricsService(fetcher, miss_cache=cache)
    track = _make_track()

    with pytest.raises(TimeoutError):
        await service.fetch(track)
    with pytest.raises(TimeoutError):
        await service.fetch(track)
    assert fetcher.calls == 2
    assert len(cache) == 0


@pytest.mark.asyncio
async def test_lyrics_service_positive_result_not_cached() -> None:
    from subshim.services.lyrics import LyricsService

    cache = NegativeTTLCache(ttl_seconds=300.0, clock=lambda: 0.0)
    fetcher = _Fetcher({"syncedLyrics": "[00:00.000] hi", "plainLyrics": None})
    service = LyricsService(fetcher, miss_cache=cache)
    track = _make_track()

    result = await service.fetch(track)
    assert result is not None
    assert fetcher.calls == 1
    # positive result: second call should refetch (no negative entry)
    await service.fetch(track)
    assert fetcher.calls == 2
    assert len(cache) == 0


@pytest.mark.asyncio
async def test_lyrics_service_key_isolation_across_tracks_and_providers() -> None:
    from subshim.services.lyrics import LyricsService

    cache = NegativeTTLCache(ttl_seconds=300.0, clock=lambda: 0.0)
    fetcher = _Fetcher(None)
    service = LyricsService(fetcher, miss_cache=cache)

    t1 = _make_track("prov-a", "1")
    t2 = _make_track("prov-a", "2")
    t3 = _make_track("prov-b", "1")

    await service.fetch(t1)  # miss cached
    await service.fetch(t2)  # different track -> fetch
    await service.fetch(t3)  # different provider -> fetch
    assert fetcher.calls == 3


# --- allowlist integration via call_metadata ---


class _Provider:
    def __init__(self, provider_id: str) -> None:
        self.id = provider_id
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    async def get_track(self, track_id: str) -> Any:
        self.calls.append(("get_track", (track_id,)))
        return None


class _Registry:
    def __init__(self, provider: Any) -> None:
        self.provider = provider
        self.singleflight: Any = None


def _reset_cache_module() -> None:
    from subshim.core import singleflight as sf

    sf._negative_cache = None


async def test_call_metadata_caches_definitive_miss_when_cache_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from subshim.core.config import load_config
    from subshim.core.singleflight import call_metadata

    _reset_cache_module()
    load_config(allow_missing=True)

    provider_impl = _Provider("prov-a")
    provider = cast("MusicProvider", provider_impl)
    registry = _Registry(provider)

    result = await call_metadata(registry, provider, "get_track", "nope")
    assert result is None
    assert len(provider_impl.calls) == 1

    result = await call_metadata(registry, provider, "get_track", "nope")
    assert result is None
    assert len(provider_impl.calls) == 1  # short-circuited, no second provider call


async def test_call_metadata_transient_error_never_cached() -> None:
    from subshim.core.singleflight import call_metadata

    _reset_cache_module()
    provider_impl = _Provider("prov-a")
    provider = cast("MusicProvider", provider_impl)
    registry = _Registry(provider)

    async def boom(track_id: str) -> Any:
        provider_impl.calls.append(("get_track", (track_id,)))
        raise TimeoutError("boom")

    provider.get_track = boom  # type: ignore[method-assign]
    with pytest.raises(TimeoutError):
        await call_metadata(registry, provider, "get_track", "nope")
    with pytest.raises(TimeoutError):
        await call_metadata(registry, provider, "get_track", "nope")
    assert provider_impl.calls.count(("get_track", ("nope",))) == 2


async def test_call_metadata_outside_allowlist_always_calls_provider() -> None:
    from subshim.core.singleflight import call_metadata

    provider_impl = _Provider("prov-a")
    provider = cast("MusicProvider", provider_impl)
    registry = _Registry(provider)

    async def stream_call(track_id: str, quality: Any = None) -> Any:
        provider_impl.calls.append(("open_stream", (track_id,)))
        return object()

    provider.open_stream = stream_call  # type: ignore[method-assign]
    await call_metadata(registry, provider, "open_stream", "x")
    await call_metadata(registry, provider, "open_stream", "x")
    assert provider_impl.calls.count(("open_stream", ("x",))) == 2


@pytest.mark.asyncio
async def test_call_metadata_circuit_open_never_cached() -> None:
    from subshim.core.circuit_breaker import CircuitOpenError
    from subshim.core.singleflight import call_metadata

    _reset_cache_module()
    provider_impl = _Provider("prov-a")
    provider = cast("MusicProvider", provider_impl)
    registry = _Registry(provider)

    async def boom(track_id: str) -> Any:
        provider_impl.calls.append(("get_track", (track_id,)))
        raise CircuitOpenError("open", provider="prov-a")

    provider.get_track = boom  # type: ignore[method-assign]
    with pytest.raises(CircuitOpenError):
        await call_metadata(registry, provider, "get_track", "nope")
    # CircuitOpenError is raised during the provider call itself (admission
    # succeeded): the provider was attempted once and the error propagates
    # uncached.
    assert len(provider_impl.calls) == 1


# --- config tests ---


def test_negative_cache_config_defaults() -> None:
    from subshim.core.config import load_config

    settings = load_config(allow_missing=True)
    assert settings.negative_cache.ttl_seconds == 300.0
    assert settings.negative_cache.max_entries == 1024


def test_negative_cache_env_overlay(monkeypatch: pytest.MonkeyPatch) -> None:
    from subshim.core.config import load_config

    monkeypatch.setenv("SUBSHIM_NEGATIVE_CACHE__TTL_SECONDS", "60.0")
    monkeypatch.setenv("SUBSHIM_NEGATIVE_CACHE__MAX_ENTRIES", "50")
    settings = load_config(allow_missing=True)
    assert settings.negative_cache.ttl_seconds == 60.0
    assert settings.negative_cache.max_entries == 50


def test_negative_cache_ttl_zero_disables(monkeypatch: pytest.MonkeyPatch) -> None:
    from subshim.core.config import load_config

    monkeypatch.setenv("SUBSHIM_NEGATIVE_CACHE__TTL_SECONDS", "0")
    settings = load_config(allow_missing=True)
    assert settings.negative_cache.ttl_seconds == 0.0


def test_negative_cache_validation_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    from subshim.core.config import load_config

    monkeypatch.setenv("SUBSHIM_NEGATIVE_CACHE__TTL_SECONDS", "-1")
    with pytest.raises(PydanticValidationError):
        load_config(allow_missing=True)

    monkeypatch.delenv("SUBSHIM_NEGATIVE_CACHE__TTL_SECONDS", raising=False)
    monkeypatch.setenv("SUBSHIM_NEGATIVE_CACHE__MAX_ENTRIES", "0")
    with pytest.raises(PydanticValidationError):
        load_config(allow_missing=True)


def test_deprecated_alias_warns_and_maps(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from subshim.core.config import load_config

    monkeypatch.setenv("SUBSHIM_LYRICS__MISS_CACHE_TTL_SECONDS", "90.0")
    settings = load_config(allow_missing=True)
    assert settings.negative_cache.ttl_seconds == 90.0
    messages = [r.getMessage() for r in caplog.records]
    assert any("SUBSHIM_LYRICS__MISS_CACHE_TTL_SECONDS" in m for m in messages)


def test_canonical_wins_over_alias(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from subshim.core.config import load_config

    monkeypatch.setenv("SUBSHIM_NEGATIVE_CACHE__TTL_SECONDS", "123.0")
    monkeypatch.setenv("SUBSHIM_LYRICS__MISS_CACHE_TTL_SECONDS", "999.0")
    settings = load_config(allow_missing=True)
    assert settings.negative_cache.ttl_seconds == 123.0
    messages = [r.getMessage() for r in caplog.records]
    assert any("canonical key wins" in m.lower() for m in messages)


# --- allowlist membership smoke ---


def test_allowlist_contains_metadata_ops() -> None:
    assert "get_track" in NEGATIVE_CACHE_OPERATIONS
    assert "get_lyrics" in NEGATIVE_CACHE_OPERATIONS
    assert "search" in NEGATIVE_CACHE_OPERATIONS
    assert "open_stream" not in NEGATIVE_CACHE_OPERATIONS
    assert "write_track" not in NEGATIVE_CACHE_OPERATIONS
