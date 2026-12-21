"""Tests for the library-index add service (`services/library_index.py`)."""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from subshim.core.config import Settings
from subshim.services import library_index as library_index_service
from subshim.services.library_index import add_paths_to_index
from subshim.storage.sqlite_index import LibraryIndexStore


def _make_settings(
    tmp_path: Path,
    *,
    downloads: Path | None = None,
    persisted: Path | None = None,
) -> Settings:
    return Settings.model_validate(
        {
            "upstreams": [
                {"name": "test", "type": "local", "url": str(tmp_path / "music")}
            ],
            "clients": [{"username": "u", "password": "p"}],
            "download": {
                "downloads_dir": str(downloads or tmp_path / "downloads"),
                "persisted_dir": str(persisted or tmp_path / "persisted"),
            },
            "storage": {"sqlite_path": str(tmp_path / "library.db")},
        }
    )


def _row(db_path: Path, root: str, local_path: str) -> dict[str, Any]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            "SELECT * FROM library_files WHERE root = ? AND local_path = ?",
            (root, local_path),
        ).fetchone()
        assert row is not None
        return dict(row)
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_add_absolute_path_records_metadata_and_attribution(
    tmp_path: Path,
) -> None:
    downloads = tmp_path / "downloads"
    audio = downloads / "Artist" / "Album" / "01 - Song.flac"
    audio.parent.mkdir(parents=True)
    audio.write_bytes(b"audio-data")
    settings = _make_settings(tmp_path, downloads=downloads)
    db_path = tmp_path / "library-index.db"

    result = await add_paths_to_index(
        [str(audio)],
        settings=settings,
        db_path=db_path,
        provider="yandex",
        external_id="ext-1",
    )

    assert result.added == 1
    assert result.updated == 0
    assert result.failed == 0
    entry = result.entries[0]
    assert entry.path == str(audio)
    assert entry.root == "downloads"
    assert entry.local_path == "Artist/Album/01 - Song.flac"
    assert entry.status == "added"
    assert entry.file_size == len(b"audio-data")
    assert entry.mtime_ns == audio.stat().st_mtime_ns
    assert entry.content_hash == hashlib.sha256(b"audio-data").hexdigest()
    assert entry.error is None

    row = _row(db_path, "downloads", "Artist/Album/01 - Song.flac")
    assert row["provider"] == "yandex"
    assert row["external_id"] == "ext-1"
    assert row["content_hash"] == entry.content_hash
    assert row["last_scan_id"] == 0
    assert row["first_seen_at"] == row["last_seen_at"]
    assert row["first_seen_at"].endswith("Z")


