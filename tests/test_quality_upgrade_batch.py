"""Batch library quality re-check tests (ADR-0038 section 7)."""

from __future__ import annotations

import asyncio
import hashlib
import sqlite3
from collections.abc import AsyncGenerator, AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest
import yaml

import subshim.services.quality_upgrade as quality_module
from subshim.core.config import Settings, load_config
from subshim.core.models import Quality, StreamHandle, Track
from subshim.core.provider import MusicProvider, ProviderFeature, ProviderRegistry
from subshim.core.storage import TrackMapping
from subshim.services.quality_upgrade import QualityUpgradeService
from subshim.storage.sqlite import SQLiteTrackIndex
from subshim.storage.sqlite_index import LibraryIndexStore

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)


class FakeProvider(MusicProvider):
    capabilities: ClassVar[frozenset[ProviderFeature]] = frozenset(
        {
            ProviderFeature.SEARCH,
            ProviderFeature.STREAM,
            ProviderFeature.GET_TRACK,
        }
    )

    def __init__(
        self,
        *,
        search_map: dict[str, list[Track]] | None = None,
        chunks: list[bytes] | None = None,
        content_type: str = "audio/flac",
        declared: int | None = None,
        fail_ids: set[str] | None = None,
        search_error: BaseException | None = None,
        search_gate: asyncio.Event | None = None,
    ) -> None:
        self.search_map = search_map or {}
        self.chunks = chunks or [b"new-bytes"]
        self.content_type = content_type
        self.declared = declared
        self.fail_ids = fail_ids or set()
        self.search_error = search_error
        self.search_gate = search_gate
        self.search_queries: list[str] = []
        self.open_ids: list[str] = []
        self.active_searches = 0
        self.max_active_searches = 0

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        self.search_queries.append(query)
        self.active_searches += 1
        self.max_active_searches = max(self.max_active_searches, self.active_searches)
        try:
            if self.search_gate is not None:
                await self.search_gate.wait()
            if self.search_error is not None:
                raise self.search_error
            await asyncio.sleep(0)
            return list(self.search_map.get(query, []))
        finally:
            self.active_searches -= 1

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        self.open_ids.append(track_id)
        if track_id in self.fail_ids:
            raise RuntimeError("upstream down")

        async def gen() -> AsyncIterator[bytes]:
            for chunk in self.chunks:
                yield chunk

        declared = (
            self.declared
            if self.declared is not None
            else sum(len(chunk) for chunk in self.chunks)
        )
        return StreamHandle(gen(), self.content_type, declared)


def _provider(provider_id: str = "other", **kwargs: Any) -> FakeProvider:
    provider_cls: type[FakeProvider] = type(
        provider_id,
        (FakeProvider,),
        {"id": provider_id, "name": provider_id},
    )
    return provider_cls(**kwargs)


def _registry(
    *providers: MusicProvider, default: MusicProvider | None = None
) -> ProviderRegistry:
    registry = ProviderRegistry()
    selected_default = default if default is not None else providers[0]
    for provider in providers:
        registry.register(
            provider,
            default=provider is selected_default,
            search_target=True,
        )
    return registry


def _track(
    provider_id: str,
    external_id: str,
    *,
    isrc: str | None = None,
    bitrate: int | None = 1411000,
    codec: str | None = "flac",
    title: str = "Candidate Song",
    artist: str = "Candidate Artist",
    duration_seconds: int | None = 200,
) -> Track:
    return Track(
        id=f"{provider_id}:{external_id}",
        provider=provider_id,
        title=title,
        artist=artist,
        duration_seconds=duration_seconds,
        isrc=isrc,
        bitrate=bitrate,
        codec=codec,
    )


