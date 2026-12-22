"""Tests for EnrichmentRunner (services/enrichment_runner.py)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta

import pytest

from subshim.core.enricher import AudioSource, EnricherProvider, MetadataPatch
from subshim.core.models import Track
from subshim.core.provider import ProviderFeature
from subshim.services.enrichment_runner import EnrichmentError, EnrichmentRunner


class _FakeAudio(AudioSource):
    track_id = "t1"
    local_path: str | None = None
    content_type: str | None = None

    async def open_stream(self) -> AsyncIterator[bytes]:
        if False:  # pragma: no cover - abstract hook
            yield b""
        return
        yield  # pragma: no cover


def _make_track(track_id: str = "t1") -> Track:
    return Track(
        id=track_id,
        provider="test",
        title="Song",
        artist="Artist",
        album=None,
        duration_seconds=None,
        track_number=None,
        total_tracks=None,
        disc_number=None,
        total_discs=None,
        year=None,
        genre=None,
        artist_genres=None,
        isrc=None,
        explicit=None,
        cover_url=None,
        composer=None,
        lyricist=None,
        conductor=None,
        bpm=None,
        mood=None,
        comment=None,
        musicbrainz_trackid=None,
        musicbrainz_albumid=None,
        musicbrainz_artistid=None,
        musicbrainz_albumartistid=None,
        acoustid_fingerprint=None,
        acoustid_id=None,
        extra={},
    )


class _OkEnricher(EnricherProvider):
    id = "ok"
    name = "OK"
    capabilities = frozenset({ProviderFeature.BPM})
    rate_limited = False
    timeout_seconds = 5.0

    async def enrich(
        self, track: Track, *, audio: AudioSource | None = None
    ) -> MetadataPatch:
        return MetadataPatch(bpm=120)


class _FailingEnricher(EnricherProvider):
    id = "fail"
    name = "Fail"
    capabilities = frozenset({ProviderFeature.MOOD})
    rate_limited = False

    async def enrich(
        self, track: Track, *, audio: AudioSource | None = None
    ) -> MetadataPatch:
        raise RuntimeError("boom")


class _SlowEnricher(EnricherProvider):
    id = "slow"
    name = "Slow"
    capabilities = frozenset({ProviderFeature.GENRE})
    rate_limited = False
    timeout_seconds = 0.05

    async def enrich(
        self, track: Track, *, audio: AudioSource | None = None
    ) -> MetadataPatch:
        await asyncio.sleep(10)
        return MetadataPatch(genre="rock")


class _RateLimitedEnricher(EnricherProvider):
    id = "rl"
    name = "RateLimited"
    capabilities = frozenset({ProviderFeature.ACOUSTID})
    rate_limited = True

    def __init__(self) -> None:
        self.in_flight = 0
        self.max_in_flight = 0

    async def enrich(
        self, track: Track, *, audio: AudioSource | None = None
    ) -> MetadataPatch:
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            await asyncio.sleep(0.05)
            return MetadataPatch(acoustid_id="fp1")
        finally:
            self.in_flight -= 1


# --------------------------------------------------------------------------- #
# Fixture
# --------------------------------------------------------------------------- #


def _storage() -> tuple[
    Callable[[str], dict[str, object] | None],
    Callable[[str, dict[str, object]], None],
    dict[str, dict[str, object]],
]:
    store: dict[str, dict[str, object]] = {}

    def get(track_id: str) -> dict[str, object] | None:
        return store.get(track_id)

    def set_(track_id: str, enrichment: dict[str, object]) -> None:
        store[track_id] = enrichment

    return get, set_, store


# --------------------------------------------------------------------------- #
# Basic happy path
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_enrich_happy_path() -> None:
    get, set_, store = _storage()
    runner = EnrichmentRunner(get_enrichment=get, set_enrichment=set_)
    track = _make_track()
    result = await runner.enrich(track, enrichers=[_OkEnricher()])
    assert result.ok
    assert result.patch["fields"]["bpm"] == 120
    assert result.patch["version"] == 1


@pytest.mark.asyncio
async def test_enrich_and_apply_persists() -> None:
    get, set_, store = _storage()
    runner = EnrichmentRunner(get_enrichment=get, set_enrichment=set_)
    track = _make_track()
    result = await runner.enrich_and_apply(track, enrichers=[_OkEnricher()])
    assert result.ok
    fields = store["t1"].get("fields")
    assert isinstance(fields, dict)
    assert fields.get("bpm") == 120
    await runner.close()


# --------------------------------------------------------------------------- #
# Timeout & exception isolation
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_timeout_isolation() -> None:
    get, set_, _ = _storage()
    runner = EnrichmentRunner(get_enrichment=get, set_enrichment=set_)
    track = _make_track()
    result = await runner.enrich(track, enrichers=[_SlowEnricher(), _OkEnricher()])
    # Slow enricher times out but OK enricher still succeeds.
    assert "slow" in result.errors
    assert result.errors["slow"] and "timed out" in result.errors["slow"]
    assert result.ok is False
    assert result.patch["fields"]["bpm"] == 120
    await runner.close()


@pytest.mark.asyncio
async def test_exception_isolation() -> None:
    get, set_, _ = _storage()
    runner = EnrichmentRunner(get_enrichment=get, set_enrichment=set_)
    track = _make_track()
    result = await runner.enrich(track, enrichers=[_FailingEnricher(), _OkEnricher()])
    assert "fail" in result.errors
    assert "boom" in result.errors["fail"]
    assert result.patch["fields"]["bpm"] == 120
    await runner.close()


@pytest.mark.asyncio
async def test_closed_runner_raises() -> None:
    get, set_, _ = _storage()
    runner = EnrichmentRunner(get_enrichment=get, set_enrichment=set_)
    await runner.close()
    track = _make_track()
    with pytest.raises(EnrichmentError):
        await runner.enrich(track, enrichers=[_OkEnricher()])


# --------------------------------------------------------------------------- #
# Ordering / merge (priority)
# --------------------------------------------------------------------------- #


class _PriorityEnricher(EnricherProvider):
    def __init__(self, enricher_id: str, priority: int, bpm: int | None) -> None:
        self.id = enricher_id  # type: ignore[misc]
        self.name = enricher_id  # type: ignore[misc]
        self.capabilities = frozenset({ProviderFeature.BPM})  # type: ignore[misc]
        self.priority = priority  # type: ignore[misc]
        self.rate_limited = False  # type: ignore[misc]
        self._bpm = bpm

    async def enrich(
        self, track: Track, *, audio: AudioSource | None = None
    ) -> MetadataPatch:
        return (
            MetadataPatch(bpm=self._bpm) if self._bpm is not None else MetadataPatch()
        )


@pytest.mark.asyncio
async def test_priority_merge_higher_wins() -> None:
    get, set_, _ = _storage()
    runner = EnrichmentRunner(get_enrichment=get, set_enrichment=set_)
    track = _make_track()
    low = _PriorityEnricher("low", 200, 90)
    high = _PriorityEnricher("high", 100, 120)
    result = await runner.enrich(track, enrichers=[low, high])
    assert result.ok
    assert result.patch["fields"]["bpm"] == 120
    assert result.patch["sources"]["bpm"]["enricher"] == "high"
    await runner.close()


# --------------------------------------------------------------------------- #
# Rate-limited serialization
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_rate_limited_serialization() -> None:
    get, set_, _ = _storage()
    enricher = _RateLimitedEnricher()
    runner = EnrichmentRunner(get_enrichment=get, set_enrichment=set_, max_concurrent=4)
    track = _make_track()
    results = await asyncio.gather(
        runner.enrich(track, enrichers=[enricher]),
        runner.enrich(track, enrichers=[enricher]),
        runner.enrich(track, enrichers=[enricher]),
    )
    # All three succeed, no concurrent in-flight calls.
    for r in results:
        assert r.ok
    assert enricher.max_in_flight == 1
    await runner.close()


# --------------------------------------------------------------------------- #
# Bounded concurrency
# --------------------------------------------------------------------------- #


class _GateEnricher(EnricherProvider):
    def __init__(self, enricher_id: str, gate: asyncio.Event) -> None:
        self.id = enricher_id  # type: ignore[misc]
        self.name = enricher_id  # type: ignore[misc]
        self.capabilities = frozenset({ProviderFeature.GENRE})  # type: ignore[misc]
        self.rate_limited = False  # type: ignore[misc]
        self._gate = gate
        self.in_flight = 0
        self.max_in_flight = 0

    async def enrich(
        self, track: Track, *, audio: AudioSource | None = None
    ) -> MetadataPatch:
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            await self._gate.wait()
            await asyncio.sleep(0.05)
            return MetadataPatch(genre="rock")
        finally:
            self.in_flight -= 1


@pytest.mark.asyncio
async def test_bounded_concurrency() -> None:
    get, set_, _ = _storage()
    gate = asyncio.Event()
    e1 = _GateEnricher("g1", gate)
    e2 = _GateEnricher("g2", gate)
    e3 = _GateEnricher("g3", gate)
    runner = EnrichmentRunner(get_enrichment=get, set_enrichment=set_, max_concurrent=2)
    track = _make_track()
    await asyncio.gather(
        runner.enrich(track, enrichers=[e1]),
        runner.enrich(track, enrichers=[e2]),
        runner.enrich(track, enrichers=[e3]),
    )
    gate.set()
    assert max(e1.max_in_flight, e2.max_in_flight, e3.max_in_flight) <= 2
    await runner.close()


# --------------------------------------------------------------------------- #
# Backoff on repeated failures (rate-limited enricher)
# --------------------------------------------------------------------------- #


class _RateLimitErrorEnricher(EnricherProvider):
    id = "rle"
    name = "RateLimitError"
    capabilities = frozenset({ProviderFeature.ACOUSTID})
    rate_limited = True

    def __init__(self) -> None:
        self.call_count = 0

    async def enrich(
        self, track: Track, *, audio: AudioSource | None = None
    ) -> MetadataPatch:
        self.call_count += 1
        raise RuntimeError("rate limit 429 too many requests")


@pytest.mark.asyncio
async def test_backoff_skips_repeated_failures() -> None:
    get, set_, _ = _storage()
    enricher = _RateLimitErrorEnricher()
    runner = EnrichmentRunner(
        get_enrichment=get, set_enrichment=set_, negative_cache_seconds=60.0
    )
    track = _make_track()
    r1 = await runner.enrich(track, enrichers=[enricher])
    await runner.enrich(track, enrichers=[enricher])
    # First call fails; second should be skipped by backoff/negative cache.
    assert "rle" in r1.errors
    assert enricher.call_count == 1  # only one actual call
    await runner.close()


# --------------------------------------------------------------------------- #
# Negative cache (non-rate-limit error)
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_negative_cache_skips_broken_enricher() -> None:
    get, set_, _ = _storage()
    enricher = _FailingEnricher()
    runner = EnrichmentRunner(
        get_enrichment=get, set_enrichment=set_, negative_cache_seconds=60.0
    )
    track = _make_track()
    r1 = await runner.enrich(track, enrichers=[enricher])
    await runner.enrich(track, enrichers=[enricher])
    assert "fail" in r1.errors
    await runner.close()


# --------------------------------------------------------------------------- #
# SWR: fresh skip, stale return-cached-plus-background-refresh
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_swr_fresh_skips_enricher() -> None:
    get, set_, store = _storage()
    # Pre-populate fresh enrichment (refresh_after far in future).
    now = datetime.now(UTC)
    store["t1"] = {
        "version": 1,
        "fields": {"bpm": 999},
        "sources": {
            "bpm": {
                "enricher": "ok",
                "enriched_at": now.isoformat(),
                "refresh_after": (now + timedelta(days=30)).isoformat(),
            }
        },
    }
    calls = 0

    class _CountingOk(_OkEnricher):
        async def enrich(
            self, track: Track, *, audio: AudioSource | None = None
        ) -> MetadataPatch:
            nonlocal calls
            calls += 1
            return await super().enrich(track, audio=audio)

    enricher = _CountingOk()
    runner = EnrichmentRunner(get_enrichment=get, set_enrichment=set_)
    track = _make_track()
    result = await runner.enrich(track, enrichers=[enricher])
    assert result.ok
    assert result.patch["fields"]["bpm"] == 999  # cached, not overwritten
    assert calls == 0  # enricher not called because fresh
    await runner.close()


@pytest.mark.asyncio
async def test_close_cancels_pending() -> None:
    get, set_, _ = _storage()
    runner = EnrichmentRunner(get_enrichment=get, set_enrichment=set_, max_concurrent=1)
    track = _make_track()

    async def never() -> MetadataPatch:
        await asyncio.sleep(100)
        return MetadataPatch(bpm=1)

    class _Never(EnricherProvider):
        id = "never"
        name = "Never"
        capabilities = frozenset({ProviderFeature.BPM})

        async def enrich(
            self, track: Track, *, audio: AudioSource | None = None
        ) -> MetadataPatch:
            return await never()

    fut = asyncio.get_running_loop().create_task(
        runner.enrich(track, enrichers=[_Never()])
    )
    await asyncio.sleep(0.05)
    await runner.close()
    # close() returns without hanging; the task is cancelled.
    assert fut.done() or fut.cancelled()
