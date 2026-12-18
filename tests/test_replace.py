"""Tests for `replace_track` (verify → swap → rollback unit).

Covers:
1. Happy path: verify matches, old moved to .trash, new lands in place,
   index row updated with new metadata.
2. Size mismatch: library unchanged (no trash dir, no file moves).
3. Hash mismatch: library unchanged.
4. Failure between trash move and index update: old restored from trash,
   new removed from library path, index unchanged.
5. Second run over already-moved track does not raise (old already gone).
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import AsyncGenerator
from pathlib import Path

import pytest

from subshim.core.config import get_settings, load_config
from subshim.services.replace import ReplaceError, replace_track
from subshim.storage.sqlite_index import LibraryIndexStore


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def tmp_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolated config with tmp downloads/persisted dirs."""
    for key in [k for k in os.environ if k.startswith("SUBSHIM_")]:
        monkeypatch.delenv(key, raising=False)

    downloads = tmp_path / "downloads"
    downloads.mkdir(parents=True)
    persisted = tmp_path / "persisted"
    persisted.mkdir(parents=True)

    config_data = {
        "upstreams": [
            {"name": "test", "type": "local", "default": True, "priority": 10}
        ],
        "clients": [{"username": "testuser", "password": "testpass"}],
        "storage": {"sqlite_path": str(tmp_path / "library.db")},
        "download": {"downloads_dir": str(downloads), "persisted_dir": str(persisted)},
    }
    config_path = tmp_path / "config.yaml"
    import yaml

    config_path.write_text(yaml.safe_dump(config_data), encoding="utf-8")
    load_config(config_path)
    return tmp_path


@pytest.fixture
async def index_store(tmp_settings: Path) -> AsyncGenerator[LibraryIndexStore, None]:
    """Initialized LibraryIndexStore in a temporary database."""
    db_path = tmp_settings / "library-index.db"
    store = LibraryIndexStore(db_path)
    try:
        await store.initialize()
        yield store
    finally:
        await store.close()


async def _seed_index_row(
    store: LibraryIndexStore,
    root: str,
    local_path: str,
    provider: str,
    external_id: str,
    file_size: int,
    mtime_ns: int,
    content_hash: str,
) -> None:
    """Insert a row into library_files."""
    await store.upsert_file(
        root=root,
        local_path=local_path,
        provider=provider,
        external_id=external_id,
        file_size=file_size,
        mtime_ns=mtime_ns,
        content_hash=content_hash,
        first_seen_at="2026-01-01T00:00:00Z",
        last_seen_at="2026-01-01T00:00:00Z",
        last_scan_id=1,
    )


