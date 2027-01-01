"""Integration tests for quality-upgrade apply, replace options, and helpers."""

from __future__ import annotations

import asyncio
import hashlib
import os
import time
from collections.abc import AsyncGenerator, AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar, cast

import pytest
import yaml
from structlog.testing import capture_logs

import subshim.services.quality_upgrade as quality_module
import subshim.services.upgrade_apply as upgrade_apply_module
from subshim.core.config import Settings, load_config
from subshim.core.models import (
    Album,
    Artist,
    Quality,
    StreamHandle,
    Track,
    TrackMetadata,
)
from subshim.core.provider import MusicProvider, ProviderFeature, ProviderRegistry
from subshim.core.storage import TrackMapping
from subshim.services.quality_upgrade import QualityUpgradeService
from subshim.services.replace import ReplaceError, replace_track
from subshim.services.upgrade_apply import (
    StreamFetchError,
    UpgradeCandidate,
    UpgradePrepareError,
    apply_candidate,
)
from subshim.storage.sqlite import SQLiteTrackIndex
from subshim.storage.sqlite_index import LibraryIndexStore

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)


class FakeProvider(MusicProvider):
    id = "fake"
    name = "Fake"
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
        gate_after_first: asyncio.Event | None = None,
    ) -> None:
        self._search_map = search_map or {}
        self._chunks = chunks if chunks is not None else [b"new-bytes"]
        self._content_type = content_type
        self._declared = declared
        self._gate_after_first = gate_after_first
        self.search_calls: list[tuple[str, int]] = []
        self.open_calls: list[tuple[str, Quality | None]] = []
        self.stream_started = asyncio.Event()

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        self.search_calls.append((query, limit))
        return list(self._search_map.get(query, []))

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Album | None:
        return None

    async def get_artist(self, artist_id: str) -> Artist | None:
        return None

    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        self.open_calls.append((track_id, quality))

        async def gen() -> AsyncIterator[bytes]:
            for index, chunk in enumerate(self._chunks):
                if index == 1 and self._gate_after_first is not None:
                    self.stream_started.set()
                    await self._gate_after_first.wait()
                yield chunk
            if len(self._chunks) <= 1 and self._gate_after_first is not None:
                self.stream_started.set()
                await self._gate_after_first.wait()

        return StreamHandle(gen(), self._content_type, self._declared)


class SlowlyOpeningProvider(FakeProvider):
    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        self.stream_started.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


class RecordingIndexStore:
    def __init__(self) -> None:
        self.initialized = 0
        self.closed = 0

    async def initialize(self) -> None:
        self.initialized += 1

    async def close(self) -> None:
        self.closed += 1


class FailingInitializeStore:
    def __init__(self) -> None:
        self.closed = 0

    async def initialize(self) -> None:
        raise RuntimeError("index init failed")

    async def close(self) -> None:
        self.closed += 1


class CloseFailingStore(LibraryIndexStore):
    async def close(self) -> None:
        await super().close()
        raise RuntimeError("index close failed")


def _provider(
    provider_id: str,
    *,
    base: type[FakeProvider] = FakeProvider,
    **kwargs: Any,
) -> FakeProvider:
    cls = type(provider_id, (base,), {"id": provider_id, "name": provider_id})
    return cast(FakeProvider, cls(**kwargs))


def _track(
    provider: str,
    external_id: str,
    *,
    isrc: str = "US1",
    bitrate: int | None = 1411000,
    codec: str | None = "flac",
    title: str = "Stored Song",
    artist: str = "Stored Artist",
) -> Track:
    return Track(
        id=f"{provider}:{external_id}",
        provider=provider,
        title=title,
        artist=artist,
        duration_seconds=200,
        isrc=isrc,
        bitrate=bitrate,
        codec=codec,
    )


def _configure(
    tmp_path: Path,
    *,
    library: dict[str, Any] | None = None,
    tagging: dict[str, Any] | None = None,
) -> Settings:
    downloads = tmp_path / "downloads"
    persisted = tmp_path / "persisted"
    downloads.mkdir(exist_ok=True)
    persisted.mkdir(exist_ok=True)
    data: dict[str, Any] = {
        "upstreams": [
            {"name": "test", "type": "local", "default": True, "priority": 10}
        ],
        "clients": [{"username": "u", "password": "p"}],
        "download": {
            "downloads_dir": str(downloads),
            "persisted_dir": str(persisted),
        },
        "storage": {"sqlite_path": str(tmp_path / "state.db")},
    }
    if library is not None:
        data["library"] = library
    if tagging is not None:
        data["tagging"] = tagging
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return load_config(path)


def _library() -> dict[str, Any]:
    return {
        "min_quality": "MP3_320",
        "quality_upgrade": {"enabled": True, "match_mode": "exact"},
    }


