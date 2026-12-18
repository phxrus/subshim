"""Tests for the library index store (ADR-0015) and the `library index` CLI."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import platform
import sqlite3
import tempfile
from collections.abc import Callable, Generator
from pathlib import Path
from typing import IO, Any, cast
from unittest import mock

import pytest
from typer.testing import CliRunner

from subshim.cli.main import app
from subshim.core.config import default_data_dir
from subshim.storage.sqlite_index import LibraryIndexStore

runner = CliRunner()


@pytest.fixture
def tmp_db_path() -> Generator[str, None, None]:
    """A temporary database path that does not exist yet."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name
    yield db_path
    os.unlink(db_path)


@pytest.mark.asyncio
async def test_schema_created_on_new_db(tmp_db_path: str) -> None:
    """A brand-new database gets user_version=1 and all tables/indexes."""
    store = LibraryIndexStore(tmp_db_path)
    try:
        await store.initialize()
        assert await store.user_version() == 1

        # meta table exists
        meta = store._conn
        assert meta is not None
        row = meta.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='meta'"
        ).fetchone()
        assert row is not None

        row = meta.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='library_files'"
        ).fetchone()
        assert row is not None

        # All three indexes exist
        names = {
            row[0]
            for row in meta.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            ).fetchall()
        }
        assert "library_files_attribution" in names
        assert "library_files_hash" in names
        assert "library_files_scan" in names

        # Empty counts
        assert await store.total_count() == 0
        assert await store.root_count("downloads") == 0
        assert await store.root_count("persisted") == 0
        assert await store.last_scan_id() is None
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_reopen_keeps_data(tmp_db_path: str) -> None:
    """Reopening an existing DB preserves schema version and rows."""
    store = LibraryIndexStore(tmp_db_path)
    try:
        await store.initialize()
        await store.upsert_file(
            root="downloads",
            local_path="Artist/Album/01 - Track.flac",
            file_size=1234,
            mtime_ns=1_000_000_000,
            provider="yandex",
            external_id="ext-1",
            content_hash="abc",
            first_seen_at="2026-01-01T00:00:00Z",
            last_seen_at="2026-01-01T00:00:00Z",
            last_scan_id=7,
        )
    finally:
        await store.close()

    store2 = LibraryIndexStore(tmp_db_path)
    try:
        await store2.initialize()
        assert await store2.user_version() == 1
        assert await store2.total_count() == 1
        assert await store2.root_count("downloads") == 1
        assert await store2.root_count("persisted") == 0
        assert await store2.last_scan_id() == 7
    finally:
        await store2.close()