@pytest.mark.asyncio
async def test_add_relative_path_updates_existing_row(
    tmp_path: Path,
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    audio = downloads / "a.mp3"
    audio.write_bytes(b"one")
    settings = _make_settings(tmp_path, downloads=downloads)
    db_path = tmp_path / "library-index.db"

    first = await add_paths_to_index(
        ["a.mp3"],
        settings=settings,
        db_path=db_path,
        root="downloads",
        provider="yandex",
        external_id="ext-1",
    )
    assert first.added == 1
    first_seen = _row(db_path, "downloads", "a.mp3")["first_seen_at"]

    audio.write_bytes(b"two-bytes")
    second = await add_paths_to_index(
        ["a.mp3"],
        settings=settings,
        db_path=db_path,
        root="downloads",
    )

    assert second.added == 0
    assert second.updated == 1
    assert second.entries[0].status == "updated"
    assert second.entries[0].file_size == len(b"two-bytes")
    row = _row(db_path, "downloads", "a.mp3")
    assert row["first_seen_at"] == first_seen
    # Omitting attribution preserves what was already recorded.
    assert row["provider"] == "yandex"
    assert row["external_id"] == "ext-1"

    third = await add_paths_to_index(
        ["a.mp3"],
        settings=settings,
        db_path=db_path,
        root="downloads",
        provider="local",
        external_id="ext-2",
    )
    assert third.updated == 1
    row = _row(db_path, "downloads", "a.mp3")
    assert row["provider"] == "local"
    assert row["external_id"] == "ext-2"
    conn = sqlite3.connect(db_path)
    try:
        total = conn.execute("SELECT COUNT(*) FROM library_files").fetchone()[0]
    finally:
        conn.close()
    assert total == 1


@pytest.mark.asyncio
async def test_add_relative_paths_search_downloads_then_persisted(
    tmp_path: Path,
) -> None:
    downloads = tmp_path / "downloads"
    persisted = tmp_path / "persisted"
    downloads.mkdir()
    persisted.mkdir()
    (downloads / "both.flac").write_bytes(b"d")
    (persisted / "both.flac").write_bytes(b"p")
    (persisted / "only-persisted.flac").write_bytes(b"x")
    settings = _make_settings(tmp_path, downloads=downloads, persisted=persisted)
    db_path = tmp_path / "library-index.db"

    result = await add_paths_to_index(
        ["both.flac", "only-persisted.flac"],
        settings=settings,
        db_path=db_path,
    )

    assert result.added == 2
    assert result.entries[0].root == "downloads"
    assert result.entries[0].local_path == "both.flac"
    assert result.entries[1].root == "persisted"
    assert result.entries[1].local_path == "only-persisted.flac"
    assert _row(db_path, "downloads", "both.flac")["file_size"] == 1
    assert _row(db_path, "persisted", "only-persisted.flac")["file_size"] == 1


@pytest.mark.asyncio
async def test_add_absolute_path_uses_longest_nested_root(
    tmp_path: Path,
) -> None:
    downloads = tmp_path / "downloads"
    persisted = downloads / "persisted"
    persisted.mkdir(parents=True)
    audio = persisted / "nested.flac"
    audio.write_bytes(b"nested")
    settings = _make_settings(tmp_path, downloads=downloads, persisted=persisted)
    db_path = tmp_path / "library-index.db"

    result = await add_paths_to_index([str(audio)], settings=settings, db_path=db_path)

    assert result.added == 1
    assert result.entries[0].root == "persisted"
    assert result.entries[0].local_path == "nested.flac"


@pytest.mark.asyncio
async def test_add_persisted_absolute_path_with_root_hint(tmp_path: Path) -> None:
    persisted = tmp_path / "persisted"
    persisted.mkdir()
    audio = persisted / "p.flac"
    audio.write_bytes(b"p")
    settings = _make_settings(tmp_path, persisted=persisted)
    db_path = tmp_path / "library-index.db"

    result = await add_paths_to_index(
        [str(audio)],
        settings=settings,
        db_path=db_path,
        root="persisted",
    )

    assert result.added == 1
    assert result.entries[0].root == "persisted"


@pytest.mark.asyncio
async def test_add_rejects_missing_outside_mismatched_and_directories(
    tmp_path: Path,
) -> None:
    downloads = tmp_path / "downloads"
    persisted = tmp_path / "persisted"
    (downloads / "sub").mkdir(parents=True)
    persisted.mkdir()
    persisted_file = persisted / "p.flac"
    persisted_file.write_bytes(b"p")
    outside = tmp_path / "outside.flac"
    outside.write_bytes(b"o")
    settings = _make_settings(tmp_path, downloads=downloads, persisted=persisted)
    db_path = tmp_path / "library-index.db"

    missing_abs = await add_paths_to_index(
        [str(tmp_path / "missing.flac")],
        settings=settings,
        db_path=db_path,
    )
    assert missing_abs.failed == 1
    assert "file not found" in (missing_abs.entries[0].error or "")

    outside_result = await add_paths_to_index(
        [str(outside)], settings=settings, db_path=db_path
    )
    assert outside_result.failed == 1
    assert "outside the configured library roots" in (
        outside_result.entries[0].error or ""
    )

    mismatch = await add_paths_to_index(
        [str(persisted_file)],
        settings=settings,
        db_path=db_path,
        root="downloads",
    )
    assert mismatch.failed == 1
    assert "outside the downloads root" in (mismatch.entries[0].error or "")

    directories = await add_paths_to_index(
        [str(downloads / "sub"), "sub"],
        settings=settings,
        db_path=db_path,
        root="downloads",
    )
    assert directories.added == 0
    assert directories.failed == 2
    assert all(
        "not a regular file" in (entry.error or "") for entry in directories.entries
    )


@pytest.mark.asyncio
async def test_add_rejects_missing_relative_paths(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    settings = _make_settings(tmp_path, downloads=downloads)
    db_path = tmp_path / "library-index.db"

    with_root = await add_paths_to_index(
        ["missing.flac"],
        settings=settings,
        db_path=db_path,
        root="downloads",
    )
    without_root = await add_paths_to_index(
        ["missing.flac"], settings=settings, db_path=db_path
    )

    assert "file not found under the downloads root" in (
        with_root.entries[0].error or ""
    )
    assert "file not found under downloads or persisted roots" in (
        without_root.entries[0].error or ""
    )


@pytest.mark.asyncio
async def test_add_rejects_empty_path_string(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    db_path = tmp_path / "library-index.db"

    result = await add_paths_to_index(["   "], settings=settings, db_path=db_path)

    assert result.failed == 1
    assert result.entries[0].error == "path must not be empty"


@pytest.mark.asyncio
async def test_add_rejects_resolved_path_outside_root_and_resolve_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    (downloads / "escape.flac").write_bytes(b"e")
    (downloads / "loop.flac").write_bytes(b"l")
    outside = tmp_path / "outside.flac"
    outside.write_bytes(b"o")
    settings = _make_settings(tmp_path, downloads=downloads)
    db_path = tmp_path / "library-index.db"
    real_resolve = Path.resolve

    def fake_resolve(self: Path, strict: bool = False) -> Path:
        if self.name == "escape.flac":
            return outside
        if self.name == "loop.flac":
            raise OSError("symlink loop")
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", fake_resolve)

    result = await add_paths_to_index(
        ["escape.flac", "loop.flac"],
        settings=settings,
        db_path=db_path,
    )

    assert result.added == 0
    assert result.failed == 2
    assert all(
        "file not found under downloads or persisted roots" in (e.error or "")
        for e in result.entries
    )


@pytest.mark.asyncio
async def test_add_reports_unreadable_hash_and_write_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    audio = downloads / "a.flac"
    audio.write_bytes(b"a")
    settings = _make_settings(tmp_path, downloads=downloads)
    db_path = tmp_path / "library-index.db"

    async def no_hash(self: LibraryIndexStore, path: str | Path) -> str | None:
        return None

    original_hash = LibraryIndexStore.hash_file
    monkeypatch.setattr(LibraryIndexStore, "hash_file", no_hash)
    unreadable = await add_paths_to_index(
        [str(audio)], settings=settings, db_path=db_path
    )
    assert unreadable.failed == 1
    assert unreadable.entries[0].error == "cannot read file"
    monkeypatch.setattr(LibraryIndexStore, "hash_file", original_hash)

    async def boom_upsert(self: LibraryIndexStore, **kwargs: Any) -> None:
        raise RuntimeError("db locked")

    monkeypatch.setattr(LibraryIndexStore, "upsert_file", boom_upsert)
    failed_write = await add_paths_to_index(
        [str(audio)], settings=settings, db_path=db_path
    )
    assert failed_write.failed == 1
    assert "failed to write index: db locked" in (failed_write.entries[0].error or "")


@pytest.mark.asyncio
async def test_add_validates_top_level_arguments(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    db_path = tmp_path / "library-index.db"

    with pytest.raises(ValueError, match="At least one path"):
        await add_paths_to_index([], settings=settings, db_path=db_path)
    with pytest.raises(ValueError, match="root must be"):
        await add_paths_to_index(
            ["x"], settings=settings, db_path=db_path, root="other"
        )
    with pytest.raises(ValueError, match="provided together"):
        await add_paths_to_index(
            ["x"], settings=settings, db_path=db_path, provider="local"
        )
    with pytest.raises(ValueError, match="provided together"):
        await add_paths_to_index(
            ["x"], settings=settings, db_path=db_path, external_id="ext"
        )


@pytest.mark.asyncio
async def test_add_uses_default_data_dir_when_db_path_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    (downloads / "a.flac").write_bytes(b"a")
    settings = _make_settings(tmp_path, downloads=downloads)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(
        library_index_service,
        "default_data_dir",
        lambda: str(data_dir),
    )

    result = await add_paths_to_index(["a.flac"], settings=settings, root="downloads")

    assert result.added == 1
    assert (data_dir / "library-index.db").is_file()


@pytest.mark.asyncio
async def test_add_preserves_current_last_scan_id(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    (downloads / "a.flac").write_bytes(b"a")
    settings = _make_settings(tmp_path, downloads=downloads)
    db_path = tmp_path / "library-index.db"
    store = LibraryIndexStore(db_path)
    try:
        await store.initialize()
        await store.upsert_file(
            root="downloads",
            local_path="seed.flac",
            file_size=1,
            mtime_ns=1,
            provider=None,
            external_id=None,
            content_hash=None,
            first_seen_at="2026-01-01T00:00:00Z",
            last_seen_at="2026-01-01T00:00:00Z",
            last_scan_id=7,
        )
    finally:
        await store.close()

    result = await add_paths_to_index(
        [str(downloads / "a.flac")], settings=settings, db_path=db_path
    )

    assert result.added == 1
    assert _row(db_path, "downloads", "a.flac")["last_scan_id"] == 7
    store = LibraryIndexStore(db_path)
    try:
        await store.initialize()
        assert await store.last_scan_id() == 7
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_index_store_get_attribution_uninitialized_raises(
    tmp_path: Path,
) -> None:
    store = LibraryIndexStore(tmp_path / "library-index.db")
    try:
        with pytest.raises(RuntimeError, match="Connection not initialized"):
            await store.get_attribution(root="downloads", local_path="x.flac")
    finally:
        await store.close()