def _registry(*providers: FakeProvider) -> ProviderRegistry:
    registry = ProviderRegistry()
    for index, provider in enumerate(providers):
        registry.register(provider, default=index == 0)
    return registry


@pytest.fixture
async def storage(tmp_path: Path) -> AsyncGenerator[SQLiteTrackIndex, None]:
    index = SQLiteTrackIndex(str(tmp_path / "state.db"))
    await index.initialize()
    try:
        yield index
    finally:
        await index.close()


@pytest.fixture
async def index_store(tmp_path: Path) -> AsyncGenerator[LibraryIndexStore, None]:
    store = LibraryIndexStore(tmp_path / "library-index.db")
    await store.initialize()
    try:
        yield store
    finally:
        await store.close()


async def _seed(
    storage: SQLiteTrackIndex,
    tmp_path: Path,
    *,
    local_path: str = "Artist/Track.mp3",
    content: bytes = b"old-bytes",
    **overrides: Any,
) -> TrackMapping:
    path = tmp_path / "downloads" / local_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    fields: dict[str, Any] = {
        "provider": "yandex",
        "external_id": "1",
        "local_path": local_path,
        "title": "Stored Song",
        "artist": "Stored Artist",
        "duration_seconds": 200,
        "downloaded_quality": "unknown",
        "downloaded_at": "2026-01-01T00:00:00Z",
        "bitrate": 128000,
        "codec": "mp3",
        "isrc": " us1 ",
    }
    fields.update(overrides)
    mapping = TrackMapping(**fields)
    await storage.upsert(mapping)
    return mapping