@pytest.mark.asyncio
async def test_upsert_conflict_updates_existing(tmp_db_path: str) -> None:
    """Upserting the same (root, local_path) updates the row instead of duplicating."""
    store = LibraryIndexStore(tmp_db_path)
    try:
        await store.initialize()
        await store.upsert_file(
            root="downloads",
            local_path="track.flac",
            file_size=1,
            mtime_ns=1,
            provider="a",
            external_id="x",
            content_hash=None,
            first_seen_at="2026-01-01T00:00:00Z",
            last_seen_at="2026-01-01T00:00:00Z",
            last_scan_id=1,
        )
        await store.upsert_file(
            root="downloads",
            local_path="track.flac",
            file_size=2,
            mtime_ns=2,
            provider="b",
            external_id="y",
            content_hash="h",
            first_seen_at="2026-01-01T00:00:00Z",
            last_seen_at="2026-01-02T00:00:00Z",
            last_scan_id=2,
        )
        assert await store.total_count() == 1
        assert await store.root_count("downloads") == 1
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_unknown_version_raises(tmp_db_path: str) -> None:
    """A database at an unknown (newer) user_version refuses to open."""
    conn = sqlite3.connect(tmp_db_path)
    try:
        conn.execute("PRAGMA user_version = 99")
        conn.commit()
    finally:
        conn.close()

    store = LibraryIndexStore(tmp_db_path)
    try:
        with pytest.raises(RuntimeError, match="user_version"):
            await store.initialize()
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_older_version_raises(tmp_db_path: str) -> None:
    """A database at an older user_version refuses to open with a clear error."""
    conn = sqlite3.connect(tmp_db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            PRAGMA user_version = 0;
            """
        )
        conn.commit()
    finally:
        conn.close()

    store = LibraryIndexStore(tmp_db_path)
    try:
        with pytest.raises(RuntimeError, match="user_version"):
            await store.initialize()
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_corrupt_db_raises(tmp_db_path: str) -> None:
    """A non-SQLite file raises a clear error instead of being silently rebuilt."""
    Path(tmp_db_path).write_text("not a sqlite database")

    store = LibraryIndexStore(tmp_db_path)
    try:
        with pytest.raises((RuntimeError, sqlite3.DatabaseError)):
            await store.initialize()
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_null_root_rejected(tmp_db_path: str) -> None:
    """Inserting a row with a NULL root must fail (ADR-0015: root TEXT NOT NULL)."""
    store = LibraryIndexStore(tmp_db_path)
    try:
        await store.initialize()
        assert store._conn is not None
        with pytest.raises(sqlite3.IntegrityError):
            store._conn.execute(
                """
                INSERT INTO library_files (
                    root, local_path, provider, external_id, file_size, mtime_ns,
                    content_hash, first_seen_at, last_seen_at, last_scan_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    None,
                    "track.flac",
                    "yandex",
                    "x",
                    1,
                    1,
                    None,
                    "2026-01-01T00:00:00Z",
                    "2026-01-01T00:00:00Z",
                    1,
                ),
            )
            store._conn.commit()
    finally:
        await store.close()


