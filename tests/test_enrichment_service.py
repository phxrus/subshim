"""Tests for EnrichmentService (services/enrichment_service.py).

Covers service lifecycle (start/close), fire-and-forget enrichment
triggering, config gating, persistence through Track.extra["enrichment"],
and all error-handling branches.
"""

from __future__ import annotations

import asyncio
import importlib.metadata
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock

import pytest

from subshim.core.config import EnricherConfig, load_config
from subshim.core.enricher import AudioSource, EnricherProvider, MetadataPatch
from subshim.core.enricher_registry import EnricherCandidate
from subshim.core.models import Track
from subshim.core.provider import ProviderFeature
from subshim.core.storage import TrackIndex, TrackMapping
from subshim.enrichers.musicbrainz import MusicBrainzEnricher
from subshim.services.enrichment_service import (
    _PRELOAD_PAGE_SIZE,
    EnrichmentService,
    _audio_source,
    _persisted_enrichment,
)
from subshim.storage.sqlite import SQLiteTrackIndex

# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------


class _FastEnricher(EnricherProvider):
    id = "fast"
    name = "Fast"
    capabilities = frozenset({ProviderFeature.BPM})
    priority = 10

    async def enrich(
        self, track: Track, *, audio: AudioSource | None = None
    ) -> MetadataPatch:
        return MetadataPatch(bpm=120)


class _SlowEnricher(EnricherProvider):
    id = "slow"
    name = "Slow"
    capabilities = frozenset({ProviderFeature.GENRE})
    priority = 20

    async def enrich(
        self, track: Track, *, audio: AudioSource | None = None
    ) -> MetadataPatch:
        await asyncio.sleep(10)
        return MetadataPatch(genre="rock")


class _DisabledEnricher(EnricherProvider):
    id = "disabled"
    name = "Disabled"
    capabilities = frozenset({ProviderFeature.MOOD})
    priority = 5

    async def enrich(
        self, track: Track, *, audio: AudioSource | None = None
    ) -> MetadataPatch:
        return MetadataPatch(mood="happy")


class _FailingEnricher(EnricherProvider):
    id = "fail"
    name = "Fail"
    capabilities = frozenset({ProviderFeature.BPM})
    priority = 30

    async def enrich(
        self, track: Track, *, audio: AudioSource | None = None
    ) -> MetadataPatch:
        raise RuntimeError("enricher boom")


class _CrashingEnricher(EnricherProvider):
    id = "crash"
    name = "Crash"
    capabilities = frozenset({ProviderFeature.GENRE})
    priority = 40

    async def enrich(
        self, track: Track, *, audio: AudioSource | None = None
    ) -> MetadataPatch:
        raise ValueError("boom")


class _BadEnricher(EnricherProvider):
    id = "bad"
    name = "Bad"
    capabilities = frozenset({ProviderFeature.BPM})

    def __init__(self) -> None:
        raise RuntimeError("cannot construct")

    async def enrich(
        self, track: Track, *, audio: AudioSource | None = None
    ) -> MetadataPatch:
        return MetadataPatch()


class _CountingFastEnricher(_FastEnricher):
    calls = 0

    async def enrich(
        self, track: Track, *, audio: AudioSource | None = None
    ) -> MetadataPatch:
        type(self).calls += 1
        return await super().enrich(track, audio=audio)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class _EpMock:
    """Fake entry point whose .load() returns a class and whose .name matches."""

    def __init__(self, name: str, load_return: Any) -> None:
        self.name = name
        self.group = "subshim.enrichers"
        self.dist: Any = None
        self._load_return = load_return

    def load(self) -> Any:
        return self._load_return


def _make_enricher_entry_point(name: str, load_return: Any) -> Any:
    """Fake enricher entry point with dist metadata declaring plugin API v1."""
    dist = MagicMock()
    metadata = MagicMock()
    metadata.get_all.return_value = ["subshim-plugin-api-1"]
    dist.metadata = metadata

    ep = MagicMock()
    ep.name = name
    ep.group = "subshim.enrichers"
    ep.dist = dist
    ep.load.return_value = load_return
    return ep


def _make_settings(enabled: bool = True, *, enable_builtin: bool = False) -> Any:
    """Build Settings with enrichment.enabled toggled.

    ``enable_builtin=False`` disables the default-enabled built-in
    ``musicbrainz`` enricher so tests can isolate entry-point enrichers.
    """
    s = load_config(allow_missing=True)
    s.enrichment.enabled = enabled
    if not enable_builtin:
        s.enrichment.enrichers["musicbrainz"] = EnricherConfig(enabled=False)
    return s