async def _seed_index(
    index_store: LibraryIndexStore,
    *,
    local_path: str = "Artist/Track.mp3",
    content: bytes = b"old-bytes",
    provider: str = "yandex",
    external_id: str = "1",
) -> None:
    await index_store.upsert_file(
        root="downloads",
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


def _service(
    registry: ProviderRegistry,
    storage: SQLiteTrackIndex,
    settings: Settings,
    **kwargs: Any,
) -> QualityUpgradeService:
    return QualityUpgradeService(
        registry,
        storage,
        now_factory=lambda: NOW,
        settings_getter=lambda: settings,
        **kwargs,
    )


@pytest.mark.asyncio
async def test_service_upgrade_applies_file_updates_state_and_preserves_sidecars(
    tmp_path: Path,
    storage: SQLiteTrackIndex,
    index_store: LibraryIndexStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _configure(
        tmp_path,
        library=_library(),
        tagging={"enabled": False, "embed_cover": False},
    )
    old_bytes = b"old-mp3-bytes"
    mapping = await _seed(storage, tmp_path, content=old_bytes, cover_url="cover-1")
    await _seed_index(index_store, content=old_bytes)
    dest = tmp_path / "downloads" / "Artist" / "Track.mp3"
    lrc = dest.with_suffix(".lrc")
    cover = dest.with_suffix(".jpg")
    lrc.write_text("[00:00] lyric", encoding="utf-8")
    cover.write_bytes(b"sidecar-cover")
    new_bytes = b"new-flac-bytes"
    own = _provider("yandex")
    other = _provider(
        "other",
        search_map={"US1": [_track("other", "c1")]},
        chunks=[new_bytes[:4], new_bytes[4:]],
        content_type="audio/flac",
        declared=len(new_bytes),
    )
    monkeypatch.setattr(
        quality_module,
        "read_audio_info",
        lambda path: SimpleNamespace(bitrate=1411000, codec="flac"),
    )
    service = _service(_registry(own, other), storage, settings)

    before = time.time()
    task = await service.trigger_after_playback("yandex:1")
    assert task is not None
    await service.wait_idle()
    after = time.time()

    assert mapping.local_path == "Artist/Track.mp3"
    assert dest.read_bytes() == new_bytes
    trash = tmp_path / "downloads" / ".trash" / "Artist" / "Track.mp3"
    assert trash.read_bytes() == old_bytes
    assert before - 5 <= trash.stat().st_mtime <= after + 5
    assert lrc.is_file()
    assert lrc.read_text(encoding="utf-8") == "[00:00] lyric"
    assert cover.read_bytes() == b"sidecar-cover"
    assert list(dest.parent.glob("*.part-*")) == []
    assert other.open_calls == [("c1", Quality.LOSSLESS)]

    got = await storage.get("yandex", "1")
    assert got is not None
    assert got.bitrate == 1411000
    assert got.codec == "flac"
    assert got.file_size == len(new_bytes)
    assert got.content_hash == hashlib.sha256(new_bytes).hexdigest()
    assert got.quality_checked_at == NOW.isoformat()
    assert got.best_quality == "flac:1411000"
    assert got.best_provider == "other"
    assert got.quality_match == {
        "kind": "isrc",
        "provider": "other",
        "external_id": "c1",
        "isrc": "US1",
    }

    reopened = LibraryIndexStore(tmp_path / "library-index.db")
    await reopened.initialize()
    try:
        assert reopened._conn is not None
        row = reopened._conn.execute(
            "SELECT provider, external_id, file_size, content_hash "
            "FROM library_files WHERE root = 'downloads' AND local_path = ?",
            ("Artist/Track.mp3",),
        ).fetchone()
        assert row is not None
        assert row[0] == "yandex"
        assert row[1] == "1"
        assert row[2] == len(new_bytes)
        assert row[3] == hashlib.sha256(new_bytes).hexdigest()
    finally:
        await reopened.close()


@pytest.mark.asyncio
async def test_service_upgrade_tags_part_and_fetches_optional_cover_before_swap(
    tmp_path: Path,
    storage: SQLiteTrackIndex,
    index_store: LibraryIndexStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _configure(
        tmp_path,
        library=_library(),
        tagging={"enabled": True, "embed_cover": True, "cover_max_size": 1234},
    )
    old_bytes = b"old-mp3-bytes"
    await _seed(storage, tmp_path, content=old_bytes, cover_url="cover-abc")
    await _seed_index(index_store, content=old_bytes)
    dest = tmp_path / "downloads" / "Artist" / "Track.mp3"
    new_bytes = b"new-flac-bytes"
    own = _provider("yandex")
    other = _provider(
        "other",
        search_map={"US1": [_track("other", "c1")]},
        chunks=[new_bytes],
        content_type="audio/flac",
    )
    cover_ids: list[str] = []

    async def cover_fetcher(cover_id: str) -> bytes | None:
        cover_ids.append(cover_id)
        return b"cover-bytes"

    tag_calls: list[tuple[Path, TrackMetadata, bool, bytes | None, int, bytes]] = []

    def fake_apply_tags(
        path: Path,
        metadata: TrackMetadata,
        *,
        embed_cover: bool,
        cover_bytes: bytes | None,
        cover_max_size: int,
    ) -> None:
        tag_calls.append(
            (
                path,
                metadata,
                embed_cover,
                cover_bytes,
                cover_max_size,
                dest.read_bytes(),
            )
        )

    monkeypatch.setattr(quality_module, "apply_tags", fake_apply_tags)
    monkeypatch.setattr(
        quality_module,
        "read_audio_info",
        lambda path: SimpleNamespace(bitrate=1411000, codec="flac"),
    )
    service = _service(
        _registry(own, other), storage, settings, cover_fetcher=cover_fetcher
    )
    assert await service.check_track("yandex", "1") is True

    assert cover_ids == ["yandex:cover-abc"]
    assert len(tag_calls) == 1
    path, metadata, embed_cover, cover_bytes, max_size, dest_during_tag = tag_calls[0]
    assert path.name.startswith("Track.part-")
    assert path.suffix == ".mp3"
    assert metadata.title == "Stored Song"
    assert metadata.artist == "Stored Artist"
    assert metadata.isrc == " us1 "
    assert embed_cover is True
    assert cover_bytes == b"cover-bytes"
    assert max_size == 1234
    assert dest_during_tag == old_bytes
    assert dest.read_bytes() == new_bytes


@pytest.mark.asyncio
async def test_service_cover_fetch_failure_is_optional(
    tmp_path: Path,
    storage: SQLiteTrackIndex,
    index_store: LibraryIndexStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _configure(
        tmp_path,
        library=_library(),
        tagging={"enabled": True, "embed_cover": True},
    )
    old_bytes = b"old-mp3-bytes"
    await _seed(storage, tmp_path, content=old_bytes, cover_url="cover-abc")
    await _seed_index(index_store, content=old_bytes)
    new_bytes = b"new-flac-bytes"
    own = _provider("yandex")
    other = _provider(
        "other",
        search_map={"US1": [_track("other", "c1")]},
        chunks=[new_bytes],
    )

    async def failing_cover(cover_id: str) -> bytes | None:
        raise RuntimeError("cover unavailable")

    seen_cover: list[bytes | None] = []

    def fake_apply_tags(
        path: Path,
        metadata: TrackMetadata,
        *,
        embed_cover: bool,
        cover_bytes: bytes | None,
        cover_max_size: int,
    ) -> None:
        seen_cover.append(cover_bytes)

    monkeypatch.setattr(quality_module, "apply_tags", fake_apply_tags)
    monkeypatch.setattr(
        quality_module,
        "read_audio_info",
        lambda path: SimpleNamespace(bitrate=1411000, codec="flac"),
    )
    service = _service(
        _registry(own, other), storage, settings, cover_fetcher=failing_cover
    )
    with capture_logs() as logs:
        assert await service.check_track("yandex", "1") is True
    assert seen_cover == [None]
    assert (tmp_path / "downloads" / "Artist" / "Track.mp3").read_bytes() == new_bytes
    assert any(
        entry.get("event") == "quality_upgrade_cover_fetch_failed" for entry in logs
    )


@pytest.mark.asyncio
async def test_service_tags_failure_aborts_and_leaves_old_file(
    tmp_path: Path,
    storage: SQLiteTrackIndex,
    index_store: LibraryIndexStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _configure(
        tmp_path,
        library=_library(),
        tagging={"enabled": True, "embed_cover": False},
    )
    old_bytes = b"old-mp3-bytes"
    await _seed(storage, tmp_path, content=old_bytes)
    await _seed_index(index_store, content=old_bytes)
    own = _provider("yandex")
    other = _provider(
        "other",
        search_map={"US1": [_track("other", "c1")]},
        chunks=[b"new-flac-bytes"],
        content_type="audio/flac",
    )

    def failing_tags(
        path: Path,
        metadata: TrackMetadata,
        *,
        embed_cover: bool,
        cover_bytes: bytes | None,
        cover_max_size: int,
    ) -> None:
        raise RuntimeError("tag write failed")

    monkeypatch.setattr(quality_module, "apply_tags", failing_tags)
    service = _service(_registry(own, other), storage, settings)
    assert await service.check_track("yandex", "1") is True

    dest = tmp_path / "downloads" / "Artist" / "Track.mp3"
    assert dest.read_bytes() == old_bytes
    assert list(dest.parent.glob("*.part-*")) == []
    got = await storage.get("yandex", "1")
    assert got is not None
    assert got.bitrate == 128000
    assert got.codec == "mp3"
    assert got.best_quality == "flac:1411000"
    assert got.best_provider == "other"


@pytest.mark.asyncio
async def test_service_rejects_non_audio_content_type(
    tmp_path: Path,
    storage: SQLiteTrackIndex,
    index_store: LibraryIndexStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _configure(tmp_path, library=_library())
    old_bytes = b"old-mp3-bytes"
    await _seed(storage, tmp_path, content=old_bytes)
    await _seed_index(index_store, content=old_bytes)
    own = _provider("yandex")
    other = _provider(
        "other",
        search_map={"US1": [_track("other", "c1")]},
        chunks=[b"<html></html>"],
        content_type="text/html; charset=utf-8",
    )
    monkeypatch.setattr(
        quality_module,
        "read_audio_info",
        lambda path: SimpleNamespace(bitrate=1411000, codec="flac"),
    )
    service = _service(_registry(own, other), storage, settings)
    with capture_logs() as logs:
        assert await service.check_track("yandex", "1") is True

    dest = tmp_path / "downloads" / "Artist" / "Track.mp3"
    assert dest.read_bytes() == old_bytes
    assert list(dest.parent.glob("*.part-*")) == []
    got = await storage.get("yandex", "1")
    assert got is not None
    assert got.best_quality == "flac:1411000"
    assert any(entry.get("event") == "quality_upgrade_apply_failed" for entry in logs)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("probe_bitrate", "probe_codec"),
    [(128000, "mp3"), (192000, "mp3")],
)
async def test_service_actual_probe_must_be_strictly_better_and_above_threshold(
    tmp_path: Path,
    storage: SQLiteTrackIndex,
    index_store: LibraryIndexStore,
    monkeypatch: pytest.MonkeyPatch,
    probe_bitrate: int,
    probe_codec: str,
) -> None:
    settings = _configure(tmp_path, library=_library())
    old_bytes = b"old-mp3-bytes"
    await _seed(storage, tmp_path, content=old_bytes)
    await _seed_index(index_store, content=old_bytes)
    own = _provider("yandex")
    other = _provider(
        "other",
        search_map={
            "US1": [
                _track("other", "c1", bitrate=320000, codec="mp3"),
            ]
        },
        chunks=[b"new-mp3-bytes"],
        content_type="audio/mpeg",
    )
    monkeypatch.setattr(
        quality_module,
        "read_audio_info",
        lambda path: SimpleNamespace(bitrate=probe_bitrate, codec=probe_codec),
    )
    service = _service(_registry(own, other), storage, settings)
    assert await service.check_track("yandex", "1") is True

    dest = tmp_path / "downloads" / "Artist" / "Track.mp3"
    assert dest.read_bytes() == old_bytes
    assert list(dest.parent.glob("*.part-*")) == []
    got = await storage.get("yandex", "1")
    assert got is not None
    assert got.best_quality == "mp3:320000"
    assert got.bitrate == 128000


@pytest.mark.asyncio
async def test_replace_non_clobber_trash_mtime_atomic_replace_preserves_sidecars(
    tmp_path: Path,
    index_store: LibraryIndexStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure(tmp_path)
    downloads = tmp_path / "downloads"
    dest = downloads / "artist" / "track.mp3"
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"old")
    lrc = dest.with_suffix(".lrc")
    lrc.write_text("lyrics", encoding="utf-8")
    sidecar = dest.with_name("track.jpg")
    sidecar.write_bytes(b"jpg")
    prior = downloads / ".trash" / "artist" / "track.mp3"
    prior.parent.mkdir(parents=True)
    prior.write_bytes(b"older")
    await _seed_index(index_store, local_path="artist/track.mp3", content=b"old")
    new_bytes = b"new-content"
    new_tmp = tmp_path / "new.tmp"
    new_tmp.write_bytes(new_bytes)
    calls: list[tuple[str, str]] = []
    real_replace = os.replace

    def tracking_replace(src: Any, dst: Any) -> None:
        calls.append((str(src), str(dst)))
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", tracking_replace)

    await replace_track(
        new_temp_path=new_tmp,
        expected_size=len(new_bytes),
        expected_hash=hashlib.sha256(new_bytes).hexdigest(),
        library_root="downloads",
        library_local_path="artist/track.mp3",
        index_store=index_store,
        non_clobbering_trash=True,
        trash_mtime=1234567890.0,
        atomic_replace=True,
    )

    assert dest.read_bytes() == new_bytes
    assert not new_tmp.exists()
    assert calls and calls[0][1] == str(dest)
    assert prior.read_bytes() == b"older"
    copy_path = downloads / ".trash" / "artist" / "track-copy1.mp3"
    assert copy_path.read_bytes() == b"old"
    assert abs(copy_path.stat().st_mtime - 1234567890.0) < 0.01
    assert lrc.read_text(encoding="utf-8") == "lyrics"
    assert sidecar.read_bytes() == b"jpg"
    assert index_store._conn is not None
    row = index_store._conn.execute(
        "SELECT file_size, content_hash FROM library_files "
        "WHERE root = 'downloads' AND local_path = 'artist/track.mp3'"
    ).fetchone()
    assert row is not None
    assert row[0] == len(new_bytes)
    assert row[1] == hashlib.sha256(new_bytes).hexdigest()


@pytest.mark.asyncio
async def test_replace_rolls_back_when_trash_mtime_cannot_be_set(
    tmp_path: Path,
    index_store: LibraryIndexStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure(tmp_path)
    dest = tmp_path / "downloads" / "artist" / "track.mp3"
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"old")
    new_bytes = b"new-content"
    new_tmp = tmp_path / "new.tmp"
    new_tmp.write_bytes(new_bytes)
    await _seed_index(index_store, local_path="artist/track.mp3", content=b"old")

    def failing_utime(path: Any, times: Any) -> None:
        raise OSError("utime denied")

    monkeypatch.setattr(os, "utime", failing_utime)
    with pytest.raises(ReplaceError, match="Failed to set trash mtime"):
        await replace_track(
            new_temp_path=new_tmp,
            expected_size=len(new_bytes),
            expected_hash=hashlib.sha256(new_bytes).hexdigest(),
            library_root="downloads",
            library_local_path="artist/track.mp3",
            index_store=index_store,
            non_clobbering_trash=True,
            trash_mtime=123.0,
            atomic_replace=True,
        )

    assert dest.read_bytes() == b"old"
    assert new_tmp.read_bytes() == new_bytes
    assert list((tmp_path / "downloads" / ".trash").rglob("*.mp3")) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("result", "message"),
    [
        ("bad", "invalid result"),
        (("x",), "invalid result"),
        ((0, "abc"), "invalid size"),
        ((True, "abc"), "invalid size"),
        (("3", "abc"), "invalid size"),
        ((3, ""), "invalid hash"),
        ((3, "   "), "invalid hash"),
        ((3, 123), "invalid hash"),
    ],
)
async def test_apply_candidate_rejects_invalid_prepare_results_and_cleans_part(
    tmp_path: Path,
    index_store: LibraryIndexStore,
    result: Any,
    message: str,
) -> None:
    _configure(tmp_path)
    dest = tmp_path / "downloads" / "artist" / "track.mp3"
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"old")
    await _seed_index(index_store, local_path="artist/track.mp3", content=b"old")
    provider = _provider("other", chunks=[b"new-bytes"], content_type="audio/flac")

    async def prepare(path: Path, content_type: str | None) -> Any:
        return result

    with pytest.raises(UpgradePrepareError, match=message):
        await apply_candidate(
            UpgradeCandidate(
                library_root="downloads",
                library_local_path="artist/track.mp3",
                provider=provider,
                provider_track_id="c1",
            ),
            index_store=index_store,
            prepare=prepare,
        )
    assert dest.read_bytes() == b"old"
    assert list(dest.parent.glob("*.part-*")) == []


@pytest.mark.asyncio
async def test_apply_candidate_wraps_prepare_exception_and_cleans_part(
    tmp_path: Path, index_store: LibraryIndexStore
) -> None:
    _configure(tmp_path)
    dest = tmp_path / "downloads" / "artist" / "track.mp3"
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"old")
    await _seed_index(index_store, local_path="artist/track.mp3", content=b"old")
    provider = _provider("other", chunks=[b"new-bytes"], content_type="audio/flac")

    async def prepare(path: Path, content_type: str | None) -> tuple[int, str] | None:
        assert content_type == "audio/flac"
        raise RuntimeError("probe broke")

    with pytest.raises(UpgradePrepareError, match="probe broke") as excinfo:
        await apply_candidate(
            UpgradeCandidate(
                library_root="downloads",
                library_local_path="artist/track.mp3",
                provider=provider,
                provider_track_id="c1",
            ),
            index_store=index_store,
            prepare=prepare,
        )
    assert isinstance(excinfo.value.__cause__, RuntimeError)
    assert dest.read_bytes() == b"old"
    assert list(dest.parent.glob("*.part-*")) == []


@pytest.mark.asyncio
async def test_apply_candidate_prepare_override_size_and_hash_is_used(
    tmp_path: Path, index_store: LibraryIndexStore
) -> None:
    _configure(tmp_path)
    dest = tmp_path / "downloads" / "artist" / "track.mp3"
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"old")
    await _seed_index(index_store, local_path="artist/track.mp3", content=b"old")
    new_bytes = b"new-bytes"
    provider = _provider("other", chunks=[new_bytes], content_type="audio/flac")
    content_types: list[str | None] = []

    async def prepare(path: Path, content_type: str | None) -> tuple[int, str]:
        content_types.append(content_type)
        assert path.read_bytes() == new_bytes
        return len(new_bytes), hashlib.sha256(new_bytes).hexdigest()

    await apply_candidate(
        UpgradeCandidate(
            library_root="downloads",
            library_local_path="artist/track.mp3",
            provider=provider,
            provider_track_id="c1",
        ),
        index_store=index_store,
        prepare=prepare,
    )
    assert content_types == ["audio/flac"]
    assert dest.read_bytes() == new_bytes
    assert (
        tmp_path / "downloads" / ".trash" / "artist" / "track.mp3"
    ).read_bytes() == b"old"


@pytest.mark.asyncio
async def test_apply_candidate_cancellation_cleans_part(
    tmp_path: Path, index_store: LibraryIndexStore
) -> None:
    _configure(tmp_path)
    dest = tmp_path / "downloads" / "artist" / "track.mp3"
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"old")
    await _seed_index(index_store, local_path="artist/track.mp3", content=b"old")
    gate = asyncio.Event()
    provider = _provider("other", chunks=[b"first", b"second"], gate_after_first=gate)
    task = asyncio.create_task(
        apply_candidate(
            UpgradeCandidate(
                library_root="downloads",
                library_local_path="artist/track.mp3",
                provider=provider,
                provider_track_id="c1",
            ),
            index_store=index_store,
        )
    )
    await provider.stream_started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert dest.read_bytes() == b"old"
    assert list(dest.parent.glob("*.part-*")) == []


