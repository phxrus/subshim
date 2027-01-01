"""Tests for the upgrade fetch step that feeds ``replace_track``."""

from __future__ import annotations

import hashlib
import shutil
from collections.abc import AsyncGenerator, AsyncIterator
from pathlib import Path
from typing import Any, ClassVar

import aiofiles.os
import pytest

import subshim.services.upgrade_apply as upgrade_apply_module
from subshim.core.circuit_breaker import call_provider as real_call_provider
from subshim.core.config import get_settings, load_config
from subshim.core.models import Album, Artist, Quality, StreamHandle, Track
from subshim.core.provider import MusicProvider, ProviderFeature
from subshim.services.replace import ReplaceError
from subshim.services.upgrade_apply import (
    StreamCapabilityError,
    StreamFetchError,
    StreamSizeMismatchError,
    UpgradeCandidate,
    apply_candidate,
)
from subshim.storage.sqlite_index import LibraryIndexStore


class FailingCloseHandle(StreamHandle):
    async def close(self) -> None:
        raise RuntimeError("close failed")


class FakeProvider(MusicProvider):
    id = "fake"
    name = "Fake"
    capabilities: ClassVar[frozenset[ProviderFeature]] = frozenset(
        {ProviderFeature.STREAM}
    )

    def __init__(
        self,
        chunks: list[bytes],
        *,
        declared: int | None = None,
        fail_after: int | None = None,
        fail_close: bool = False,
    ) -> None:
        self._chunks = chunks
        self._declared = declared
        self._fail_after = fail_after
        self._fail_close = fail_close
        self.open_calls = 0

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
        self.open_calls += 1

        async def gen() -> AsyncIterator[bytes]:
            for index, chunk in enumerate(self._chunks):
                if self._fail_after is not None and index >= self._fail_after:
                    raise RuntimeError("connection reset")
                yield chunk

        gen_handle = FailingCloseHandle if self._fail_close else StreamHandle
        return gen_handle(gen(), "audio/mpeg", self._declared)


class NoStreamProvider(FakeProvider):
    capabilities: ClassVar[frozenset[ProviderFeature]] = frozenset()


class FailingOpenProvider(FakeProvider):
    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        raise RuntimeError("upstream down")


@pytest.fixture
def lib(tmp_path: Path) -> Path:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    persisted = tmp_path / "persisted"
    persisted.mkdir()
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "upstreams:\n  - name: test\n    type: local\n    default: true\n"
        "clients:\n  - username: u\n    password: p\n"
        f"download:\n  downloads_dir: '{downloads}'\n"
        f"  persisted_dir: '{persisted}'\n",
        encoding="utf-8",
    )
    load_config(cfg)
    return tmp_path


@pytest.fixture
async def store(tmp_path: Path) -> AsyncGenerator[LibraryIndexStore, None]:
    index_store = LibraryIndexStore(tmp_path / "index.db")
    await index_store.initialize()
    try:
        yield index_store
    finally:
        await index_store.close()


def _candidate(provider: MusicProvider) -> UpgradeCandidate:
    return UpgradeCandidate(
        library_root="downloads",
        library_local_path="artist/track.mp3",
        provider=provider,
        provider_track_id="track-1",
    )


async def _seed(store: LibraryIndexStore, data: bytes) -> None:
    await store.upsert_file(
        root="downloads",
        local_path="artist/track.mp3",
        provider="old",
        external_id="old-1",
        file_size=len(data),
        mtime_ns=1,
        content_hash=hashlib.sha256(data).hexdigest(),
        first_seen_at="2026-01-01T00:00:00Z",
        last_seen_at="2026-01-01T00:00:00Z",
        last_scan_id=1,
    )


def _row(store: LibraryIndexStore) -> tuple[int, str] | None:
    assert store._conn is not None
    row = store._conn.execute(
        "SELECT file_size, content_hash FROM library_files "
        "WHERE root='downloads' AND local_path='artist/track.mp3'"
    ).fetchone()
    return None if row is None else (row[0], row[1])


def _parts(downloads: Path) -> list[Path]:
    return list(downloads.rglob("*.part-*"))