def _write_file(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


@pytest.mark.asyncio
async def test_happy_path_replaces_track(
    tmp_settings: Path,
    index_store: LibraryIndexStore,
) -> None:
    """Verify → swap → update succeeds end-to-end."""
    downloads = Path(get_settings().download.downloads_dir)
    old_content = b"old-track-data"
    new_content = b"new-track-data-replacement"

    old_path = downloads / "artist" / "old.mp3"
    _write_file(old_path, old_content)

    new_tmp = tmp_settings / "new_tmp.mp3"
    _write_file(new_tmp, new_content)

    expected_size = len(new_content)
    expected_hash = _sha256(new_content)

    await _seed_index_row(
        index_store,
        root="downloads",
        local_path="artist/old.mp3",
        provider="test",
        external_id="ext-1",
        file_size=len(old_content),
        mtime_ns=old_path.stat().st_mtime_ns,
        content_hash=_sha256(old_content),
    )

    await replace_track(
        new_temp_path=new_tmp,
        expected_size=expected_size,
        expected_hash=expected_hash,
        library_root="downloads",
        library_local_path="artist/old.mp3",
        index_store=index_store,
    )

    # Old file moved to trash, new file at library path
    trash_path = downloads / ".trash" / "artist" / "old.mp3"
    assert trash_path.exists()
    assert trash_path.read_bytes() == old_content

    new_at_old = downloads / "artist" / "old.mp3"
    assert new_at_old.exists()
    assert new_at_old.read_bytes() == new_content
    assert not new_tmp.exists()  # temp file consumed

    # Index row updated with new metadata
    conn = index_store._conn
    assert conn is not None
    row = conn.execute(
        """
        SELECT file_size, content_hash, mtime_ns
        FROM library_files
        WHERE root = 'downloads' AND local_path = 'artist/old.mp3'
        """,
    ).fetchone()
    assert row is not None
    assert row[0] == expected_size
    assert row[1] == expected_hash
    assert row[2] == new_at_old.stat().st_mtime_ns


@pytest.mark.asyncio
async def test_size_mismatch_leaves_library_unchanged(
    tmp_settings: Path,
    index_store: LibraryIndexStore,
) -> None:
    """Size mismatch → no trash dir created, no file moved."""
    downloads = Path(get_settings().download.downloads_dir)
    old_content = b"old-track-data"
    old_path = downloads / "artist" / "old.mp3"
    _write_file(old_path, old_content)

    new_tmp = tmp_settings / "new_tmp.mp3"
    _write_file(new_tmp, b"short")

    expected_size = 99999
    expected_hash = _sha256(b"short")

    await _seed_index_row(
        index_store,
        root="downloads",
        local_path="artist/old.mp3",
        provider="test",
        external_id="ext-1",
        file_size=len(old_content),
        mtime_ns=old_path.stat().st_mtime_ns,
        content_hash=_sha256(old_content),
    )

    with pytest.raises(ReplaceError, match="Size mismatch"):
        await replace_track(
            new_temp_path=new_tmp,
            expected_size=expected_size,
            expected_hash=expected_hash,
            library_root="downloads",
            library_local_path="artist/old.mp3",
            index_store=index_store,
        )

    # Library unchanged: old file still in place, no trash dir
    assert old_path.exists()
    assert old_path.read_bytes() == old_content
    assert not (downloads / ".trash").exists()


@pytest.mark.asyncio
async def test_hash_mismatch_leaves_library_unchanged(
    tmp_settings: Path,
    index_store: LibraryIndexStore,
) -> None:
    """Hash mismatch → no trash dir created, no file moved."""
    downloads = Path(get_settings().download.downloads_dir)
    old_content = b"old-track-data"
    old_path = downloads / "artist" / "old.mp3"
    _write_file(old_path, old_content)

    new_tmp = tmp_settings / "new_tmp.mp3"
    _write_file(new_tmp, b"different-content-here")

    expected_hash = "0000000000000000000000000000000000000000000000000000000000000000"

    await _seed_index_row(
        index_store,
        root="downloads",
        local_path="artist/old.mp3",
        provider="test",
        external_id="ext-1",
        file_size=len(old_content),
        mtime_ns=old_path.stat().st_mtime_ns,
        content_hash=_sha256(old_content),
    )

    with pytest.raises(ReplaceError, match="Hash mismatch"):
        await replace_track(
            new_temp_path=new_tmp,
            expected_size=len(b"different-content-here"),
            expected_hash=expected_hash,
            library_root="downloads",
            library_local_path="artist/old.mp3",
            index_store=index_store,
        )

    # Library unchanged
    assert old_path.exists()
    assert old_path.read_bytes() == old_content
    assert not (downloads / ".trash").exists()


@pytest.mark.asyncio
async def test_failure_between_trash_move_and_index_update_restores(
    tmp_settings: Path,
    index_store: LibraryIndexStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Index update fails after trash move → old restored from trash, new removed,
    index row unchanged."""
    downloads = Path(get_settings().download.downloads_dir)
    old_content = b"old-track-data"
    new_content = b"new-track-data-replacement"

    old_path = downloads / "artist" / "old.mp3"
    _write_file(old_path, old_content)

    new_tmp = tmp_settings / "new_tmp.mp3"
    _write_file(new_tmp, new_content)

    await _seed_index_row(
        index_store,
        root="downloads",
        local_path="artist/old.mp3",
        provider="test",
        external_id="ext-1",
        file_size=len(old_content),
        mtime_ns=old_path.stat().st_mtime_ns,
        content_hash=_sha256(old_content),
    )

    # Make upsert_file raise so we trigger rollback after trash move + new moved
    async def boom_upsert(*args: object, **kwargs: object) -> None:
        raise RuntimeError("index write failed")

    monkeypatch.setattr(index_store, "upsert_file", boom_upsert)

    with pytest.raises(ReplaceError):
        await replace_track(
            new_temp_path=new_tmp,
            expected_size=len(new_content),
            expected_hash=_sha256(new_content),
            library_root="downloads",
            library_local_path="artist/old.mp3",
            index_store=index_store,
        )

    # Rollback: old file restored from trash, new removed from library path
    assert old_path.exists()
    assert old_path.read_bytes() == old_content

    # Trash dir should be empty (old restored out of it)
    trash_path = downloads / ".trash" / "artist" / "old.mp3"
    assert not trash_path.exists()

    # New file not left at library path
    assert not old_path.read_bytes() == new_content

    # Index row unchanged (still has old metadata)
    conn = index_store._conn
    assert conn is not None
    row = conn.execute(
        """
        SELECT file_size, content_hash
        FROM library_files
        WHERE root = 'downloads' AND local_path = 'artist/old.mp3'
        """,
    ).fetchone()
    assert row is not None
    assert row[0] == len(old_content)
    assert row[1] == _sha256(old_content)


@pytest.mark.asyncio
async def test_second_run_over_already_moved_track_does_not_raise(
    tmp_settings: Path,
    index_store: LibraryIndexStore,
) -> None:
    """Old file already missing → replace proceeds as new-file addition."""
    downloads = Path(get_settings().download.downloads_dir)
    new_content = b"brand-new-track"

    # Old file never existed (already moved/consumed previously)
    old_path = downloads / "artist" / "old.mp3"

    new_tmp = tmp_settings / "new_tmp.mp3"
    _write_file(new_tmp, new_content)

    await _seed_index_row(
        index_store,
        root="downloads",
        local_path="artist/old.mp3",
        provider="test",
        external_id="ext-1",
        file_size=0,
        mtime_ns=0,
        content_hash="",
    )

    # Should not raise even though old file is missing
    await replace_track(
        new_temp_path=new_tmp,
        expected_size=len(new_content),
        expected_hash=_sha256(new_content),
        library_root="downloads",
        library_local_path="artist/old.mp3",
        index_store=index_store,
    )

    # New file is now at the library path
    assert old_path.exists()
    assert old_path.read_bytes() == new_content
    assert not new_tmp.exists()


@pytest.mark.asyncio
async def test_new_file_not_found_raises(
    tmp_settings: Path,
    index_store: LibraryIndexStore,
) -> None:
    """Missing temp file → ReplaceError before any file moves."""
    with pytest.raises(ReplaceError, match="New file not found"):
        await replace_track(
            new_temp_path=tmp_settings / "does-not-exist.mp3",
            expected_size=10,
            expected_hash=_sha256(b""),
            library_root="downloads",
            library_local_path="artist/old.mp3",
            index_store=index_store,
        )