def test_cli_index_status_empty(tmp_path: Path) -> None:
    """`library index --json` reports a fresh index with expected values."""
    db_path = tmp_path / "library-index.db"
    result = runner.invoke(app, ["library", "index", "--db", str(db_path), "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["path"] == str(db_path)
    assert data["exists"] is True
    assert data["user_version"] == 1
    assert data["expected_version"] == 1
    assert data["total"] == 0
    assert data["downloads"] == 0
    assert data["persisted"] == 0
    assert data["last_scan_id"] is None


def test_cli_index_status_empty_table_smoke(tmp_path: Path) -> None:
    """The human-facing table still renders (exit code 0, title present)."""
    db_path = tmp_path / "library-index.db"
    result = runner.invoke(app, ["library", "index", "--db", str(db_path)])
    assert result.exit_code == 0, result.output
    assert "Library index status" in result.output


def test_cli_index_status_populated(tmp_path: Path) -> None:
    """`library index --json` shows counts after seeding rows."""
    db_path = tmp_path / "library-index.db"
    import asyncio

    async def seed() -> None:
        store = LibraryIndexStore(str(db_path))
        try:
            await store.initialize()
            await store.upsert_file(
                root="downloads",
                local_path="track.flac",
                file_size=1,
                mtime_ns=1,
                provider="yandex",
                external_id="x",
                content_hash=None,
                first_seen_at="2026-01-01T00:00:00Z",
                last_seen_at="2026-01-01T00:00:00Z",
                last_scan_id=3,
            )
        finally:
            await store.close()

    asyncio.run(seed())

    result = runner.invoke(app, ["library", "index", "--db", str(db_path), "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["path"] == str(db_path)
    assert data["exists"] is True
    assert data["user_version"] == 1
    assert data["expected_version"] == 1
    assert data["total"] == 1
    assert data["downloads"] == 1
    assert data["persisted"] == 0
    assert data["last_scan_id"] == 3


def test_cli_index_status_populated_table_smoke(tmp_path: Path) -> None:
    """The human-facing table renders for a populated index."""
    db_path = tmp_path / "library-index.db"

    async def seed() -> None:
        store = LibraryIndexStore(str(db_path))
        try:
            await store.initialize()
            await store.upsert_file(
                root="downloads",
                local_path="track.flac",
                file_size=1,
                mtime_ns=1,
                provider="yandex",
                external_id="x",
                content_hash=None,
                first_seen_at="2026-01-01T00:00:00Z",
                last_seen_at="2026-01-01T00:00:00Z",
                last_scan_id=3,
            )
        finally:
            await store.close()

    asyncio.run(seed())

    result = runner.invoke(app, ["library", "index", "--db", str(db_path)])
    assert result.exit_code == 0, result.output
    assert "Library index status" in result.output


def test_path_property_returns_db_path(tmp_db_path: str) -> None:
    """The `path` property returns the database path passed at construction."""
    store = LibraryIndexStore(tmp_db_path)
    assert store.path == tmp_db_path


@pytest.mark.asyncio
async def test_user_version_uninitialized_raises(tmp_db_path: str) -> None:
    """Reading user_version before initialize raises RuntimeError."""
    store = LibraryIndexStore(tmp_db_path)
    try:
        with pytest.raises(RuntimeError, match="Connection not initialized"):
            await store.user_version()
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_root_count_uninitialized_raises(tmp_db_path: str) -> None:
    """Reading root_count before initialize raises RuntimeError."""
    store = LibraryIndexStore(tmp_db_path)
    try:
        with pytest.raises(RuntimeError, match="Connection not initialized"):
            await store.root_count("downloads")
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_total_count_uninitialized_raises(tmp_db_path: str) -> None:
    """Reading total_count before initialize raises RuntimeError."""
    store = LibraryIndexStore(tmp_db_path)
    try:
        with pytest.raises(RuntimeError, match="Connection not initialized"):
            await store.total_count()
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_last_scan_id_uninitialized_raises(tmp_db_path: str) -> None:
    """Reading last_scan_id before initialize raises RuntimeError."""
    store = LibraryIndexStore(tmp_db_path)
    try:
        with pytest.raises(RuntimeError, match="Connection not initialized"):
            await store.last_scan_id()
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_upsert_file_uninitialized_raises(tmp_db_path: str) -> None:
    """Upserting before initialize raises RuntimeError."""
    store = LibraryIndexStore(tmp_db_path)
    try:
        with pytest.raises(RuntimeError, match="Connection not initialized"):
            await store.upsert_file(
                root="downloads",
                local_path="track.flac",
                file_size=1,
                mtime_ns=1,
                provider=None,
                external_id=None,
                content_hash=None,
                first_seen_at="2026-01-01T00:00:00Z",
                last_seen_at="2026-01-01T00:00:00Z",
                last_scan_id=1,
            )
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_check_version_uninitialized_raises(tmp_db_path: str) -> None:
    """_check_version raises RuntimeError when the connection is not open."""
    store = LibraryIndexStore(tmp_db_path)
    try:
        with pytest.raises(RuntimeError, match="Connection not initialized"):
            await store._check_version()
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_create_tables_uninitialized_raises(tmp_db_path: str) -> None:
    """_create_tables raises RuntimeError when the connection is not open."""
    store = LibraryIndexStore(tmp_db_path)
    try:
        with pytest.raises(RuntimeError, match="Connection not initialized"):
            await store._create_tables()
    finally:
        await store.close()


def test_default_data_dir_uses_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """SUBSHIM_DATA_DIR is returned as-is (trailing slash stripped)."""
    monkeypatch.setenv("SUBSHIM_DATA_DIR", "C:/custom/data/")
    assert default_data_dir() == "C:/custom/data"


def test_default_data_dir_windows_localappdata(monkeypatch: pytest.MonkeyPatch) -> None:
    """On Windows without SUBSHIM_DATA_DIR, LOCALAPPDATA/Subshim is used."""
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setenv("LOCALAPPDATA", "C:/Users/test/AppData/Local")
    monkeypatch.delenv("SUBSHIM_DATA_DIR", raising=False)
    assert default_data_dir() == "C:/Users/test/AppData/Local/Subshim"


def test_default_data_dir_linux_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """On Linux without SUBSHIM_DATA_DIR, /data is returned."""
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.delenv("SUBSHIM_DATA_DIR", raising=False)
    assert default_data_dir() == "/data"


def test_cli_index_status_runtime_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`library index` exits 1 and prints the error when initialize raises."""

    def boom(*args: object, **kwargs: object) -> sqlite3.Connection:
        raise RuntimeError("boom")

    monkeypatch.setattr("sqlite3.connect", boom)
    db_path = tmp_path / "library-index.db"
    result = runner.invoke(app, ["library", "index", "--db", str(db_path), "--json"])
    assert result.exit_code == 1, result.output
    assert "Error:" in result.output
    assert "boom" in result.output


@pytest.mark.asyncio
async def test_cheap_check_uninitialized_raises(tmp_path: Path) -> None:
    """cheap_check raises RuntimeError when the connection is not initialized."""
    store = LibraryIndexStore(tmp_path / "index.db")
    try:
        with pytest.raises(RuntimeError, match="Connection not initialized"):
            await store.cheap_check(
                root="downloads",
                local_path="song.flac",
                file_size=0,
                mtime_ns=0,
            )
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_cheap_check_skips_read_when_size_and_mtime_match(
    tmp_path: Path,
) -> None:
    """A matching size+mtime row returns the stored hash without reading the file."""
    store = LibraryIndexStore(tmp_path / "index.db")
    try:
        await store.initialize()
        file_path = tmp_path / "song.flac"
        file_path.write_bytes(b"audio bytes")
        stat = file_path.stat()
        expected = hashlib.sha256(b"audio bytes").hexdigest()
        await store.upsert_file(
            root="downloads",
            local_path="song.flac",
            file_size=stat.st_size,
            mtime_ns=stat.st_mtime_ns,
            provider="yandex",
            external_id="ext-1",
            content_hash=expected,
            first_seen_at="2026-01-01T00:00:00Z",
            last_seen_at="2026-01-01T00:00:00Z",
            last_scan_id=1,
        )

        read_count = 0
        original_open = cast(Callable[..., IO[Any]], open)

        def counting_open(
            path: str | Path | int | bytes,
            mode: str = "rb",
            *args: object,
            **kwargs: object,
        ) -> IO[Any]:
            nonlocal read_count
            if str(path) == str(file_path) and mode == "rb":
                read_count += 1
            return original_open(path, mode, *args, **kwargs)

        with mock.patch("subshim.storage.sqlite_index.open", counting_open):
            result = await store.cheap_check(
                root="downloads",
                local_path="song.flac",
                file_size=stat.st_size,
                mtime_ns=stat.st_mtime_ns,
            )
        assert result == expected
        assert read_count == 0
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_cheap_check_returns_none_on_null_hash(tmp_path: Path) -> None:
    """A NULL content_hash means the file must be hashed once."""
    store = LibraryIndexStore(tmp_path / "index.db")
    try:
        await store.initialize()
        file_path = tmp_path / "song.flac"
        file_path.write_bytes(b"audio bytes")
        stat = file_path.stat()
        await store.upsert_file(
            root="downloads",
            local_path="song.flac",
            file_size=stat.st_size,
            mtime_ns=stat.st_mtime_ns,
            provider="yandex",
            external_id="ext-1",
            content_hash=None,
            first_seen_at="2026-01-01T00:00:00Z",
            last_seen_at="2026-01-01T00:00:00Z",
            last_scan_id=1,
        )

        result = await store.cheap_check(
            root="downloads",
            local_path="song.flac",
            file_size=stat.st_size,
            mtime_ns=stat.st_mtime_ns,
        )
        assert result is None
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_cheap_check_rehashes_when_size_or_mtime_differs(
    tmp_path: Path,
) -> None:
    """A differing size or mtime returns None so the file gets hashed."""
    store = LibraryIndexStore(tmp_path / "index.db")
    try:
        await store.initialize()
        file_path = tmp_path / "song.flac"
        file_path.write_bytes(b"audio bytes")
        stat = file_path.stat()
        await store.upsert_file(
            root="downloads",
            local_path="song.flac",
            file_size=stat.st_size,
            mtime_ns=stat.st_mtime_ns,
            provider="yandex",
            external_id="ext-1",
            content_hash=hashlib.sha256(b"audio bytes").hexdigest(),
            first_seen_at="2026-01-01T00:00:00Z",
            last_seen_at="2026-01-01T00:00:00Z",
            last_scan_id=1,
        )

        # Same content but different mtime -> cheap check does not skip.
        assert (
            await store.cheap_check(
                root="downloads",
                local_path="song.flac",
                file_size=stat.st_size,
                mtime_ns=stat.st_mtime_ns + 1_000_000,
            )
            is None
        )

        # Different size -> cheap check does not skip.
        assert (
            await store.cheap_check(
                root="downloads",
                local_path="song.flac",
                file_size=stat.st_size + 1,
                mtime_ns=stat.st_mtime_ns,
            )
            is None
        )

        # Unknown path -> None.
        assert (
            await store.cheap_check(
                root="downloads",
                local_path="missing.flac",
                file_size=0,
                mtime_ns=0,
            )
            is None
        )
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_hash_stability_across_two_reads(tmp_path: Path) -> None:
    """Reading the same file twice returns the same sha256 hex digest."""
    store = LibraryIndexStore(tmp_path / "index.db")
    try:
        await store.initialize()
        file_path = tmp_path / "song.flac"
        file_path.write_bytes(b"audio bytes that should be hashed")
        first = await store.hash_file(file_path)
        second = await store.hash_file(file_path)
        assert first == second
        assert first == hashlib.sha256(b"audio bytes that should be hashed").hexdigest()
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_hash_changes_when_one_byte_changes(tmp_path: Path) -> None:
    """Changing a single byte produces a different sha256 digest."""
    store = LibraryIndexStore(tmp_path / "index.db")
    try:
        await store.initialize()
        file_path = tmp_path / "song.flac"
        file_path.write_bytes(b"audio bytes that should be hashed")
        first = await store.hash_file(file_path)
        file_path.write_bytes(b"audio bytes that should be hashd")
        second = await store.hash_file(file_path)
        assert first != second
        assert second == hashlib.sha256(b"audio bytes that should be hashd").hexdigest()
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_chunked_reading_file_larger_than_chunk(tmp_path: Path) -> None:
    """A file larger than CHUNK_SIZE is hashed correctly via fixed chunks."""
    store = LibraryIndexStore(tmp_path / "index.db")
    try:
        await store.initialize()
        chunk = store.CHUNK_SIZE
        content = b"A" * (chunk + 1024)
        file_path = tmp_path / "big.flac"
        file_path.write_bytes(content)
        result = await store.hash_file(file_path)
        assert result == hashlib.sha256(content).hexdigest()
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_unreadable_file_records_no_hash_and_does_not_abort(
    tmp_path: Path,
) -> None:
    """An unreadable file returns None instead of raising."""
    store = LibraryIndexStore(tmp_path / "index.db")
    try:
        await store.initialize()

        class BoomOpen:
            def __call__(
                self,
                *args: object,
                object_mode: str = "rb",
                **kwargs: object,
            ) -> None:
                raise OSError("unreadable")

        with mock.patch("subshim.storage.sqlite_index.open", BoomOpen()):
            result = await store.hash_file(tmp_path / "missing.flac")
        assert result is None
    finally:
        await store.close()