@pytest.mark.asyncio
async def test_happy_path_streams_bytes_into_replace(
    lib: Path, store: LibraryIndexStore
) -> None:
    downloads = Path(get_settings().download.downloads_dir)
    old = b"old-bytes"
    chunks = [b"new-", b"bytes"]
    new = b"".join(chunks)
    dest = downloads / "artist" / "track.mp3"
    dest.parent.mkdir(parents=True)
    dest.write_bytes(old)
    await _seed(store, old)
    provider = FakeProvider(chunks, declared=len(new))

    await apply_candidate(_candidate(provider), index_store=store)

    assert provider.open_calls == 1
    assert dest.read_bytes() == new
    trashed = downloads / ".trash" / "artist" / "track.mp3"
    assert trashed.read_bytes() == old
    assert _row(store) == (len(new), hashlib.sha256(new).hexdigest())
    assert _parts(downloads) == []


@pytest.mark.asyncio
async def test_provider_without_stream_refused_before_filesystem(
    lib: Path, store: LibraryIndexStore
) -> None:
    downloads = Path(get_settings().download.downloads_dir)
    provider = NoStreamProvider([b"new-bytes"])

    with pytest.raises(StreamCapabilityError, match="STREAM") as excinfo:
        await apply_candidate(_candidate(provider), index_store=store)

    error = excinfo.value
    assert error.provider_id == "fake"
    assert error.track_id == "track-1"
    assert "NoStreamProvider" in str(error)
    assert provider.open_calls == 0
    assert not (downloads / "artist").exists()
    assert _row(store) is None


@pytest.mark.asyncio
async def test_stream_break_cleans_part_and_leaves_library(
    lib: Path, store: LibraryIndexStore
) -> None:
    downloads = Path(get_settings().download.downloads_dir)
    old = b"old-bytes"
    dest = downloads / "artist" / "track.mp3"
    dest.parent.mkdir(parents=True)
    dest.write_bytes(old)
    await _seed(store, old)
    provider = FakeProvider([b"first", b"second"], fail_after=1, fail_close=True)

    with pytest.raises(StreamFetchError, match="connection reset") as excinfo:
        await apply_candidate(_candidate(provider), index_store=store)

    assert "track-1" in str(excinfo.value)
    assert isinstance(excinfo.value.__cause__, RuntimeError)
    assert dest.read_bytes() == old
    assert _row(store) == (len(old), hashlib.sha256(old).hexdigest())
    assert _parts(downloads) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("declared", [3, 999])
async def test_provider_size_mismatch_fails_before_replace(
    lib: Path, store: LibraryIndexStore, declared: int
) -> None:
    downloads = Path(get_settings().download.downloads_dir)
    old = b"old-bytes"
    dest = downloads / "artist" / "track.mp3"
    dest.parent.mkdir(parents=True)
    dest.write_bytes(old)
    await _seed(store, old)
    provider = FakeProvider([b"new-bytes"], declared=declared)

    with pytest.raises(StreamSizeMismatchError, match="size mismatch") as excinfo:
        await apply_candidate(_candidate(provider), index_store=store)

    assert excinfo.value.provider_id == "fake"
    assert excinfo.value.track_id == "track-1"
    assert dest.read_bytes() == old
    assert _row(store) == (len(old), hashlib.sha256(old).hexdigest())
    assert _parts(downloads) == []


