"""Tests for the lyrics miss negative cache (A3, core 1.4.1)."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from subshim.adapters.lrclib import LrclibClient
from subshim.core.config import LyricsConfig
from subshim.core.models import Track
from subshim.services.lyrics import LyricsService
from subshim.services.negative_cache import NegativeTTLCache


def _track(track_id: str = "mock:123") -> Track:
    return Track(id=track_id, provider="mock", title="T", artist="A")


class _Fetcher:
    """Minimal LyricsFetcher test double."""

    def __init__(
        self,
        payload: dict[str, Any] | None = None,
        *,
        error: Exception | None = None,
    ) -> None:
        self.calls = 0
        self.payload = payload
        self.error = error

    async def fetch(self, track: Track) -> dict[str, Any] | None:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.payload

    async def aclose(self) -> None:
        return None


# --- NegativeTTLCache ---


def test_negative_cache_expires_after_ttl() -> None:
    now = [100.0]
    cache = NegativeTTLCache(ttl_seconds=300.0, clock=lambda: now[0])
    assert cache.is_negative("a") is False

    cache.record_miss("a")
    assert cache.is_negative("a") is True
    assert len(cache) == 1

    now[0] += 299.0
    assert cache.is_negative("a") is True

    now[0] += 1.0
    assert cache.is_negative("a") is False
    assert len(cache) == 0


def test_negative_cache_evicts_oldest_when_full() -> None:
    cache = NegativeTTLCache(ttl_seconds=300.0, max_entries=2, clock=lambda: 0.0)
    cache.record_miss("a")
    cache.record_miss("b")
    cache.record_miss("c")

    assert len(cache) == 2
    assert cache.is_negative("a") is False
    assert cache.is_negative("b") is True
    assert cache.is_negative("c") is True


def test_negative_cache_rerecording_refreshes_order() -> None:
    cache = NegativeTTLCache(ttl_seconds=300.0, max_entries=2, clock=lambda: 0.0)
    cache.record_miss("a")
    cache.record_miss("b")
    cache.record_miss("a")
    cache.record_miss("c")

    assert cache.is_negative("b") is False
    assert cache.is_negative("a") is True
    assert cache.is_negative("c") is True


def test_negative_cache_disabled_when_ttl_zero() -> None:
    cache = NegativeTTLCache(ttl_seconds=0.0, clock=lambda: 0.0)
    cache.record_miss("a")

    assert cache.is_negative("a") is False
    assert len(cache) == 0


def test_negative_cache_clear_drops_entries() -> None:
    cache = NegativeTTLCache(ttl_seconds=300.0, clock=lambda: 0.0)
    cache.record_miss("a")
    cache.clear()

    assert cache.is_negative("a") is False
    assert len(cache) == 0


# --- LyricsService integration ---


async def test_lyrics_service_caches_misses_until_ttl_expires() -> None:
    now = [0.0]
    cache = NegativeTTLCache(ttl_seconds=300.0, clock=lambda: now[0])
    fetcher = _Fetcher(None)
    service = LyricsService(fetcher, miss_cache=cache)
    track = _track("mock:miss")

    assert await service.fetch(track) is None
    assert await service.fetch(track) is None
    assert fetcher.calls == 1

    now[0] = 301.0
    assert await service.fetch(track) is None
    assert fetcher.calls == 2


async def test_lyrics_service_miss_cache_is_per_track() -> None:
    cache = NegativeTTLCache(ttl_seconds=300.0, clock=lambda: 0.0)
    fetcher = _Fetcher(None)
    service = LyricsService(fetcher, miss_cache=cache)

    await service.fetch(_track("mock:a"))
    await service.fetch(_track("mock:b"))

    assert fetcher.calls == 2


async def test_lyrics_service_does_not_cache_positive_result() -> None:
    cache = NegativeTTLCache(ttl_seconds=300.0, clock=lambda: 0.0)
    fetcher = _Fetcher({"plainLyrics": "Hello", "syncedLyrics": None})
    service = LyricsService(fetcher, miss_cache=cache)
    track = _track("mock:hit")

    first = await service.fetch(track)
    second = await service.fetch(track)

    assert first is not None
    assert second is not None
    assert fetcher.calls == 2
    assert cache.is_negative("mock:hit") is False


async def test_lyrics_service_empty_payload_counts_as_miss() -> None:
    cache = NegativeTTLCache(ttl_seconds=300.0, clock=lambda: 0.0)
    fetcher = _Fetcher({"plainLyrics": "  \n", "syncedLyrics": None})
    service = LyricsService(fetcher, miss_cache=cache)
    track = _track("mock:empty")

    assert await service.fetch(track) is None
    assert await service.fetch(track) is None
    assert fetcher.calls == 1
    assert cache.is_negative("get_lyrics:mock:mock:empty") is True


async def test_lyrics_service_fetcher_error_is_not_cached() -> None:
    cache = NegativeTTLCache(ttl_seconds=300.0, clock=lambda: 0.0)
    fetcher = _Fetcher(error=RuntimeError("boom"))
    service = LyricsService(fetcher, miss_cache=cache)
    track = _track("mock:err")

    with pytest.raises(RuntimeError):
        await service.fetch(track)

    assert fetcher.calls == 1
    assert cache.is_negative("mock:err") is False


async def test_lyrics_service_without_cache_refetches_misses() -> None:
    fetcher = _Fetcher(None)
    service = LyricsService(fetcher)
    track = _track("mock:nocache")

    assert await service.fetch(track) is None
    assert await service.fetch(track) is None
    assert fetcher.calls == 2


# --- Config and API wiring ---


def test_lyrics_config_miss_cache_defaults() -> None:
    cfg = LyricsConfig()

    assert cfg.miss_cache_ttl_seconds == 300.0
    assert cfg.miss_cache_max_entries == 1024


def test_lyrics_config_rejects_negative_miss_cache_ttl() -> None:
    with pytest.raises(ValidationError):
        LyricsConfig(miss_cache_ttl_seconds=-1.0)


def test_lyrics_config_rejects_zero_max_entries() -> None:
    with pytest.raises(ValidationError):
        LyricsConfig(miss_cache_max_entries=0)


def test_lyrics_miss_cache_is_shared_and_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subshim.api.routes as routes_module

    monkeypatch.setattr(routes_module, "_lyrics_miss_cache", None)
    monkeypatch.setattr(
        routes_module,
        "get_settings",
        lambda: MagicMock(
            lyrics=LyricsConfig(miss_cache_ttl_seconds=5.0, miss_cache_max_entries=7)
        ),
    )

    cache = routes_module.get_lyrics_miss_cache()
    assert routes_module.get_lyrics_miss_cache() is cache
    cache.record_miss("mock:x")
    assert cache.is_negative("mock:x") is True


def test_api_returns_empty_without_refetching_cached_miss(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subshim.api.routes as routes_module

    track = _track("mock:api-miss")
    library = MagicMock()
    library.get_track = AsyncMock(return_value=track)
    monkeypatch.setattr(routes_module, "get_library", lambda: library)

    fetcher = _Fetcher(None)
    monkeypatch.setattr(
        LrclibClient,
        "create_default",
        classmethod(lambda cls: fetcher),
    )
    cache = NegativeTTLCache(ttl_seconds=300.0, clock=lambda: 0.0)
    monkeypatch.setattr(routes_module, "get_lyrics_miss_cache", lambda: cache)

    for _ in range(2):
        response = client.get("/rest/getLyricsBySongId?id=mock:api-miss")
        assert response.status_code == 200
        assert response.json()["subsonic-response"]["lyricsList"] == {}

    assert fetcher.calls == 1
    assert cache.is_negative("get_lyrics:mock:mock:api-miss") is True