def _write_config(
    tmp_path: Path,
    *,
    library_min: str = "MP3_320",
    upgrade_enabled: bool = True,
    upgrade_min: str | None = None,
    match_mode: str = "exact",
    ttl_days: int = 30,
) -> Path:
    downloads = tmp_path / "downloads"
    persisted = tmp_path / "persisted"
    downloads.mkdir(exist_ok=True)
    persisted.mkdir(exist_ok=True)
    upgrade: dict[str, Any] = {
        "enabled": upgrade_enabled,
        "on_playback": True,
        "match_mode": match_mode,
        "ttl_days": ttl_days,
    }
    if upgrade_min is not None:
        upgrade["min_quality"] = upgrade_min
    data = {
        "upstreams": [
            {
                "name": "test",
                "type": "local",
                "default": True,
                "priority": 10,
            }
        ],
        "clients": [{"username": "testuser", "password": "testpass"}],
        "storage": {"sqlite_path": str(tmp_path / "state.db")},
        "download": {
            "downloads_dir": str(downloads),
            "persisted_dir": str(persisted),
        },
        "library": {
            "min_quality": library_min,
            "quality_upgrade": upgrade,
        },
        "tagging": {"enabled": False, "embed_cover": False},
    }
    config_path = tmp_path / "config.yaml"
    config_path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return config_path


def _configure(tmp_path: Path, **kwargs: Any) -> Settings:
    return load_config(_write_config(tmp_path, **kwargs))


@pytest.fixture
async def storage(tmp_path: Path) -> AsyncGenerator[SQLiteTrackIndex, None]:
    index = SQLiteTrackIndex(str(tmp_path / "state.db"))
    await index.initialize()
    try:
        yield index
    finally:
        await index.close()


def _service(
    registry: ProviderRegistry,
    storage: SQLiteTrackIndex,
    settings: Settings,
    *,
    now: datetime = NOW,
) -> QualityUpgradeService:
    return QualityUpgradeService(
        registry,
        storage,
        now_factory=lambda: now,
        settings_getter=lambda: settings,
    )


async def _seed(
    storage: SQLiteTrackIndex,
    tmp_path: Path,
    *,
    provider: str = "yandex",
    external_id: str = "1",
    local_path: str = "Artist/Track.mp3",
    root: str = "downloads",
    content: bytes = b"old-bytes",
    write_file: bool = True,
    **overrides: Any,
) -> TrackMapping:
    path = tmp_path / root / local_path.replace("\\", "/")
    if write_file:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    fields: dict[str, Any] = {
        "provider": provider,
        "external_id": external_id,
        "local_path": local_path,
        "title": "Stored Song",
        "artist": "Stored Artist",
        "duration_seconds": 200,
        "downloaded_quality": "unknown",
        "downloaded_at": "2026-01-01T00:00:00Z",
        "bitrate": 128000,
        "codec": "mp3",
        "isrc": "US1",
    }
    fields.update(overrides)
    mapping = TrackMapping(**fields)
    await storage.upsert(mapping)
    return mapping