def _patch_enricher_entry_points(
    monkeypatch: pytest.MonkeyPatch, entry_points: list[Any]
) -> None:
    """Patch importlib.metadata.entry_points for the subshim.enrichers group."""
    monkeypatch.setattr(
        importlib.metadata,
        "entry_points",
        lambda group=None: entry_points if group == "subshim.enrichers" else [],
    )


async def _make_storage(tmp_path: Path) -> TrackIndex:
    """Create an initialized SQLiteTrackIndex in a temp dir."""
    path = tmp_path / "library.db"
    index = SQLiteTrackIndex(str(path))
    await index.initialize()
    return index


def _make_mapping(
    provider: str = "test", external_id: str = "t1", local_path: str = "/x/t.mp3"
) -> TrackMapping:
    return TrackMapping(
        provider=provider,
        external_id=external_id,
        local_path=local_path,
        title="Song",
        artist="Artist",
        extra={},
        downloaded_at=datetime.now(UTC).isoformat(),
    )


def _make_track() -> Track:
    return Track(
        id="test:t1",
        provider="test",
        title="Song",
        artist="Artist",
        local_path="/x/t.mp3",
    )


def _sample_enrichment(*, refresh_after: datetime | None = None) -> dict[str, Any]:
    now = datetime.now(UTC)
    return {
        "version": 1,
        "fields": {"bpm": 999},
        "sources": {
            "bpm": {
                "enricher": "fast",
                "enriched_at": now.isoformat(),
                "refresh_after": (
                    refresh_after or now + timedelta(days=30)
                ).isoformat(),
            }
        },
    }