@pytest.mark.asyncio
async def test_apply_candidate_uses_registry_timeout_for_open_stream(
    tmp_path: Path, index_store: LibraryIndexStore
) -> None:
    _configure(tmp_path)
    dest = tmp_path / "downloads" / "artist" / "track.mp3"
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"old")
    await _seed_index(index_store, local_path="artist/track.mp3", content=b"old")
    slow = _provider("other", base=SlowlyOpeningProvider)
    registry = ProviderRegistry()
    registry.register(slow, timeout=0.05)
    with pytest.raises(StreamFetchError):
        await apply_candidate(
            UpgradeCandidate(
                library_root="downloads",
                library_local_path="artist/track.mp3",
                provider=slow,
                provider_track_id="c1",
            ),
            index_store=index_store,
            registry=registry,
        )
    assert slow.stream_started.is_set()
    assert dest.read_bytes() == b"old"


@pytest.mark.asyncio
async def test_service_index_setup_failure_logs_and_stores_best(
    tmp_path: Path,
    storage: SQLiteTrackIndex,
) -> None:
    settings = _configure(tmp_path, library=_library())
    await _seed(storage, tmp_path)
    own = _provider("yandex")
    other = _provider("other", search_map={"US1": [_track("other", "c1")]})

    def failing_factory() -> LibraryIndexStore:
        raise RuntimeError("cannot open index")

    service = _service(
        _registry(own, other),
        storage,
        settings,
        index_store_factory=failing_factory,
    )
    with capture_logs() as logs:
        assert await service.check_track("yandex", "1") is True

    assert any(
        entry.get("event") == "quality_upgrade_index_setup_failed" for entry in logs
    )
    assert (tmp_path / "downloads" / "Artist" / "Track.mp3").read_bytes() == (
        b"old-bytes"
    )
    got = await storage.get("yandex", "1")
    assert got is not None
    assert got.best_quality == "flac:1411000"