async def _seed_index(
    db_path: Path,
    *,
    root: str = "downloads",
    local_path: str,
    content: bytes,
    provider: str = "yandex",
    external_id: str = "1",
) -> None:
    store = LibraryIndexStore(db_path)
    await store.initialize()
    try:
        await store.upsert_file(
            root=root,
            local_path=local_path,
            provider=provider,
            external_id=external_id,
            file_size=len(content),
            mtime_ns=1_700_000_000_000_000_000,
            content_hash=hashlib.sha256(content).hexdigest(),
            first_seen_at="2026-01-01T00:00:00Z",
            last_seen_at="2026-01-01T00:00:00Z",
            last_scan_id=1,
        )
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_batch_selection_filters_orders_and_bounds(
    tmp_path: Path, storage: SQLiteTrackIndex
) -> None:
    settings = _configure(tmp_path)
    provider = _provider()
    service = _service(_registry(provider), storage, settings)

    await _seed(
        storage,
        tmp_path,
        external_id="a",
        local_path="Artist/a.mp3",
        quality_checked_at=None,
    )
    await _seed(
        storage,
        tmp_path,
        external_id="b",
        root="persisted",
        local_path="Artist/b.mp3",
        quality_checked_at="2026-11-01T00:00:00+00:00",
    )
    await _seed(
        storage,
        tmp_path,
        external_id="c",
        local_path="Artist/c.mp3",
        quality_checked_at="2026-12-02T12:00:00+00:00",
    )
    await _seed(
        storage,
        tmp_path,
        external_id="d",
        local_path="Artist/d.mp3",
        quality_checked_at="2026-12-03T00:00:00+00:00",
    )
    await _seed(
        storage,
        tmp_path,
        external_id="e",
        local_path="Artist/e.mp3",
        downloaded_quality="MP3_320",
        bitrate=320000,
        quality_checked_at=None,
    )
    await _seed(
        storage,
        tmp_path,
        external_id="f",
        local_path="Artist/f.mp3",
        bitrate=None,
        codec=None,
        downloaded_quality="unknown",
        quality_checked_at=None,
    )
    await _seed(
        storage,
        tmp_path,
        external_id="g",
        local_path="Missing/None.mp3",
        write_file=False,
        quality_checked_at=None,
    )
    await _seed(
        storage,
        tmp_path,
        external_id="h",
        local_path="Artist/h.mp3",
        quality_checked_at="2026-11-15T00:00:00+00:00",
    )

    candidates = await service.batch_candidates(max_candidates=2)
    assert [c.mapping.external_id for c in candidates] == ["a", "b"]
    assert candidates[0].library_root == "downloads"
    assert candidates[1].library_root == "persisted"
    assert candidates[0].current_quality.rank() == (0, 128000)
    assert candidates[0].threshold == "MP3_320"
    assert provider.search_queries == []

    all_candidates = await service.batch_candidates(max_candidates=10)
    assert [c.mapping.external_id for c in all_candidates] == ["a", "b", "h"]
    assert await service.batch_candidates(max_candidates=0) == []


@pytest.mark.asyncio
async def test_batch_threshold_uses_quality_upgrade_override(
    tmp_path: Path, storage: SQLiteTrackIndex
) -> None:
    settings = _configure(tmp_path, library_min="MP3_320", upgrade_min="FLAC")
    await _seed(
        storage,
        tmp_path,
        external_id="at-library-threshold",
        downloaded_quality="MP3_320",
        quality_checked_at=None,
    )
    service = _service(_registry(_provider()), storage, settings)
    candidates = await service.batch_candidates(max_candidates=10)
    assert [c.mapping.external_id for c in candidates] == ["at-library-threshold"]
    assert candidates[0].threshold == "FLAC"