@pytest.mark.asyncio
async def test_cleanup_failure_does_not_hide_stream_error(
    lib: Path, store: LibraryIndexStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = FakeProvider([b"first", b"second"], fail_after=1)

    async def boom(path: Path) -> None:
        raise OSError("remove failed")

    monkeypatch.setattr(aiofiles.os, "remove", boom)

    with pytest.raises(StreamFetchError, match="connection reset"):
        await apply_candidate(_candidate(provider), index_store=store)


@pytest.mark.asyncio
async def test_replace_double_fault_surfaces_rollback(
    lib: Path, store: LibraryIndexStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = Path(get_settings().download.downloads_dir)
    old = b"old-bytes"
    new = b"new-bytes"
    dest = downloads / "artist" / "track.mp3"
    dest.parent.mkdir(parents=True)
    dest.write_bytes(old)
    await _seed(store, old)
    real_move = shutil.move
    moves: list[int] = []

    def move(src: str, dst: str) -> str:
        moves.append(1)
        if len(moves) == 3:
            raise OSError("restore refused")
        return real_move(src, dst)

    monkeypatch.setattr(shutil, "move", move)

    async def boom_upsert(*args: object, **kwargs: object) -> None:
        raise RuntimeError("index write failed")

    monkeypatch.setattr(store, "upsert_file", boom_upsert)
    provider = FakeProvider([new], declared=len(new))
    stranded = downloads / ".trash" / "artist" / "track.mp3"

    with pytest.raises(ReplaceError) as excinfo:
        await apply_candidate(_candidate(provider), index_store=store)

    error = excinfo.value
    assert error.rollback is not None
    assert error.rollback.old_restored is False
    assert error.rollback.stranded_at == stranded
    assert "Rollback also failed" in str(error)
    assert stranded.read_bytes() == old
    assert not dest.exists()
    assert _parts(downloads) == []


@pytest.mark.asyncio
async def test_open_stream_failure_names_candidate_under_persisted_root(
    lib: Path, store: LibraryIndexStore
) -> None:
    provider = FailingOpenProvider([b"new-bytes"])
    candidate = UpgradeCandidate(
        library_root="persisted",
        library_local_path="artist/track.mp3",
        provider=provider,
        provider_track_id="track-7",
    )

    with pytest.raises(StreamFetchError, match="upstream down") as excinfo:
        await apply_candidate(candidate, index_store=store)

    assert excinfo.value.provider_id == "fake"
    assert excinfo.value.track_id == "track-7"
    assert _parts(Path(get_settings().download.persisted_dir)) == []


@pytest.mark.asyncio
async def test_invalid_library_root_is_rejected(
    lib: Path, store: LibraryIndexStore
) -> None:
    candidate = UpgradeCandidate(
        library_root="bogus",
        library_local_path="artist/track.mp3",
        provider=FakeProvider([b"new-bytes"]),
        provider_track_id="track-1",
    )

    with pytest.raises(ValueError, match="Invalid library root") as excinfo:
        await apply_candidate(candidate, index_store=store)

    assert "fake" in str(excinfo.value)
    assert "track-1" in str(excinfo.value)


@pytest.mark.asyncio
async def test_makedirs_failure_wraps_and_cleans_missing_part(
    lib: Path, store: LibraryIndexStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = FakeProvider([b"new-bytes"])

    async def boom(*args: object, **kwargs: object) -> None:
        raise OSError("no dir")

    monkeypatch.setattr(aiofiles.os, "makedirs", boom)

    with pytest.raises(StreamFetchError, match="no dir") as excinfo:
        await apply_candidate(_candidate(provider), index_store=store)

    assert excinfo.value.track_id == "track-1"
    assert _parts(Path(get_settings().download.downloads_dir)) == []


@pytest.mark.asyncio
async def test_default_apply_preserves_legacy_quality_hint_and_part_name(
    lib: Path,
    store: LibraryIndexStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downloads = Path(get_settings().download.downloads_dir)
    dest = downloads / "artist" / "track.mp3"
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"old-bytes")
    provider = FakeProvider([b"first", b"second"], fail_after=1)
    open_kwargs: list[dict[str, object]] = []
    removed_paths: list[Path] = []
    real_remove = aiofiles.os.remove

    async def recording_call_provider(
        registry: object | None,
        target: object,
        operation: str,
        *args: object,
        timeout: float | None = None,
        **kwargs: object,
    ) -> Any:
        open_kwargs.append(kwargs)
        return await real_call_provider(
            registry, target, operation, *args, timeout=timeout, **kwargs
        )

    async def recording_remove(path: Path) -> None:
        removed_paths.append(path)
        await real_remove(path)

    monkeypatch.setattr(upgrade_apply_module, "call_provider", recording_call_provider)
    monkeypatch.setattr(aiofiles.os, "remove", recording_remove)

    with pytest.raises(StreamFetchError, match="connection reset"):
        await apply_candidate(_candidate(provider), index_store=store)

    assert len(open_kwargs) == 1
    assert "quality" not in open_kwargs[0]
    assert len(removed_paths) == 1
    removed = removed_paths[0]
    assert removed.parent == dest.parent
    assert removed.name.startswith("track.mp3.part-")
    token = removed.name.removeprefix("track.mp3.part-")
    assert len(token) == 8
    assert all(char in "0123456789abcdef" for char in token)
    assert dest.read_bytes() == b"old-bytes"
    assert _parts(downloads) == []