@pytest.mark.asyncio
async def test_service_index_init_failure_logs_and_closes_store(
    tmp_path: Path,
    storage: SQLiteTrackIndex,
) -> None:
    settings = _configure(tmp_path, library=_library())
    await _seed(storage, tmp_path)
    own = _provider("yandex")
    other = _provider("other", search_map={"US1": [_track("other", "c1")]})
    store = FailingInitializeStore()
    service = _service(
        _registry(own, other),
        storage,
        settings,
        index_store_factory=lambda: store,
    )
    with capture_logs() as logs:
        assert await service.check_track("yandex", "1") is True

    assert any(
        entry.get("event") == "quality_upgrade_index_init_failed" for entry in logs
    )
    assert store.closed == 1
    assert (tmp_path / "downloads" / "Artist" / "Track.mp3").read_bytes() == (
        b"old-bytes"
    )
    got = await storage.get("yandex", "1")
    assert got is not None
    assert got.best_quality == "flac:1411000"


@pytest.mark.asyncio
async def test_service_prepare_missing_logs_and_closes_store(
    tmp_path: Path,
    storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _configure(
        tmp_path,
        library=_library(),
        tagging={"enabled": False, "embed_cover": False},
    )
    await _seed(storage, tmp_path)
    own = _provider("yandex")
    other = _provider("other", search_map={"US1": [_track("other", "c1")]})

    async def skipped_apply(candidate: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(quality_module, "apply_candidate", skipped_apply)
    store = RecordingIndexStore()
    service = _service(
        _registry(own, other),
        storage,
        settings,
        index_store_factory=lambda: store,
    )
    with capture_logs() as logs:
        assert await service.check_track("yandex", "1") is True

    assert any(
        entry.get("event") == "quality_upgrade_prepare_missing" for entry in logs
    )
    assert store.initialized == 1
    assert store.closed == 1
    assert (tmp_path / "downloads" / "Artist" / "Track.mp3").read_bytes() == (
        b"old-bytes"
    )
    got = await storage.get("yandex", "1")
    assert got is not None
    assert got.best_quality is None


@pytest.mark.asyncio
async def test_service_apply_cancellation_propagates_and_closes_store(
    tmp_path: Path,
    storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _configure(tmp_path, library=_library())
    await _seed(storage, tmp_path)
    own = _provider("yandex")
    other = _provider("other", search_map={"US1": [_track("other", "c1")]})

    async def cancelling_apply(candidate: Any, **kwargs: Any) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(quality_module, "apply_candidate", cancelling_apply)
    store = RecordingIndexStore()
    service = _service(
        _registry(own, other),
        storage,
        settings,
        index_store_factory=lambda: store,
    )
    with pytest.raises(asyncio.CancelledError):
        await service.check_track("yandex", "1")

    assert store.initialized == 1
    assert store.closed == 1
    assert (tmp_path / "downloads" / "Artist" / "Track.mp3").read_bytes() == (
        b"old-bytes"
    )


@pytest.mark.asyncio
async def test_service_apply_failure_logs_stranded_path(
    tmp_path: Path,
    storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _configure(tmp_path, library=_library())
    await _seed(storage, tmp_path)
    own = _provider("yandex")
    other = _provider("other", search_map={"US1": [_track("other", "c1")]})
    stranded = tmp_path / "stranded.flac"

    class StrandedError(RuntimeError):
        def __init__(self) -> None:
            super().__init__("swap failed")
            self.rollback = SimpleNamespace(
                old_restored=False,
                stranded_at=stranded,
            )

    async def failing_apply(candidate: Any, **kwargs: Any) -> None:
        raise StrandedError()

    monkeypatch.setattr(quality_module, "apply_candidate", failing_apply)
    store = RecordingIndexStore()
    service = _service(
        _registry(own, other),
        storage,
        settings,
        index_store_factory=lambda: store,
    )
    with capture_logs() as logs:
        assert await service.check_track("yandex", "1") is True

    entry = next(
        entry for entry in logs if entry.get("event") == "quality_upgrade_apply_failed"
    )
    assert entry.get("stranded_at") == str(stranded)
    got = await storage.get("yandex", "1")
    assert got is not None
    assert got.best_quality == "flac:1411000"


@pytest.mark.asyncio
async def test_service_index_close_failure_does_not_undo_swap(
    tmp_path: Path,
    storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _configure(
        tmp_path,
        library=_library(),
        tagging={"enabled": False, "embed_cover": False},
    )
    await _seed(storage, tmp_path)
    new_bytes = b"new-flac-bytes"
    own = _provider("yandex")
    other = _provider(
        "other",
        search_map={"US1": [_track("other", "c1")]},
        chunks=[new_bytes],
        content_type="audio/flac",
    )
    monkeypatch.setattr(
        quality_module,
        "read_audio_info",
        lambda path: SimpleNamespace(bitrate=1411000, codec="flac"),
    )
    store = CloseFailingStore(tmp_path / "library-index.db")
    service = _service(
        _registry(own, other),
        storage,
        settings,
        index_store_factory=lambda: store,
    )
    with capture_logs() as logs:
        assert await service.check_track("yandex", "1") is True

    assert (tmp_path / "downloads" / "Artist" / "Track.mp3").read_bytes() == new_bytes
    assert any(
        entry.get("event") == "quality_upgrade_index_close_failed" for entry in logs
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["missing", "unusable"])
async def test_service_probe_rejects_missing_or_unusable_audio(
    tmp_path: Path,
    storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    settings = _configure(tmp_path, library=_library())
    await _seed(storage, tmp_path)
    own = _provider("yandex")
    other = _provider(
        "other",
        search_map={"US1": [_track("other", "c1")]},
        chunks=[b"new-flac-bytes"],
        content_type="audio/flac",
    )
    probe = None if case == "missing" else SimpleNamespace(bitrate=None, codec=None)
    monkeypatch.setattr(quality_module, "read_audio_info", lambda path: probe)
    store = RecordingIndexStore()
    service = _service(
        _registry(own, other),
        storage,
        settings,
        index_store_factory=lambda: store,
    )
    with capture_logs() as logs:
        assert await service.check_track("yandex", "1") is True

    assert (tmp_path / "downloads" / "Artist" / "Track.mp3").read_bytes() == (
        b"old-bytes"
    )
    assert any(entry.get("event") == "quality_upgrade_apply_failed" for entry in logs)
    assert store.closed == 1


@pytest.mark.asyncio
async def test_apply_candidate_prepare_cancellation_cleans_part(
    tmp_path: Path, index_store: LibraryIndexStore
) -> None:
    _configure(tmp_path)
    dest = tmp_path / "downloads" / "artist" / "track.mp3"
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"old")
    await _seed_index(index_store, local_path="artist/track.mp3", content=b"old")
    provider = _provider("other", chunks=[b"new-bytes"], content_type="audio/flac")

    async def cancelling_prepare(
        path: Path, content_type: str | None
    ) -> tuple[int, str]:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await apply_candidate(
            UpgradeCandidate(
                library_root="downloads",
                library_local_path="artist/track.mp3",
                provider=provider,
                provider_track_id="c1",
            ),
            index_store=index_store,
            prepare=cancelling_prepare,
        )
    assert dest.read_bytes() == b"old"
    assert list(dest.parent.glob("*.part-*")) == []


@pytest.mark.asyncio
async def test_apply_candidate_replace_cancellation_cleans_part(
    tmp_path: Path,
    index_store: LibraryIndexStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure(tmp_path)
    dest = tmp_path / "downloads" / "artist" / "track.mp3"
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"old")
    await _seed_index(index_store, local_path="artist/track.mp3", content=b"old")
    provider = _provider("other", chunks=[b"new-bytes"], content_type="audio/flac")

    async def cancelling_replace(*args: Any, **kwargs: Any) -> Any:
        raise asyncio.CancelledError

    monkeypatch.setattr(upgrade_apply_module, "replace_track", cancelling_replace)
    with pytest.raises(asyncio.CancelledError):
        await apply_candidate(
            UpgradeCandidate(
                library_root="downloads",
                library_local_path="artist/track.mp3",
                provider=provider,
                provider_track_id="c1",
            ),
            index_store=index_store,
        )
    assert dest.read_bytes() == b"old"
    assert list(dest.parent.glob("*.part-*")) == []


def test_provider_timeout_defensive_paths() -> None:
    assert upgrade_apply_module._provider_timeout(None, "p") is None
    assert (
        upgrade_apply_module._provider_timeout(
            SimpleNamespace(timeout_for="not-callable"), "p"
        )
        is None
    )

    def broken(_provider_id: str) -> float:
        raise RuntimeError("timeout metadata unavailable")

    assert (
        upgrade_apply_module._provider_timeout(SimpleNamespace(timeout_for=broken), "p")
        is None
    )