@pytest.mark.asyncio
async def test_disabled_no_access_no_provider_queries(
    tmp_path: Path,
    storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _configure(tmp_path, upgrade_enabled=False)
    provider = _provider(search_map={"US1": [_track("other", "c1", isrc="US1")]})
    service = _service(_registry(provider), storage, settings)
    await _seed(storage, tmp_path, quality_checked_at=None)

    async def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("disabled quality upgrade accessed state")

    monkeypatch.setattr(storage, "count", boom)
    monkeypatch.setattr(storage, "search", boom)
    monkeypatch.setattr(storage, "claim_quality_check", boom)
    monkeypatch.setattr(storage, "update_quality_result", boom)

    assert await service.batch_candidates(max_candidates=5) == []
    assert await service.preview_batch(max_candidates=5) == []
    assert await service.apply_batch(max_candidates=5) == []
    assert provider.search_queries == []
    assert provider.open_ids == []


@pytest.mark.asyncio
async def test_dry_run_reports_availability_without_writes_or_streams(
    tmp_path: Path, storage: SQLiteTrackIndex
) -> None:
    settings = _configure(tmp_path, library_min="FLAC", ttl_days=30)
    provider = _provider(
        search_map={
            "US1": [_track("other", "c1", isrc="US1", bitrate=1411000)],
            "US2": [
                _track(
                    "other",
                    "c2",
                    isrc="US2",
                    bitrate=192000,
                    codec="mp3",
                )
            ],
        }
    )
    service = _service(_registry(provider), storage, settings)
    await _seed(
        storage,
        tmp_path,
        external_id="1",
        local_path="Artist/One.mp3",
        isrc="US1",
        content=b"old1",
    )
    await _seed(
        storage,
        tmp_path,
        external_id="2",
        local_path="Artist/Two.mp3",
        isrc="US2",
        content=b"old2",
    )

    outcomes = await service.preview_batch(max_candidates=10)

    assert [o.external_id for o in outcomes] == ["1", "2"]
    first, second = outcomes
    assert first.status == "available"
    assert first.upgrade_available is True
    assert first.best_quality == "flac:1411000"
    assert first.candidate_provider == "other"
    assert first.candidate_provider_type == "other"
    assert first.candidate_external_id == "c1"
    assert first.quality_match == {
        "kind": "isrc",
        "provider": "other",
        "external_id": "c1",
        "isrc": "US1",
    }
    assert second.status == "unavailable"
    assert second.upgrade_available is False
    assert second.best_quality == "mp3:192000"
    assert second.threshold == "FLAC"
    assert provider.search_queries == ["US1", "US2"]
    assert provider.open_ids == []

    for external_id in ("1", "2"):
        mapping = await storage.get("yandex", external_id)
        assert mapping is not None
        assert mapping.quality_checked_at is None
        assert mapping.best_quality is None
        assert mapping.best_provider is None
        assert mapping.quality_match is None
    assert (tmp_path / "downloads" / "Artist" / "One.mp3").read_bytes() == b"old1"
    assert (tmp_path / "downloads" / "Artist" / "Two.mp3").read_bytes() == b"old2"
    assert not (tmp_path / "library-index.db").exists()


@pytest.mark.asyncio
async def test_dry_run_match_modes_and_missing_identifiers(
    tmp_path: Path, storage: SQLiteTrackIndex
) -> None:
    hit = _track(
        "other",
        "fallback-hit",
        isrc=None,
        title="Stored Song",
        artist="Stored Artist",
        duration_seconds=201,
    )
    exact_settings = _configure(tmp_path, library_min="FLAC", match_mode="exact")
    exact_provider = _provider(search_map={"Stored Artist Stored Song": [hit]})
    await _seed(
        storage,
        tmp_path,
        external_id="1",
        isrc=None,
        quality_checked_at=None,
    )
    exact = _service(_registry(exact_provider), storage, exact_settings)
    outcomes = await exact.preview_batch(max_candidates=10)
    assert outcomes[0].status == "unavailable"
    assert outcomes[0].best_quality is None
    assert exact_provider.search_queries == []

    fallback_settings = _configure(
        tmp_path, library_min="FLAC", match_mode="exact+fallback"
    )
    fallback_provider = _provider(search_map={"Stored Artist Stored Song": [hit]})
    await _seed(
        storage,
        tmp_path,
        external_id="2",
        isrc=None,
        local_path="Artist/Two.mp3",
        title="Stored Song",
        artist="Stored Artist",
        duration_seconds=200,
        quality_checked_at=None,
    )
    fallback = _service(_registry(fallback_provider), storage, fallback_settings)
    outcomes = await fallback.preview_batch(max_candidates=10)
    fallback_outcomes = [o for o in outcomes if o.external_id == "2"]
    assert fallback_outcomes[0].status == "available"
    assert fallback_outcomes[0].best_quality == "flac:1411000"
    assert fallback_outcomes[0].quality_match is not None
    assert fallback_outcomes[0].quality_match["kind"] == "title_artist_duration"
    assert fallback_provider.search_queries == [
        "Stored Artist Stored Song",
        "Stored Artist Stored Song",
    ]


@pytest.mark.asyncio
async def test_preview_batch_reports_per_track_exception_and_continues(
    tmp_path: Path, storage: SQLiteTrackIndex, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _configure(tmp_path, library_min="FLAC")
    provider = _provider(search_map={})
    await _seed(
        storage,
        tmp_path,
        external_id="1",
        local_path="Artist/One.mp3",
        isrc="US1",
    )
    await _seed(
        storage,
        tmp_path,
        external_id="2",
        local_path="Artist/Two.mp3",
        isrc="US2",
    )
    service = _service(_registry(provider), storage, settings)
    assert await service.preview_batch(max_candidates=0) == []
    original_evaluate = service._evaluate_mapping

    async def flaky_evaluate(
        mapping: TrackMapping,
        provider_id: str,
        external_id: str,
        current_settings: Any,
        threshold_rank: tuple[int, int],
    ) -> Any:
        if external_id == "1":
            raise RuntimeError("preview boom")
        return await original_evaluate(
            mapping,
            provider_id,
            external_id,
            current_settings,
            threshold_rank,
        )

    monkeypatch.setattr(service, "_evaluate_mapping", flaky_evaluate)
    outcomes = await service.preview_batch(max_candidates=10)
    assert [outcome.status for outcome in outcomes] == ["failed", "unavailable"]
    assert outcomes[0].external_id == "1"
    assert outcomes[0].error == "preview boom"
    assert outcomes[1].external_id == "2"
    assert outcomes[1].error is None


@pytest.mark.asyncio
async def test_apply_batch_replaces_updates_state_and_continues_after_failure(
    tmp_path: Path,
    storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _configure(tmp_path, library_min="FLAC", ttl_days=30)
    old1 = b"old-bytes-1"
    old2 = b"old-bytes-2"
    new2 = b"brand-new-flac-bytes"
    provider = _provider(
        search_map={
            "US1": [_track("other", "bad", isrc="US1")],
            "US2": [_track("other", "good", isrc="US2")],
        },
        chunks=[new2[:5], new2[5:]],
        content_type="audio/flac",
        declared=len(new2),
        fail_ids={"bad"},
    )
    service = _service(_registry(provider), storage, settings)
    monkeypatch.setattr(
        quality_module,
        "read_audio_info",
        lambda path: SimpleNamespace(bitrate=1411000, codec="flac"),
    )
    await _seed(
        storage,
        tmp_path,
        external_id="1",
        local_path="Artist/One.mp3",
        isrc="US1",
        content=old1,
        quality_checked_at=None,
    )
    await _seed(
        storage,
        tmp_path,
        external_id="2",
        local_path="Artist/Two.mp3",
        isrc="US2",
        content=old2,
        quality_checked_at=None,
    )
    index_db = tmp_path / "library-index.db"
    await _seed_index(
        index_db,
        local_path="Artist/One.mp3",
        content=old1,
        external_id="1",
    )
    await _seed_index(
        index_db,
        local_path="Artist/Two.mp3",
        content=old2,
        external_id="2",
    )

    outcomes = await service.apply_batch(max_candidates=10)

    assert [o.status for o in outcomes] == ["failed", "applied"]
    assert outcomes[0].claimed is True
    assert outcomes[0].error is not None
    assert "provider=other/bad" in outcomes[0].error or "track=bad" in outcomes[0].error
    assert outcomes[0].candidate_external_id == "bad"
    assert outcomes[1].quality_match is not None
    assert outcomes[1].quality_match["kind"] == "isrc"
    assert provider.search_queries == ["US1", "US2"]
    assert "bad" in provider.open_ids
    assert "good" in provider.open_ids

    assert (tmp_path / "downloads" / "Artist" / "One.mp3").read_bytes() == old1
    assert (tmp_path / "downloads" / "Artist" / "Two.mp3").read_bytes() == new2
    assert not list((tmp_path / "downloads").rglob("*.part-*"))
    trashed = tmp_path / "downloads" / ".trash" / "Artist" / "Two.mp3"
    assert trashed.read_bytes() == old2

    failed = await storage.get("yandex", "1")
    assert failed is not None
    assert failed.quality_checked_at == NOW.isoformat()
    assert failed.best_quality == "flac:1411000"
    assert failed.best_provider == "other"
    assert failed.local_path == "Artist/One.mp3"

    applied = await storage.get("yandex", "2")
    assert applied is not None
    assert applied.quality_checked_at == NOW.isoformat()
    assert applied.best_quality == "flac:1411000"
    assert applied.best_provider == "other"
    assert applied.bitrate == 1411000
    assert applied.codec == "flac"
    assert applied.file_size == len(new2)
    assert applied.content_hash == hashlib.sha256(new2).hexdigest()

    with sqlite3.connect(index_db) as conn:
        row = conn.execute(
            "SELECT content_hash, file_size FROM library_files "
            "WHERE root = ? AND local_path = ?",
            ("downloads", "Artist/Two.mp3"),
        ).fetchone()
        assert row == (hashlib.sha256(new2).hexdigest(), len(new2))
        failed_row = conn.execute(
            "SELECT content_hash FROM library_files WHERE root = ? AND local_path = ?",
            ("downloads", "Artist/One.mp3"),
        ).fetchone()
        assert failed_row == (hashlib.sha256(old1).hexdigest(),)


@pytest.mark.asyncio
async def test_apply_batch_reports_claim_exception_and_continues(
    tmp_path: Path, storage: SQLiteTrackIndex, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _configure(tmp_path, library_min="FLAC")
    provider = _provider(search_map={})
    await _seed(
        storage,
        tmp_path,
        external_id="1",
        local_path="Artist/One.mp3",
        isrc="US1",
    )
    await _seed(
        storage,
        tmp_path,
        external_id="2",
        local_path="Artist/Two.mp3",
        isrc="US2",
    )
    service = _service(_registry(provider), storage, settings)
    assert await service.apply_batch(max_candidates=0) == []
    original_claim = storage.claim_quality_check

    async def flaky_claim(
        provider_id: str,
        external_id: str,
        *,
        now: str,
        cutoff: str,
    ) -> bool:
        if external_id == "1":
            raise RuntimeError("claim boom")
        return await original_claim(provider_id, external_id, now=now, cutoff=cutoff)

    monkeypatch.setattr(storage, "claim_quality_check", flaky_claim)
    outcomes = await service.apply_batch(max_candidates=10)
    assert [outcome.status for outcome in outcomes] == ["failed", "skipped"]
    assert outcomes[0].external_id == "1"
    assert outcomes[0].error == "claim boom"
    assert outcomes[0].claimed is False
    assert outcomes[1].external_id == "2"
    assert outcomes[1].claimed is True
    assert outcomes[1].error is None


@pytest.mark.asyncio
async def test_apply_batch_skips_claim_collision_without_search(
    tmp_path: Path,
    storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _configure(tmp_path, library_min="FLAC")
    provider = _provider(search_map={"US1": [_track("other", "c1", isrc="US1")]})
    service = _service(_registry(provider), storage, settings)
    await _seed(storage, tmp_path, quality_checked_at=None)

    async def claimed_by_other(*args: Any, **kwargs: Any) -> bool:
        return False

    monkeypatch.setattr(storage, "claim_quality_check", claimed_by_other)
    outcomes = await service.apply_batch(max_candidates=5)
    assert len(outcomes) == 1
    assert outcomes[0].status == "skipped"
    assert outcomes[0].claimed is False
    assert provider.search_queries == []
    mapping = await storage.get("yandex", "1")
    assert mapping is not None
    assert mapping.quality_checked_at is None


@pytest.mark.asyncio
async def test_apply_batch_second_run_skips_fresh_ttl(
    tmp_path: Path, storage: SQLiteTrackIndex
) -> None:
    settings = _configure(tmp_path, library_min="FLAC", ttl_days=30)
    provider = _provider(search_map={})
    service = _service(_registry(provider), storage, settings)
    await _seed(storage, tmp_path, quality_checked_at=None)

    first = await service.apply_batch(max_candidates=5)
    assert first[0].status == "skipped"
    assert provider.search_queries == ["US1"]
    mapping = await storage.get("yandex", "1")
    assert mapping is not None
    assert mapping.quality_checked_at == NOW.isoformat()

    second = await service.apply_batch(max_candidates=5)
    assert second == []
    assert provider.search_queries == ["US1"]

    later = _service(
        _registry(provider),
        storage,
        settings,
        now=NOW + timedelta(days=31),
    )
    third = await later.apply_batch(max_candidates=5)
    assert len(third) == 1
    assert provider.search_queries == ["US1", "US1"]


@pytest.mark.asyncio
async def test_interrupted_claim_persists_until_ttl(
    tmp_path: Path, storage: SQLiteTrackIndex
) -> None:
    settings = _configure(tmp_path, library_min="FLAC", ttl_days=30)
    gate = asyncio.Event()
    provider = _provider(search_gate=gate)
    service = _service(_registry(provider), storage, settings)
    await _seed(storage, tmp_path, quality_checked_at=None)

    task = asyncio.create_task(service.apply_batch(max_candidates=5))
    for _ in range(100):
        if provider.search_queries:
            break
        await asyncio.sleep(0)
    assert provider.search_queries == ["US1"]
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    mapping = await storage.get("yandex", "1")
    assert mapping is not None
    assert mapping.quality_checked_at == NOW.isoformat()
    assert provider.open_ids == []

    second_provider = _provider(search_map={})
    second = _service(_registry(second_provider), storage, settings)
    assert await second.apply_batch(max_candidates=5) == []
    assert second_provider.search_queries == []

    later_provider = _provider(search_map={})
    later = _service(
        _registry(later_provider),
        storage,
        settings,
        now=NOW + timedelta(days=31),
    )
    outcomes = await later.apply_batch(max_candidates=5)
    assert len(outcomes) == 1
    assert later_provider.search_queries == ["US1"]


@pytest.mark.asyncio
async def test_overlapping_batches_claim_once(
    tmp_path: Path, storage: SQLiteTrackIndex
) -> None:
    settings = _configure(tmp_path, library_min="FLAC")
    gate = asyncio.Event()
    provider = _provider(search_gate=gate)
    first = _service(_registry(provider), storage, settings)
    second = _service(_registry(provider), storage, settings)
    await _seed(storage, tmp_path, quality_checked_at=None)

    task = asyncio.create_task(first.apply_batch(max_candidates=5))
    for _ in range(100):
        if provider.search_queries:
            break
        await asyncio.sleep(0)
    assert provider.search_queries == ["US1"]

    overlapping = await second.apply_batch(max_candidates=5)
    assert overlapping == []
    assert provider.search_queries == ["US1"]
    gate.set()
    outcomes = await task
    assert len(outcomes) == 1
    assert provider.search_queries == ["US1"]


@pytest.mark.asyncio
async def test_batch_skips_open_circuit_without_provider_call(
    tmp_path: Path,
    storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from subshim.core.circuit_breaker import CircuitOpenError

    settings = _configure(tmp_path, library_min="FLAC")
    provider = _provider(search_map={"US1": [_track("other", "c1", isrc="US1")]})
    service = _service(_registry(provider), storage, settings)
    await _seed(storage, tmp_path, quality_checked_at=None)

    async def circuit_open(*args: Any, **kwargs: Any) -> Any:
        raise CircuitOpenError("open", provider="other", host="example.test")

    monkeypatch.setattr(quality_module, "call_provider", circuit_open)
    outcomes = await service.apply_batch(max_candidates=5)
    assert len(outcomes) == 1
    assert outcomes[0].status == "skipped"
    assert provider.search_queries == []
    assert provider.open_ids == []
    mapping = await storage.get("yandex", "1")
    assert mapping is not None
    assert mapping.quality_checked_at == NOW.isoformat()


@pytest.mark.asyncio
async def test_batch_is_sequential_no_burst(
    tmp_path: Path, storage: SQLiteTrackIndex
) -> None:
    settings = _configure(tmp_path, library_min="FLAC")
    provider = _provider(
        search_map={
            "US1": [_track("other", "c1", isrc="US1")],
            "US2": [_track("other", "c2", isrc="US2")],
        }
    )
    service = _service(_registry(provider), storage, settings)
    await _seed(storage, tmp_path, external_id="1", isrc="US1", quality_checked_at=None)
    await _seed(
        storage,
        tmp_path,
        external_id="2",
        local_path="Artist/Two.mp3",
        isrc="US2",
        quality_checked_at=None,
    )

    outcomes = await service.preview_batch(max_candidates=10)
    assert [o.external_id for o in outcomes] == ["1", "2"]
    assert provider.max_active_searches == 1
    assert provider.search_queries == ["US1", "US2"]


@pytest.mark.asyncio
async def test_batch_windows_and_posix_paths_resolve_and_apply(
    tmp_path: Path,
    storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _configure(tmp_path, library_min="FLAC")
    new_downloads = b"new-downloads"
    new_persisted = b"new-persisted"
    provider = _provider(
        search_map={
            "US1": [_track("other", "c1", isrc="US1")],
            "US2": [_track("other", "c2", isrc="US2")],
        },
        chunks=[new_persisted],
        content_type="audio/flac",
        declared=len(new_persisted),
    )
    service = _service(_registry(provider), storage, settings)
    monkeypatch.setattr(
        quality_module,
        "read_audio_info",
        lambda path: SimpleNamespace(bitrate=1411000, codec="flac"),
    )
    await _seed(
        storage,
        tmp_path,
        external_id="1",
        local_path="Artist\\Windows.mp3",
        root="downloads",
        isrc="US1",
        content=b"old-downloads",
        quality_checked_at=None,
    )
    await _seed(
        storage,
        tmp_path,
        external_id="2",
        local_path="Album/Song.flac",
        root="persisted",
        isrc="US2",
        content=b"old-persisted",
        quality_checked_at=None,
    )
    # Re-seed track 1 with explicit different bytes for its provider stream.
    provider.search_map["US1"] = [
        _track("other", "c-downloads", isrc="US1", bitrate=1411000)
    ]
    provider.search_map["US2"] = [
        _track("other", "c-persisted", isrc="US2", bitrate=1411000)
    ]
    orig_open = provider.open_stream

    async def open_stream(track_id: str, *, quality: Any = None) -> StreamHandle:
        if track_id == "c-downloads":

            async def gen() -> AsyncIterator[bytes]:
                yield new_downloads

            provider.open_ids.append(track_id)
            return StreamHandle(gen(), "audio/flac", len(new_downloads))
        return await orig_open(track_id, quality=quality)

    provider.open_stream = open_stream  # type: ignore[method-assign]

    outcomes = await service.preview_batch(max_candidates=10)
    assert [o.local_path for o in outcomes] == [
        "Artist\\Windows.mp3",
        "Album/Song.flac",
    ]
    assert [o.library_root for o in outcomes] == ["downloads", "persisted"]

    outcomes = await service.apply_batch(max_candidates=10)
    assert [o.status for o in outcomes] == ["applied", "applied"]
    assert (tmp_path / "downloads" / "Artist" / "Windows.mp3").read_bytes() == (
        new_downloads
    )
    assert (tmp_path / "persisted" / "Album" / "Song.flac").read_bytes() == (
        new_persisted
    )


@pytest.mark.asyncio
async def test_batch_rejects_traversal_and_absolute_paths(
    tmp_path: Path, storage: SQLiteTrackIndex
) -> None:
    settings = _configure(tmp_path, library_min="FLAC")
    service = _service(_registry(_provider()), storage, settings)
    outside = tmp_path / "outside.mp3"
    outside.write_bytes(b"outside")
    await _seed(
        storage,
        tmp_path,
        external_id="1",
        local_path="../outside.mp3",
        write_file=False,
        quality_checked_at=None,
    )
    await _seed(
        storage,
        tmp_path,
        external_id="2",
        local_path="C:\\outside.mp3",
        write_file=False,
        quality_checked_at=None,
    )
    await _seed(
        storage,
        tmp_path,
        external_id="3",
        local_path="/etc/passwd",
        write_file=False,
        quality_checked_at=None,
    )
    assert await service.batch_candidates(max_candidates=10) == []