# ---------------------------------------------------------------------------
# EnrichmentService lifecycle
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_start_no_enrichers_no_runner(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """With no enabled enrichers, start() creates no runner."""
    _patch_enricher_entry_points(monkeypatch, [])

    storage = await _make_storage(tmp_path)
    try:
        service = EnrichmentService(storage)
        await service.start(_make_settings(enabled=True, enable_builtin=False))

        assert service._enabled is True
        assert service._runner is None
        assert service._enrichers == []
    finally:
        await storage.close()


@pytest.mark.asyncio
async def test_start_disabled_no_enricher_code(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """enrichment.enabled=false: no enrichers loaded, no tasks created."""
    _patch_enricher_entry_points(
        monkeypatch,
        [_make_enricher_entry_point("slow", _SlowEnricher)],
    )

    storage = await _make_storage(tmp_path)
    try:
        service = EnrichmentService(storage)
        await service.start(_make_settings(enabled=False))

        assert service._enabled is False
        assert service._runner is None
        assert service._enrichers == []

        # enrich_track must be a no-op (no task created).
        before = len(service._background_tasks)
        await service.enrich_track("test:t1")
        await asyncio.sleep(0.1)
        assert len(service._background_tasks) == before

        await service.close()
    finally:
        await storage.close()


@pytest.mark.asyncio
async def test_start_loads_enabled_enrichers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Enabled enrichers are loaded, sorted by (priority, id)."""
    _patch_enricher_entry_points(
        monkeypatch,
        [
            _make_enricher_entry_point("slow", _SlowEnricher),
            _make_enricher_entry_point("fast", _FastEnricher),
        ],
    )

    storage = await _make_storage(tmp_path)
    try:
        service = EnrichmentService(storage)
        await service.start(_make_settings(enabled=True))

        assert service._runner is not None
        enricher_ids = [e.id for e in service._enrichers]
        assert enricher_ids == ["fast", "slow"]
    finally:
        await storage.close()


@pytest.mark.asyncio
async def test_builtin_musicbrainz_loaded_by_default_without_entry_points(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Built-in musicbrainz loads with no installed enricher entry points."""
    _patch_enricher_entry_points(monkeypatch, [])
    settings = _make_settings(enabled=True, enable_builtin=True)

    storage = await _make_storage(tmp_path)
    try:
        service = EnrichmentService(storage)
        await service.start(settings)

        assert service._runner is not None
        assert [e.id for e in service._enrichers] == ["musicbrainz"]
        assert service._enrichers[0].priority == 100
        assert service._enrichers[0].rate_limited is True
        assert service._enrichers[0].requires_audio is False
        banner = service.enricher_banner_entries
        assert len(banner) == 1
        name, version, status = banner[0]
        assert (name, status) == ("musicbrainz", "loaded")
        assert version is not None
    finally:
        await storage.close()


@pytest.mark.asyncio
async def test_builtin_musicbrainz_config_disable_and_priority_override(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """enrichment.enrichers.musicbrainz disables it or overrides priority."""
    _patch_enricher_entry_points(monkeypatch, [])

    storage = await _make_storage(tmp_path)
    try:
        disabled_settings = _make_settings(enabled=True, enable_builtin=False)
        service = EnrichmentService(storage)
        await service.start(disabled_settings)
        assert service._runner is None
        assert service._enrichers == []
        assert [(n, st) for n, _, st in service.enricher_banner_entries] == [
            ("musicbrainz", "disabled")
        ]
        await service.close()

        priority_settings = _make_settings(enabled=True, enable_builtin=True)
        priority_settings.enrichment.enrichers["musicbrainz"] = EnricherConfig(
            enabled=True, priority=7
        )
        service = EnrichmentService(storage)
        await service.start(priority_settings)
        try:
            assert service._runner is not None
            assert [e.id for e in service._enrichers] == ["musicbrainz"]
            assert service._enrichers[0].priority == 7
        finally:
            await service.close()
    finally:
        await storage.close()


@pytest.mark.asyncio
async def test_builtin_musicbrainz_persists_only_extra_enrichment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Built-in provider persists fields/sources under Track.extra["enrichment"]."""
    import httpx

    _patch_enricher_entry_points(monkeypatch, [])
    storage = await _make_storage(tmp_path)
    await storage.upsert(_make_mapping())

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/artist/artist-mbid"):
            return httpx.Response(
                200,
                json={
                    "id": "artist-mbid",
                    "genres": [{"name": "Rock"}],
                },
                request=request,
            )
        if path.endswith("/recording/rec-mbid"):
            return httpx.Response(
                200,
                json={
                    "id": "rec-mbid",
                    "isrc": "ABC123456789",
                    "first-release-year": 2020,
                    "artist-credit": [{"artist": {"id": "artist-mbid"}}],
                    "releases": [
                        {
                            "id": "release-mbid",
                            "artist-credit": [{"artist": {"id": "albumartist-mbid"}}],
                            "first-release-year": 2020,
                        }
                    ],
                },
                request=request,
            )
        return httpx.Response(
            200,
            json={"recordings": [{"id": "rec-mbid", "score": 95}]},
            request=request,
        )

    service = EnrichmentService(storage)
    await service.start(_make_settings(enabled=True, enable_builtin=True))
    try:
        provider = cast("MusicBrainzEnricher", service._enrichers[0])
        provider._transport = httpx.MockTransport(handler)
        provider._min_interval_seconds = 0.0

        await service.enrich_track("test:t1")
        assert service._background_tasks
        await asyncio.gather(*list(service._background_tasks))
        for _ in range(20):
            stored = await storage.get("test", "t1")
            if (
                stored is not None
                and stored.extra is not None
                and stored.extra.get("enrichment")
            ):
                break
            await asyncio.sleep(0.05)

        assert stored is not None
        assert stored.extra is not None
        assert set(stored.extra) == {"enrichment"}
        enrichment = stored.extra["enrichment"]
        assert enrichment["version"] == 1
        assert enrichment["fields"] == {
            "isrc": "ABC123456789",
            "year": 2020,
            "musicbrainz_trackid": "rec-mbid",
            "musicbrainz_albumid": "release-mbid",
            "musicbrainz_artistid": "artist-mbid",
            "musicbrainz_albumartistid": "albumartist-mbid",
            "artist_genres": ["Rock"],
        }
        assert set(enrichment["sources"]) == set(enrichment["fields"])
        for source in enrichment["sources"].values():
            assert source["enricher"] == "musicbrainz"
            assert "enriched_at" in source
            assert "refresh_after" in source
        # The legacy explicit track columns are untouched.
        assert stored.title == "Song"
        assert stored.artist == "Artist"
    finally:
        await service.close()
        await storage.close()


@pytest.mark.asyncio
async def test_builtin_musicbrainz_failure_leaves_track_untouched(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Upstream failures leave Track.extra untouched via the service/runner."""
    import httpx

    _patch_enricher_entry_points(monkeypatch, [])
    storage = await _make_storage(tmp_path)
    await storage.upsert(_make_mapping())

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "boom"}, request=request)

    service = EnrichmentService(storage)
    await service.start(_make_settings(enabled=True, enable_builtin=True))
    try:
        provider = cast("MusicBrainzEnricher", service._enrichers[0])
        provider._transport = httpx.MockTransport(handler)
        provider._min_interval_seconds = 0.0

        await service.enrich_track("test:t1")
        await asyncio.gather(*list(service._background_tasks))
        await asyncio.sleep(0.1)

        stored = await storage.get("test", "t1")
        assert stored is not None
        assert not stored.extra
    finally:
        await service.close()
        await storage.close()


@pytest.mark.asyncio
async def test_config_disabled_enricher_not_loaded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An enricher disabled via E3 config (enrichment.enrichers.<id>.enabled=false)
    is not loaded or called."""
    _patch_enricher_entry_points(
        monkeypatch,
        [_make_enricher_entry_point("disabled", _DisabledEnricher)],
    )

    settings = _make_settings(enabled=True, enable_builtin=False)
    settings.enrichment.enrichers["disabled"] = EnricherConfig(enabled=False)

    storage = await _make_storage(tmp_path)
    try:
        service = EnrichmentService(storage)
        await service.start(settings)

        assert service._runner is None
        assert service._enrichers == []

        await service.enrich_track("test:t1")
        await asyncio.sleep(0.1)
        assert len(service._background_tasks) == 0
    finally:
        await storage.close()


@pytest.mark.asyncio
async def test_enricher_banner_entries_none_before_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """enricher_banner_entries returns [] before start() captures the registry."""
    _patch_enricher_entry_points(monkeypatch, [])
    storage = await _make_storage(tmp_path)
    try:
        service = EnrichmentService(storage)
        assert service.enricher_banner_entries == []
    finally:
        await storage.close()


@pytest.mark.asyncio
async def test_enricher_banner_entries_disabled_mark(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """disabled enrichers show \"disabled\" status in banner entries."""
    _patch_enricher_entry_points(
        monkeypatch,
        [_make_enricher_entry_point("disabled", _DisabledEnricher)],
    )
    settings = _make_settings(enabled=True, enable_builtin=False)
    settings.enrichment.enrichers["disabled"] = EnricherConfig(enabled=False)

    storage = await _make_storage(tmp_path)
    try:
        service = EnrichmentService(storage)
        await service.start(settings)

        entries = service.enricher_banner_entries
        assert [(n, st) for n, _, st in entries] == [
            ("musicbrainz", "disabled"),
            ("disabled", "disabled"),
        ]
    finally:
        await storage.close()


@pytest.mark.asyncio
async def test_enricher_banner_entries_loaded_mark(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """enabled LOADED enrichers show \"loaded\" status with best-effort version."""
    _patch_enricher_entry_points(
        monkeypatch,
        [_make_enricher_entry_point("fast", _FastEnricher)],
    )

    storage = await _make_storage(tmp_path)
    try:
        service = EnrichmentService(storage)
        await service.start(_make_settings(enabled=True, enable_builtin=False))

        entries = service.enricher_banner_entries
        assert [(n, st) for n, _, st in entries] == [
            ("musicbrainz", "disabled"),
            ("fast", "loaded"),
        ]
    finally:
        await storage.close()


def test_dist_version_unknown_package_returns_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_dist_version returns None for a missing distribution."""
    from subshim.services.enrichment_service import _dist_version

    candidate = EnricherCandidate(
        name="does-not-exist-xyz",
        id="does-not-exist-xyz",
        source="does-not-exist-xyz#does-not-exist-xyz",
    )
    assert _dist_version(candidate) is None


@pytest.mark.asyncio
async def test_enrich_track_returns_immediately(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """enrich_track() returns without blocking even when enricher is slow."""
    _patch_enricher_entry_points(
        monkeypatch,
        [_make_enricher_entry_point("slow", _SlowEnricher)],
    )

    storage = await _make_storage(tmp_path)
    mapping = _make_mapping()
    await storage.upsert(mapping)

    service = EnrichmentService(storage)
    await service.start(_make_settings(enabled=True))

    start = asyncio.get_event_loop().time()
    await service.enrich_track("test:t1")
    elapsed = asyncio.get_event_loop().time() - start

    assert elapsed < 1.0
    assert len(service._background_tasks) == 1

    await service.close()
    await storage.close()


@pytest.mark.asyncio
async def test_enrichment_persists_through_storage_upsert(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Enrichment result is persisted via Track.extra["enrichment"]."""
    _patch_enricher_entry_points(
        monkeypatch,
        [_make_enricher_entry_point("fast", _FastEnricher)],
    )

    storage = await _make_storage(tmp_path)
    mapping = _make_mapping()
    await storage.upsert(mapping)

    service = EnrichmentService(storage)
    await service.start(_make_settings(enabled=True))

    await service.enrich_track("test:t1")
    await asyncio.sleep(1.0)

    stored = await storage.get("test", "t1")
    assert stored is not None
    assert stored.extra is not None
    enrichment = stored.extra.get("enrichment")
    assert enrichment is not None
    assert enrichment["fields"]["bpm"] == 120

    await service.close()
    await storage.close()


@pytest.mark.asyncio
async def test_graceful_close_cancels_pending(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """close() cancels and awaits in-flight enrichment tasks (no orphans)."""
    _patch_enricher_entry_points(
        monkeypatch,
        [_make_enricher_entry_point("slow", _SlowEnricher)],
    )

    storage = await _make_storage(tmp_path)
    mapping = _make_mapping()
    await storage.upsert(mapping)

    service = EnrichmentService(storage)
    await service.start(_make_settings(enabled=True))

    await service.enrich_track("test:t1")
    await asyncio.sleep(0.1)
    assert len(service._background_tasks) == 1

    await service.close()
    assert len(service._background_tasks) == 0
    assert service._runner is not None

    # Idempotent: second close is a no-op.
    await service.close()
    await storage.close()


# ---------------------------------------------------------------------------
# Error-handling branches
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_enricher_instance_failure_isolated(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An enricher class that raises on instantiation is marked FAILED."""
    _patch_enricher_entry_points(
        monkeypatch,
        [_make_enricher_entry_point("bad", _BadEnricher)],
    )

    storage = await _make_storage(tmp_path)
    try:
        service = EnrichmentService(storage)
        await service.start(_make_settings(enabled=True, enable_builtin=False))

        # The bad enricher failed to instantiate; no runner created.
        assert service._runner is None
        assert service._enrichers == []
        registry = service._candidate_registry
        assert registry is not None
        candidate = registry.get("bad")
        assert candidate is not None
        assert candidate.status.value == "failed"
        assert candidate.reason == "load_failed"
        assert candidate.error is not None
        assert "cannot construct" in candidate.error
        assert [(n, st) for n, _, st in service.enricher_banner_entries] == [
            ("musicbrainz", "disabled"),
            ("bad", "failed"),
        ]
    finally:
        await storage.close()


@pytest.mark.asyncio
async def test_enricher_instance_failure_leaves_healthy_sibling_loaded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A failed instantiation does not prevent healthy siblings from loading."""
    _patch_enricher_entry_points(
        monkeypatch,
        [
            _make_enricher_entry_point("bad", _BadEnricher),
            _make_enricher_entry_point("fast", _FastEnricher),
        ],
    )

    storage = await _make_storage(tmp_path)
    try:
        service = EnrichmentService(storage)
        await service.start(_make_settings(enabled=True, enable_builtin=False))

        assert service._runner is not None
        assert [e.id for e in service._enrichers] == ["fast"]
        assert {(n, st) for n, _, st in service.enricher_banner_entries} == {
            ("musicbrainz", "disabled"),
            ("bad", "failed"),
            ("fast", "loaded"),
        }
    finally:
        await storage.close()


@pytest.mark.asyncio
async def test_run_enrichment_mapping_not_found(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """_run_enrichment returns early when storage has no mapping for the track."""
    _patch_enricher_entry_points(
        monkeypatch,
        [_make_enricher_entry_point("fast", _FastEnricher)],
    )

    storage = await _make_storage(tmp_path)
    service = EnrichmentService(storage)
    await service.start(_make_settings(enabled=True))

    # Track not in storage: no error, just returns.
    await service._run_enrichment("test:missing")
    await asyncio.sleep(0.1)

    await service.close()
    await storage.close()


@pytest.mark.asyncio
async def test_run_enrichment_enricher_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Per-enricher errors are collected and logged, not raised."""
    _patch_enricher_entry_points(
        monkeypatch,
        [_make_enricher_entry_point("fail", _FailingEnricher)],
    )

    storage = await _make_storage(tmp_path)
    mapping = _make_mapping()
    await storage.upsert(mapping)

    service = EnrichmentService(storage)
    await service.start(_make_settings(enabled=True))

    await service.enrich_track("test:t1")
    await asyncio.sleep(0.5)

    # No exception propagates; enrichment errors are logged only.
    stored = await storage.get("test", "t1")
    assert stored is not None
    assert stored.extra is None or stored.extra.get("enrichment") is None

    await service.close()
    await storage.close()


@pytest.mark.asyncio
async def test_background_task_exception_is_caught(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An unexpected exception in _run_enrichment is caught and logged."""
    _patch_enricher_entry_points(
        monkeypatch,
        [_make_enricher_entry_point("crash", _CrashingEnricher)],
    )

    storage = await _make_storage(tmp_path)
    mapping = _make_mapping()
    await storage.upsert(mapping)

    service = EnrichmentService(storage)
    await service.start(_make_settings(enabled=True))

    await service.enrich_track("test:t1")
    await asyncio.sleep(0.5)

    # No exception propagates.
    stored = await storage.get("test", "t1")
    assert stored is not None
    assert stored.extra is None or stored.extra.get("enrichment") is None

    await service.close()
    await storage.close()


# ---------------------------------------------------------------------------
# _audio_source edge cases
# ---------------------------------------------------------------------------


def test_audio_source_no_local_path() -> None:
    """_audio_source returns None when track has no local_path."""
    track = Track(
        id="test:t1",
        provider="test",
        title="Song",
        artist="Artist",
        local_path="",
    )
    assert _audio_source(track) is None


def test_audio_source_with_local_path() -> None:
    """_audio_source builds AudioSource from local_path, guessing content type."""
    track = Track(
        id="test:t1",
        provider="test",
        title="Song",
        artist="Artist",
        local_path="/music/Artist/Album/track.mp3",
    )
    audio = _audio_source(track)
    assert audio is not None
    assert audio.track_id == "test:t1"
    assert audio.local_path == "/music/Artist/Album/track.mp3"
    assert audio.content_type == "audio/mpeg"


def test_audio_source_unknown_extension() -> None:
    """_audio_source still builds AudioSource when content type can't be guessed."""
    track = Track(
        id="test:t1",
        provider="test",
        title="Song",
        artist="Artist",
        local_path="/music/Artist/Album/track.unknown",
    )
    audio = _audio_source(track)
    assert audio is not None
    assert audio.content_type is None


# ---------------------------------------------------------------------------
# Runner callback branches
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_enrichment_cache_miss(tmp_path: Path) -> None:
    """_get_enrichment returns None for a track not in cache."""
    storage = await _make_storage(tmp_path)
    try:
        service = EnrichmentService(storage)
        assert service._get_enrichment("test:t1") is None
    finally:
        await storage.close()


@pytest.mark.asyncio
async def test_set_enrichment_writes_cache_and_persists(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """_set_enrichment writes to cache and schedules persistence."""
    _patch_enricher_entry_points(monkeypatch, [])

    storage = await _make_storage(tmp_path)
    mapping = _make_mapping()
    await storage.upsert(mapping)

    service = EnrichmentService(storage)
    await service.start(_make_settings(enabled=True))

    enrichment = {"version": 1, "fields": {"bpm": 120}, "sources": {}}
    service._set_enrichment("test:t1", enrichment)

    # Cache is updated synchronously.
    assert service._get_enrichment("test:t1") == enrichment

    # Persistence happens in background; wait for it.
    await asyncio.sleep(0.5)
    stored = await storage.get("test", "t1")
    assert stored is not None
    assert stored.extra is not None
    assert stored.extra.get("enrichment") == enrichment

    await service.close()
    await storage.close()


@pytest.mark.asyncio
async def test_close_idempotent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """close() can be called multiple times without error."""
    _patch_enricher_entry_points(monkeypatch, [])

    storage = await _make_storage(tmp_path)
    try:
        service = EnrichmentService(storage)
        await service.start(_make_settings(enabled=True))
        await service.close()
        await service.close()  # second close is a no-op
    finally:
        await storage.close()


# ---------------------------------------------------------------------------
# Persistence failure branch
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_persist_enrichment_failure_is_logged(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Storage upsert failure in _persist_enrichment is logged, not raised."""
    _patch_enricher_entry_points(monkeypatch, [])

    storage = await _make_storage(tmp_path)
    service = EnrichmentService(storage)
    await service.start(_make_settings(enabled=True))

    # _set_enrichment will call _persist_enrichment which calls upsert -> raises.
    service._set_enrichment("test:t1", {"version": 1, "fields": {}, "sources": {}})
    await asyncio.sleep(0.5)  # let background task run and be caught

    await service.close()


# ---------------------------------------------------------------------------
# Persisted enrichment reload (restart / cache-miss fallback)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_restart_uses_persisted_fresh_enrichment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Restart loads persisted future refresh_after and skips the enricher."""
    db_path = tmp_path / "library.db"
    storage = SQLiteTrackIndex(str(db_path))
    await storage.initialize()
    enrichment = _sample_enrichment()
    mapping = _make_mapping()
    mapping.extra = {"enrichment": enrichment, "r128_gain": -1.0}
    await storage.upsert(mapping)
    await storage.close()

    _patch_enricher_entry_points(
        monkeypatch, [_make_enricher_entry_point("fast", _CountingFastEnricher)]
    )
    _CountingFastEnricher.calls = 0
    storage = SQLiteTrackIndex(str(db_path))
    await storage.initialize()
    try:
        service = EnrichmentService(storage)
        await service.start(_make_settings(enabled=True))

        assert service._get_enrichment("test:t1") == enrichment
        result = await service.enrich_track_now("test:t1")
        assert _CountingFastEnricher.calls == 0
        assert result.patch["fields"] == {"bpm": 999}

        stored = await storage.get("test", "t1")
        assert stored is not None
        assert stored.extra is not None
        assert stored.extra["r128_gain"] == -1.0
        assert stored.extra["enrichment"] == enrichment
        await service.close()
    finally:
        await storage.close()


@pytest.mark.asyncio
async def test_restart_requeries_persisted_stale_enrichment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Persisted refresh_after in the past still triggers re-enrichment."""
    _patch_enricher_entry_points(
        monkeypatch, [_make_enricher_entry_point("fast", _CountingFastEnricher)]
    )
    _CountingFastEnricher.calls = 0
    storage = await _make_storage(tmp_path)
    mapping = _make_mapping()
    mapping.extra = {
        "enrichment": _sample_enrichment(
            refresh_after=datetime.now(UTC) - timedelta(days=1)
        )
    }
    await storage.upsert(mapping)
    try:
        service = EnrichmentService(storage)
        await service.start(_make_settings(enabled=True))

        result = await service.enrich_track_now("test:t1")
        assert _CountingFastEnricher.calls == 1
        assert result.patch["fields"]["bpm"] == 120
        await service.close()
    finally:
        await storage.close()


@pytest.mark.asyncio
async def test_cache_miss_fallback_loads_persisted_enrichment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A mapping persisted after start is picked up on cache-miss lookup."""
    _patch_enricher_entry_points(
        monkeypatch, [_make_enricher_entry_point("fast", _CountingFastEnricher)]
    )
    _CountingFastEnricher.calls = 0
    storage = await _make_storage(tmp_path)
    try:
        service = EnrichmentService(storage)
        await service.start(_make_settings(enabled=True))
        assert service._get_enrichment("test:t1") is None

        enrichment = _sample_enrichment()
        mapping = _make_mapping()
        mapping.extra = {"enrichment": enrichment}
        await storage.upsert(mapping)

        result = await service.enrich_track_now("test:t1")
        assert _CountingFastEnricher.calls == 0
        assert service._get_enrichment("test:t1") == enrichment
        assert result.patch["fields"] == {"bpm": 999}
        await service.close()
    finally:
        await storage.close()


@pytest.mark.parametrize(
    "extra",
    [
        {},
        {"enrichment": "not-a-dict"},
        {"enrichment": {"version": 1, "fields": [], "sources": {}}},
        {"enrichment": {"version": 1, "fields": {"bpm": 999}, "sources": []}},
        {
            "enrichment": {
                "version": 1,
                "fields": {"bpm": 999},
                "sources": {"bpm": "not-a-dict"},
            }
        },
    ],
)
@pytest.mark.asyncio
async def test_invalid_persisted_enrichment_is_safely_ignored(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    extra: dict[str, Any],
) -> None:
    """Malformed persisted enrichment shape falls back to re-enrichment."""
    _patch_enricher_entry_points(
        monkeypatch, [_make_enricher_entry_point("fast", _CountingFastEnricher)]
    )
    _CountingFastEnricher.calls = 0
    storage = await _make_storage(tmp_path)
    mapping = _make_mapping()
    mapping.extra = extra
    await storage.upsert(mapping)
    try:
        service = EnrichmentService(storage)
        await service.start(_make_settings(enabled=True))

        result = await service.enrich_track_now("test:t1")
        assert _CountingFastEnricher.calls == 1
        assert result.patch["fields"]["bpm"] == 120
        await service.close()
    finally:
        await storage.close()


@pytest.mark.parametrize(
    "extra",
    [
        None,
        "not-a-dict",
        ["not-a-dict"],
        {},
        {"enrichment": "not-a-dict"},
        {"enrichment": {"fields": [], "sources": {}}},
        {"enrichment": {"fields": {}, "sources": []}},
        {"enrichment": {"fields": {"bpm": 999}, "sources": {"bpm": "bad"}}},
    ],
)
def test_persisted_enrichment_rejects_invalid_shapes(extra: Any) -> None:
    assert _persisted_enrichment(extra) is None


@pytest.mark.parametrize("raw_extra", ["{not-json", "[]"])
@pytest.mark.asyncio
async def test_corrupt_persisted_json_is_ignored(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, raw_extra: str
) -> None:
    """Corrupt or non-object extra JSON behaves as no persisted enrichment."""
    db_path = tmp_path / "library.db"
    storage = SQLiteTrackIndex(str(db_path))
    await storage.initialize()
    await storage.upsert(_make_mapping())
    await storage.close()

    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE tracks SET extra = ? WHERE external_id = ?", (raw_extra, "t1"))
    conn.commit()
    conn.close()

    _patch_enricher_entry_points(
        monkeypatch, [_make_enricher_entry_point("fast", _CountingFastEnricher)]
    )
    _CountingFastEnricher.calls = 0
    storage = SQLiteTrackIndex(str(db_path))
    await storage.initialize()
    try:
        service = EnrichmentService(storage)
        await service.start(_make_settings(enabled=True))

        result = await service.enrich_track_now("test:t1")
        assert _CountingFastEnricher.calls == 1
        assert result.patch["fields"]["bpm"] == 120
        stored = await storage.get("test", "t1")
        assert stored is not None and stored.extra is not None
        assert stored.extra["enrichment"]["fields"]["bpm"] == 120
        await service.close()
    finally:
        await storage.close()


@pytest.mark.asyncio
async def test_preload_paginates_storage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Start loads every storage page of persisted enrichments."""
    storage = await _make_storage(tmp_path)
    calls: list[tuple[int, int]] = []
    mapping = _make_mapping()
    mapping.extra = {"enrichment": _sample_enrichment()}
    full_page = [mapping] * _PRELOAD_PAGE_SIZE

    async def fake_search(*, limit: int = 50, offset: int = 0) -> list[TrackMapping]:
        calls.append((limit, offset))
        return full_page if offset == 0 else []

    monkeypatch.setattr(storage, "search", fake_search)
    _patch_enricher_entry_points(monkeypatch, [])
    try:
        service = EnrichmentService(storage)
        await service.start(_make_settings(enabled=True))

        assert calls == [
            (_PRELOAD_PAGE_SIZE, 0),
            (_PRELOAD_PAGE_SIZE, _PRELOAD_PAGE_SIZE),
        ]
        assert service._get_enrichment("test:t1") is not None
        await service.close()
    finally:
        await storage.close()


@pytest.mark.asyncio
async def test_preload_failure_does_not_break_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A storage scan error logs and still starts the enrichment service."""
    storage = await _make_storage(tmp_path)

    async def failing_search(*, limit: int = 50, offset: int = 0) -> list[TrackMapping]:
        raise RuntimeError("scan failed")

    monkeypatch.setattr(storage, "search", failing_search)
    _patch_enricher_entry_points(
        monkeypatch, [_make_enricher_entry_point("fast", _FastEnricher)]
    )
    try:
        service = EnrichmentService(storage)
        await service.start(_make_settings(enabled=True))

        assert service._runner is not None
        await service.close()
    finally:
        await storage.close()
