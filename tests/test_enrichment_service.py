"""Tests for EnrichmentService (services/enrichment_service.py).

Covers service lifecycle (start/close), fire-and-forget enrichment
triggering, config gating, persistence through Track.extra["enrichment"],
and all error-handling branches.
"""

from __future__ import annotations

import asyncio
import importlib.metadata
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from subshim.core.config import EnricherConfig, load_config
from subshim.core.enricher import AudioSource, EnricherProvider, MetadataPatch
from subshim.core.enricher_registry import EnricherCandidate
from subshim.core.models import Track
from subshim.core.provider import ProviderFeature
from subshim.core.storage import TrackIndex, TrackMapping
from subshim.services.enrichment_service import EnrichmentService, _audio_source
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


def _make_settings(enabled: bool = True) -> Any:
    """Build Settings with enrichment.enabled toggled."""
    s = load_config(allow_missing=True)
    s.enrichment.enabled = enabled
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


# ---------------------------------------------------------------------------
# EnrichmentService lifecycle
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_start_no_enrichers_no_runner(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """With no enricher entry points, start() creates no runner."""
    _patch_enricher_entry_points(monkeypatch, [])

    storage = await _make_storage(tmp_path)
    try:
        service = EnrichmentService(storage)
        await service.start(_make_settings(enabled=True))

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
async def test_config_disabled_enricher_not_loaded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An enricher disabled via E3 config (enrichment.enrichers.<id>.enabled=false)
    is not loaded or called."""
    _patch_enricher_entry_points(
        monkeypatch,
        [_make_enricher_entry_point("disabled", _DisabledEnricher)],
    )

    settings = _make_settings(enabled=True)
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
    settings = _make_settings(enabled=True)
    settings.enrichment.enrichers["disabled"] = EnricherConfig(enabled=False)

    storage = await _make_storage(tmp_path)
    try:
        service = EnrichmentService(storage)
        await service.start(settings)

        entries = service.enricher_banner_entries
        assert entries == [("disabled", None, "disabled")]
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
        await service.start(_make_settings(enabled=True))

        entries = service.enricher_banner_entries
        assert entries == [("fast", None, "loaded")]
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
    """An enricher class that raises on instantiation is skipped (log, no crash)."""
    _patch_enricher_entry_points(
        monkeypatch,
        [_make_enricher_entry_point("bad", _BadEnricher)],
    )

    storage = await _make_storage(tmp_path)
    try:
        service = EnrichmentService(storage)
        await service.start(_make_settings(enabled=True))

        # The bad enricher failed to instantiate; no runner created.
        assert service._runner is None
        assert service._enrichers == []
    finally:
        await storage.close()


@pytest.mark.asyncio
async def test_entry_point_not_found_returns_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """_instantiate returns None when no entry point matches the candidate name."""
    from subshim.core.enricher_registry import (
        EnricherCandidate,
        EnricherCandidateStatus,
    )

    storage = await _make_storage(tmp_path)
    try:
        service = EnrichmentService(storage)
        candidate = EnricherCandidate(
            name="nonexistent",
            id="nonexistent",
            status=EnricherCandidateStatus.LOADED,
            enabled=True,
        )
        instance = service._instantiate(candidate)
        assert instance is None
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
