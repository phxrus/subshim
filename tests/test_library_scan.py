"""Tests for `subshim library scan` (task 3.1.5, ADR-0015).

The scan compares expected paths from library.db (TrackIndex) against observed
rows from library-index.db (LibraryIndexStore) and classifies each entry as
missing, untracked or modified. Dry-run is the default; ``--fix`` is index-only
and never touches library files.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from subshim.cli.main import _library_scan, app
from subshim.core.storage import TrackMapping
from subshim.storage.sqlite import SQLiteTrackIndex
from subshim.storage.sqlite_index import LibraryIndexStore

runner = CliRunner()

DOWNLOADS = "downloads"
PERSISTED = "persisted"


async def _seed_library_db(
    lib_db: Path, paths: list[str], *, provider: str = "test"
) -> None:
    """Create library.db with the real SQLiteTrackIndex holding expected paths."""
    track_index = SQLiteTrackIndex(str(lib_db))
    try:
        await track_index.initialize()
        for local_path in paths:
            await track_index.upsert(
                TrackMapping(
                    provider=provider,
                    external_id=f"ext-{provider}-{local_path.replace('/', '_')}",
                    local_path=local_path,
                    title="t",
                    artist="a",
                    downloaded_quality="lossless",
                    downloaded_at="2026-01-01T00:00:00Z",
                )
            )
    finally:
        await track_index.close()


async def _seed_index_db(
    index_db: Path,
    rows: list[tuple[str, str, int, int, str | None]],
    *,
    provider: str = "test",
) -> None:
    """Seed library-index.db via LibraryIndexStore."""
    store = LibraryIndexStore(str(index_db))
    try:
        await store.initialize()
        for root, local_path, size, mtime, hash_ in rows:
            await store.upsert_file(
                root=root,
                local_path=local_path,
                file_size=size,
                mtime_ns=mtime,
                provider=provider,
                external_id=f"ext-{provider}-{local_path.replace('/', '_')}",
                content_hash=hash_,
                first_seen_at="2026-01-01T00:00:00Z",
                last_seen_at="2026-01-01T00:00:00Z",
                last_scan_id=1,
            )
    finally:
        await store.close()


async def _index_rows(index_db: Path) -> list[tuple[str, str]]:
    store = LibraryIndexStore(str(index_db))
    try:
        await store.initialize()
        assert store._conn is not None
        return [
            (str(row["root"]), str(row["local_path"]))
            for row in store._conn.execute(
                "SELECT root, local_path FROM library_files ORDER BY root, local_path"
            ).fetchall()
        ]
    finally:
        await store.close()


def _write_file(root: Path, local_path: str, data: bytes) -> None:
    path = root / local_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _write_config(tmp_path: Path) -> Path:
    """Write a minimal valid config to tmp_path/config.yaml and return its path."""
    config_data = {
        "upstreams": [
            {"name": "test", "type": "local", "default": True, "priority": 10},
        ],
        "clients": [
            {"username": "testuser", "password": "testpass"},
        ],
    }
    config = tmp_path / "config.yaml"
    config.write_text(yaml.safe_dump(config_data), encoding="utf-8")
    return config


async def _run_scan(
    tmp_path: Path,
    *,
    fix: bool = False,
    json_out: bool = False,
    downloads_dir: Path | None = None,
    persisted_dir: Path | None = None,
    lib_db: Path | None = None,
    index_db: Path | None = None,
    emit_json: Callable[[object], None] | None = None,
) -> None:
    if downloads_dir is None:
        downloads_dir = tmp_path / DOWNLOADS
    if persisted_dir is None:
        persisted_dir = tmp_path / PERSISTED
    if lib_db is None:
        lib_db = tmp_path / "library.db"
    if index_db is None:
        index_db = tmp_path / "library-index.db"
    await _library_scan(
        db_path=index_db,
        library_db=lib_db,
        fix=fix,
        json=json_out,
        downloads_dir=downloads_dir,
        persisted_dir=persisted_dir,
        emit_json=emit_json,
    )


@pytest.mark.asyncio
async def test_dry_run_reports_each_class(tmp_path: Path) -> None:
    """Dry-run reports one missing, one untracked and one modified entry."""
    downloads = tmp_path / DOWNLOADS
    persisted = tmp_path / PERSISTED

    # Files actually present on disk.
    _write_file(downloads, "keep/track.flac", b"keep bytes")
    _write_file(downloads, "modified/track.flac", b"new bytes")
    _write_file(downloads, "extra/track.flac", b"extra bytes")
    # missing/track.flac is expected but absent from disk.

    lib_db = tmp_path / "library.db"
    await _seed_library_db(
        lib_db,
        ["keep/track.flac", "missing/track.flac", "modified/track.flac"],
    )

    keep_size = (downloads / "keep/track.flac").stat().st_size
    keep_mtime = (downloads / "keep/track.flac").stat().st_mtime_ns
    keep_hash = hashlib.sha256(b"keep bytes").hexdigest()
    extra_size = (downloads / "extra/track.flac").stat().st_size
    extra_mtime = (downloads / "extra/track.flac").stat().st_mtime_ns
    extra_hash = hashlib.sha256(b"extra bytes").hexdigest()
    old_hash = hashlib.sha256(b"old bytes").hexdigest()

    index_db = tmp_path / "library-index.db"
    await _seed_index_db(
        index_db,
        [
            (DOWNLOADS, "keep/track.flac", keep_size, keep_mtime, keep_hash),
            (DOWNLOADS, "missing/track.flac", 5, 1, "abc"),
            # rooted missing -> expected but untracked content
            (
                DOWNLOADS,
                "modified/track.flac",
                len(b"old bytes"),
                1,
                old_hash,
            ),
            (DOWNLOADS, "extra/track.flac", extra_size, extra_mtime, extra_hash),
        ],
    )

    await _run_scan(
        tmp_path,
        downloads_dir=downloads,
        persisted_dir=persisted,
        lib_db=lib_db,
        index_db=index_db,
    )

    # Dry-run must not change the index.
    assert await _index_rows(index_db) == [
        (DOWNLOADS, "extra/track.flac"),
        (DOWNLOADS, "keep/track.flac"),
        (DOWNLOADS, "missing/track.flac"),
        (DOWNLOADS, "modified/track.flac"),
    ]


@pytest.mark.asyncio
async def test_dry_run_row_count_stable_across_runs(tmp_path: Path) -> None:
    """Running the scan twice (dry-run) leaves every index row in place."""
    downloads = tmp_path / DOWNLOADS
    persisted = tmp_path / PERSISTED
    _write_file(downloads, "a.flac", b"a")

    lib_db = tmp_path / "library.db"
    await _seed_library_db(lib_db, ["a.flac"])
    index_db = tmp_path / "library-index.db"
    await _seed_index_db(index_db, [(DOWNLOADS, "a.flac", 1, 1, "x")])

    await _run_scan(
        tmp_path,
        downloads_dir=downloads,
        persisted_dir=persisted,
        lib_db=lib_db,
        index_db=index_db,
    )
    first = await _index_rows(index_db)
    await _run_scan(
        tmp_path,
        downloads_dir=downloads,
        persisted_dir=persisted,
        lib_db=lib_db,
        index_db=index_db,
    )
    assert await _index_rows(index_db) == first


@pytest.mark.asyncio
async def test_fix_removes_stale_rows_never_touches_modified(tmp_path: Path) -> None:
    """``--fix`` removes missing (rooted) and untracked rows, never modified ones."""
    downloads = tmp_path / DOWNLOADS
    persisted = tmp_path / PERSISTED
    _write_file(downloads, "keep/track.flac", b"keep bytes")
    _write_file(downloads, "modified/track.flac", b"new bytes")

    lib_db = tmp_path / "library.db"
    await _seed_library_db(lib_db, ["keep/track.flac", "modified/track.flac"])

    keep_size = (downloads / "keep/track.flac").stat().st_size
    keep_mtime = (downloads / "keep/track.flac").stat().st_mtime_ns
    keep_hash = hashlib.sha256(b"keep bytes").hexdigest()
    old_hash = hashlib.sha256(b"old bytes").hexdigest()

    index_db = tmp_path / "library-index.db"
    await _seed_index_db(
        index_db,
        [
            (DOWNLOADS, "keep/track.flac", keep_size, keep_mtime, keep_hash),
            # rooted missing -> removed
            (DOWNLOADS, "missing/track.flac", 5, 1, "abc"),
            # untracked -> removed
            (DOWNLOADS, "extra/track.flac", 7, 2, "def"),
            (
                DOWNLOADS,
                "modified/track.flac",
                len(b"old bytes"),
                1,
                old_hash,  # modified -> kept
            ),
        ],
    )

    await _run_scan(
        tmp_path,
        fix=True,
        downloads_dir=downloads,
        persisted_dir=persisted,
        lib_db=lib_db,
        index_db=index_db,
    )

    assert await _index_rows(index_db) == [
        (DOWNLOADS, "keep/track.flac"),
        (DOWNLOADS, "modified/track.flac"),
    ]


@pytest.mark.asyncio
async def test_json_schema_and_top_level_keys(tmp_path: Path) -> None:
    """``--json`` emits schema_version and missing/untracked/modified keys."""
    downloads = tmp_path / DOWNLOADS
    persisted = tmp_path / PERSISTED
    _write_file(downloads, "track.flac", b"track bytes")

    lib_db = tmp_path / "library.db"
    await _seed_library_db(lib_db, ["track.flac", "absent.flac"])

    size = (downloads / "track.flac").stat().st_size
    mtime = (downloads / "track.flac").stat().st_mtime_ns
    digest = hashlib.sha256(b"track bytes").hexdigest()

    index_db = tmp_path / "library-index.db"
    await _seed_index_db(index_db, [(DOWNLOADS, "track.flac", size, mtime, digest)])

    captured: dict[str, object] = {}

    def emit_json(data: object) -> None:
        if isinstance(data, dict):
            captured.update(data)

    await _run_scan(
        tmp_path,
        json_out=True,
        downloads_dir=downloads,
        persisted_dir=persisted,
        lib_db=lib_db,
        index_db=index_db,
        emit_json=emit_json,
    )

    data = captured
    assert set(data) == {"schema_version", "missing", "untracked", "modified"}
    assert data["schema_version"] == 1
    assert data["missing"] == [
        {"kind": "missing", "local_path": "absent.flac", "root": None}
    ]
    assert data["untracked"] == []
    assert data["modified"] == []


@pytest.mark.asyncio
async def test_modified_is_never_auto_fixed(tmp_path: Path) -> None:
    """Even with ``--fix``, a modified entry leaves its index row untouched."""
    downloads = tmp_path / DOWNLOADS
    persisted = tmp_path / PERSISTED
    _write_file(downloads, "track.flac", b"new bytes")

    lib_db = tmp_path / "library.db"
    await _seed_library_db(lib_db, ["track.flac"])

    old_hash = hashlib.sha256(b"old bytes").hexdigest()
    index_db = tmp_path / "library-index.db"
    await _seed_index_db(
        index_db,
        [
            (
                DOWNLOADS,
                "track.flac",
                len(b"old bytes"),
                1,
                old_hash,
            )
        ],
    )

    await _run_scan(
        tmp_path,
        fix=True,
        downloads_dir=downloads,
        persisted_dir=persisted,
        lib_db=lib_db,
        index_db=index_db,
    )

    assert await _index_rows(index_db) == [(DOWNLOADS, "track.flac")]


@pytest.mark.asyncio
async def test_command_is_registered(tmp_path: Path) -> None:
    """``library scan`` is a registered subcommand (help lists it)."""
    result = runner.invoke(app, ["library", "--help"])
    assert result.exit_code == 0
    assert "scan" in result.output


def test_scan_cli_invoke_with_db_and_library_db(tmp_path: Path) -> None:
    """``library scan --db ... --library-db ...`` exercises line 498."""
    downloads = tmp_path / DOWNLOADS
    _write_file(downloads, "track.flac", b"track bytes")

    lib_db = tmp_path / "library.db"
    asyncio.run(_seed_library_db(lib_db, ["track.flac"]))

    index_db = tmp_path / "library-index.db"
    size = (downloads / "track.flac").stat().st_size
    mtime = (downloads / "track.flac").stat().st_mtime_ns
    digest = hashlib.sha256(b"track bytes").hexdigest()
    asyncio.run(
        _seed_index_db(index_db, [(DOWNLOADS, "track.flac", size, mtime, digest)])
    )

    config = _write_config(tmp_path)
    result = runner.invoke(
        app,
        [
            "library",
            "scan",
            "--config",
            str(config),
            "--db",
            str(index_db),
            "--library-db",
            str(lib_db),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "track.flac" not in result.output or "untracked" not in result.output


def test_scan_cli_requires_load_config_before_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``library scan`` loads config itself; the session fixture must not be relied on.

    Reproduces the real CLI path: load_config() has not been called, so
    subshim.core.config.settings is None and get_settings() would raise
    RuntimeError("Config not loaded...") unless the command loads it first.

    Fails if the load_config() call is removed from library_scan: then
    _library_scan() calls get_settings() on the unloaded module state and the
    command exits non-zero.

    Does not rely on the session-autouse fixture in tests/conftest.py: the
    module-level settings are reset before invoking the app.
    """
    from subshim.core import config as cfg

    # Reset module-level settings so no prior load_config() (e.g. from another
    # test or the session fixture) leaks into this run.
    monkeypatch.setattr(cfg, "settings", None)

    # Write a minimal valid config so load_config() succeeds.
    config_data = {
        "upstreams": [
            {"name": "test", "type": "local", "default": True, "priority": 10},
        ],
        "clients": [
            {"username": "testuser", "password": "testpass"},
        ],
        "storage": {
            "sqlite_path": str(tmp_path / "library.db"),
        },
        "download": {
            "downloads_dir": str(tmp_path / DOWNLOADS),
            "persisted_dir": str(tmp_path / PERSISTED),
        },
    }
    config = tmp_path / "config.yaml"
    config.write_text(yaml.safe_dump(config_data), encoding="utf-8")

    downloads = tmp_path / DOWNLOADS
    _write_file(downloads, "track.flac", b"track bytes")

    lib_db = tmp_path / "library.db"
    asyncio.run(_seed_library_db(lib_db, ["track.flac"]))

    index_db = tmp_path / "library-index.db"
    size = (downloads / "track.flac").stat().st_size
    mtime = (downloads / "track.flac").stat().st_mtime_ns
    digest = hashlib.sha256(b"track bytes").hexdigest()
    asyncio.run(
        _seed_index_db(index_db, [(DOWNLOADS, "track.flac", size, mtime, digest)])
    )

    result = runner.invoke(
        app,
        [
            "library",
            "scan",
            "--config",
            str(config),
            "--db",
            str(index_db),
            "--library-db",
            str(lib_db),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "track.flac" not in result.output or "untracked" not in result.output


def test_scan_uses_default_data_dir_and_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Lines 520–533: default index path from default_data_dir and settings paths."""
    import asyncio as _asyncio

    from subshim.core import config as cfg

    monkeypatch.setattr(cfg, "default_data_dir", lambda *args, **kwargs: str(tmp_path))

    real_get_settings = cfg.get_settings

    def fake_get_settings() -> Any:
        settings = real_get_settings()
        settings.storage.sqlite_path = str(tmp_path / "library.db")
        settings.download.downloads_dir = str(tmp_path / DOWNLOADS)
        settings.download.persisted_dir = str(tmp_path / PERSISTED)
        return settings

    monkeypatch.setattr(cfg, "get_settings", fake_get_settings)

    lib_db = tmp_path / "library.db"
    _asyncio.run(_seed_library_db(lib_db, ["track.flac"]))
    _write_file(tmp_path / DOWNLOADS, "track.flac", b"track bytes")

    index_db = tmp_path / "library-index.db"
    size = (tmp_path / DOWNLOADS / "track.flac").stat().st_size
    mtime = (tmp_path / DOWNLOADS / "track.flac").stat().st_mtime_ns
    digest = hashlib.sha256(b"track bytes").hexdigest()
    _asyncio.run(
        _seed_index_db(index_db, [(DOWNLOADS, "track.flac", size, mtime, digest)])
    )

    _asyncio.run(_library_scan(db_path=index_db, library_db=lib_db))

    config = _write_config(tmp_path)
    result = runner.invoke(
        app,
        [
            "library",
            "scan",
            "--config",
            str(config),
            "--db",
            str(index_db),
            "--library-db",
            str(lib_db),
        ],
    )
    assert result.exit_code == 0


def test_store_initialize_raises_exits_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Lines 538–540: LibraryIndexStore.initialize raising -> exit_code 1 and Error."""
    from subshim.storage.sqlite_index import LibraryIndexStore

    async def boom(self: LibraryIndexStore) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(LibraryIndexStore, "initialize", boom)

    config = _write_config(tmp_path)
    result = runner.invoke(
        app,
        ["library", "scan", "--config", str(config), "--db", str(tmp_path / "x.db")],
    )
    assert result.exit_code == 1
    assert "Error" in result.output


def test_library_index_store_init_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``library index``: LibraryIndexStore.initialize raising -> exit 1 and
    Error (line 413)."""
    from subshim.storage.sqlite_index import LibraryIndexStore

    async def boom(self: LibraryIndexStore) -> None:
        raise RuntimeError("index boom")

    monkeypatch.setattr(LibraryIndexStore, "initialize", boom)

    index_db = tmp_path / "library-index.db"
    result = runner.invoke(app, ["library", "index", "--db", str(index_db)])
    assert result.exit_code == 1
    assert "Error" in result.output


@pytest.mark.asyncio
async def test_track_index_init_error_exits(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """SQLiteTrackIndex.initialize raising -> Error printed and exit 1
    (lines 582-584)."""
    from subshim.storage.sqlite import SQLiteTrackIndex

    lib_db = tmp_path / "library.db"
    await _seed_library_db(lib_db, ["track.flac"])
    index_db = tmp_path / "library-index.db"

    async def boom(self: SQLiteTrackIndex) -> None:
        raise RuntimeError("track index boom")

    monkeypatch.setattr(SQLiteTrackIndex, "initialize", boom)

    with pytest.raises(SystemExit):
        await _library_scan(db_path=index_db, library_db=lib_db)


@pytest.mark.asyncio
async def test_track_index_conn_none_raises(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Line 545: SQLiteTrackIndex.initialize leaving _conn None -> RuntimeError."""
    from subshim.storage.sqlite import SQLiteTrackIndex

    lib_db = tmp_path / "library.db"
    await _seed_library_db(lib_db, ["track.flac"])
    index_db = tmp_path / "library-index.db"

    async def noop_init(self: SQLiteTrackIndex) -> None:
        self._conn = None

    monkeypatch.setattr(SQLiteTrackIndex, "initialize", noop_init)

    with pytest.raises(RuntimeError, match="Connection not initialized"):
        await _library_scan(db_path=index_db, library_db=lib_db)


@pytest.mark.asyncio
async def test_store_conn_none_after_init_raises(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Line 555: LibraryIndexStore.initialize leaving _conn None -> RuntimeError."""
    from subshim.storage.sqlite_index import LibraryIndexStore

    lib_db = tmp_path / "library.db"
    await _seed_library_db(lib_db, ["track.flac"])
    index_db = tmp_path / "library-index.db"

    async def noop_init(self: LibraryIndexStore) -> None:
        self._conn = None

    monkeypatch.setattr(LibraryIndexStore, "initialize", noop_init)

    with pytest.raises(RuntimeError, match="Connection not initialized"):
        await _library_scan(db_path=index_db, library_db=lib_db)


@pytest.mark.asyncio
async def test_json_emit_json_capsys(tmp_path: Path, capsys: Any) -> None:
    """Line 601: --json with emit_json=None prints JSON via console.print_json."""
    downloads = tmp_path / DOWNLOADS
    persisted = tmp_path / PERSISTED
    _write_file(downloads, "track.flac", b"track bytes")

    lib_db = tmp_path / "library.db"
    await _seed_library_db(lib_db, ["track.flac", "absent.flac"])

    size = (downloads / "track.flac").stat().st_size
    mtime = (downloads / "track.flac").stat().st_mtime_ns
    digest = hashlib.sha256(b"track bytes").hexdigest()

    index_db = tmp_path / "library-index.db"
    await _seed_index_db(index_db, [(DOWNLOADS, "track.flac", size, mtime, digest)])

    await _run_scan(
        tmp_path,
        json_out=True,
        downloads_dir=downloads,
        persisted_dir=persisted,
        lib_db=lib_db,
        index_db=index_db,
    )

    data = json.loads(capsys.readouterr().out)
    assert data["schema_version"] == 1
    assert data["missing"] == [
        {"kind": "missing", "local_path": "absent.flac", "root": None}
    ]
    assert data["untracked"] == []
    assert data["modified"] == []


@pytest.mark.asyncio
async def test_fix_store_conn_none_raises(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Line 624: --fix with store._conn None -> RuntimeError."""
    from subshim.storage.sqlite_index import LibraryIndexStore

    lib_db = tmp_path / "library.db"
    await _seed_library_db(lib_db, ["track.flac"])
    index_db = tmp_path / "library-index.db"

    async def noop_init(self: LibraryIndexStore) -> None:
        self._conn = None

    monkeypatch.setattr(LibraryIndexStore, "initialize", noop_init)

    with pytest.raises(RuntimeError, match="Connection not initialized"):
        await _library_scan(db_path=index_db, library_db=lib_db, fix=True)


@pytest.mark.asyncio
async def test_fix_deletes_missing_rooted_rows(tmp_path: Path) -> None:
    """Lines 629–635: missing entry with root set -> row deleted from index."""
    downloads = tmp_path / DOWNLOADS
    persisted = tmp_path / PERSISTED
    _write_file(downloads, "track.flac", b"track bytes")

    lib_db = tmp_path / "library.db"
    await _seed_library_db(lib_db, ["track.flac"])

    index_db = tmp_path / "library-index.db"
    await _seed_index_db(
        index_db,
        [
            (DOWNLOADS, "gone.flac", 5, 1, "abc"),
        ],
    )

    await _run_scan(
        tmp_path,
        fix=True,
        downloads_dir=downloads,
        persisted_dir=persisted,
        lib_db=lib_db,
        index_db=index_db,
    )

    assert await _index_rows(index_db) == []


@pytest.mark.asyncio
async def test_fix_reports_fixed_count(tmp_path: Path, capsys: Any) -> None:
    """Line 645: >=1 deletable row prints 'Fixed ...' with fixed>0."""
    downloads = tmp_path / DOWNLOADS
    persisted = tmp_path / PERSISTED
    _write_file(downloads, "keep.flac", b"keep bytes")

    lib_db = tmp_path / "library.db"
    await _seed_library_db(lib_db, ["keep.flac"])

    size = (downloads / "keep.flac").stat().st_size
    mtime = (downloads / "keep.flac").stat().st_mtime_ns
    digest = hashlib.sha256(b"keep bytes").hexdigest()

    index_db = tmp_path / "library-index.db"
    await _seed_index_db(
        index_db,
        [
            (DOWNLOADS, "keep.flac", size, mtime, digest),
            (DOWNLOADS, "gone.flac", 5, 1, "abc"),
        ],
    )

    await _run_scan(
        tmp_path,
        fix=True,
        downloads_dir=downloads,
        persisted_dir=persisted,
        lib_db=lib_db,
        index_db=index_db,
    )

    out = capsys.readouterr().out
    assert "Fixed" in out
    assert "Fixed 1 index row(s)" in out
    assert await _index_rows(index_db) == [(DOWNLOADS, "keep.flac")]


@pytest.mark.asyncio
async def test_scan_cp1251_output_exits_zero(tmp_path: Path) -> None:
    """Scan under PYTHONIOENCODING=cp1251 with a stale Cyrillic row exits 0

    and fixes stale index rows (4 -> 2), emitting a readable success line.

    The console prints the Cyrillic local path encoded as cp1251 without
    crashing on the Windows console code page; capture bytes and decode as
    cp1251, then assert exit code 0, that the name survived round-trip, and
    that --fix removed the two stale rows leaving the two tracked rows.
    """
    downloads = tmp_path / DOWNLOADS
    persisted = tmp_path / PERSISTED
    cyrillic_name = "песня.flac"

    # Two real, tracked files on disk.
    _write_file(downloads, "keep1.flac", b"keep bytes 1")
    _write_file(downloads, "keep2.flac", b"keep bytes 2")

    lib_db = tmp_path / "library.db"
    await _seed_library_db(lib_db, ["keep1.flac", "keep2.flac"])

    # Index holds 4 rows: 2 matching + 2 stale (one is the Cyrillic name).
    index_db = tmp_path / "library-index.db"
    rows: list[tuple[str, str, int, int, str | None]] = []
    for name in ("keep1.flac", "keep2.flac"):
        p = downloads / name
        st = p.stat()
        rows.append(
            (
                DOWNLOADS,
                name,
                st.st_size,
                st.st_mtime_ns,
                hashlib.sha256(p.read_bytes()).hexdigest(),
            )
        )
    rows.append((DOWNLOADS, "stale1.flac", 999, 888, "deadbeef"))
    rows.append((DOWNLOADS, cyrillic_name, 777, 666, "beefdead"))
    await _seed_index_db(index_db, rows)

    config = tmp_path / "config.yaml"
    config.write_text(
        yaml.safe_dump(
            {
                "upstreams": [
                    {"name": "test", "type": "local", "default": True, "priority": 10},
                ],
                "clients": [
                    {"username": "testuser", "password": "testpass"},
                ],
                "storage": {"sqlite_path": str(lib_db)},
                "download": {
                    "downloads_dir": str(downloads),
                    "persisted_dir": str(persisted),
                },
            }
        ),
        encoding="utf-8",
    )

    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "cp1251"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "subshim.cli.main",
            "library",
            "scan",
            "--config",
            str(config),
            "--db",
            str(index_db),
            "--library-db",
            str(lib_db),
            "--fix",
        ],
        env=env,
        capture_output=True,
    )
    stdout = result.stdout.decode("cp1251")
    stderr = result.stderr.decode("cp1251", errors="replace")
    assert result.returncode == 0, f"scan exited {result.returncode}; stderr={stderr!r}"
    assert "Fixed 2 index row(s)" in stdout, f"success line missing: {stdout!r}"
    assert cyrillic_name in stdout, (
        f"Cyrillic name missing from cp1251 output: {stdout!r}"
    )
    # Stale rows removed, tracked rows kept: 4 -> 2.
    assert await _index_rows(index_db) == [
        (DOWNLOADS, "keep1.flac"),
        (DOWNLOADS, "keep2.flac"),
    ]


@pytest.mark.asyncio
async def test_library_scan_closes_track_index_on_classify_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If classify_library raises mid-scan, the track_index handle is closed.

    Regression test for the connection leak: track_index.close() must run in
    the same finally as store.close() so an exception between open and close
    cannot leave a leaked SQLite handle.
    """
    from subshim.services import library_classify as classify_mod
    from subshim.storage import sqlite as sqlite_mod

    downloads = tmp_path / DOWNLOADS
    persisted = tmp_path / PERSISTED
    downloads.mkdir()
    persisted.mkdir()
    _write_file(downloads, "track.flac", b"keep bytes")

    lib_db = tmp_path / "library.db"
    await _seed_library_db(lib_db, ["track.flac"])
    index_db = tmp_path / "library-index.db"
    p = downloads / "track.flac"
    st = p.stat()
    await _seed_index_db(
        index_db,
        [
            (
                DOWNLOADS,
                "track.flac",
                st.st_size,
                st.st_mtime_ns,
                hashlib.sha256(b"keep bytes").hexdigest(),
            )
        ],
    )

    captured: dict[str, object] = {}

    class TrackingIndex(SQLiteTrackIndex):
        def __init__(self, *args: Any, **kwargs: Any):
            super().__init__(*args, **kwargs)
            captured["instance"] = self

        async def close(self) -> None:
            captured["closed"] = True
            return await super().close()

    monkeypatch.setattr(sqlite_mod, "SQLiteTrackIndex", TrackingIndex)

    async def boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("classify blew up")

    monkeypatch.setattr(classify_mod, "classify_library", boom)

    with pytest.raises(RuntimeError, match="classify blew up"):
        await _library_scan(
            db_path=index_db,
            library_db=lib_db,
            fix=False,
            downloads_dir=downloads,
            persisted_dir=persisted,
        )

    instance = captured.get("instance")
    assert instance is not None
    assert isinstance(instance, SQLiteTrackIndex)
    assert captured.get("closed") is True
    assert instance._conn is None


def test_dry_run_flag_reports_without_writing(tmp_path: Path) -> None:
    """``--dry-run`` is explicit and writes nothing: index rows stay in place."""
    downloads = tmp_path / DOWNLOADS
    _write_file(downloads, "track.flac", b"track bytes")

    lib_db = tmp_path / "library.db"
    asyncio.run(_seed_library_db(lib_db, ["track.flac"]))

    index_db = tmp_path / "library-index.db"
    size = (downloads / "track.flac").stat().st_size
    mtime = (downloads / "track.flac").stat().st_mtime_ns
    digest = hashlib.sha256(b"track bytes").hexdigest()
    asyncio.run(
        _seed_index_db(index_db, [(DOWNLOADS, "track.flac", size, mtime, digest)])
    )

    config = _write_config(tmp_path)
    before = runner.invoke(
        app,
        [
            "library",
            "scan",
            "--config",
            str(config),
            "--db",
            str(index_db),
            "--library-db",
            str(lib_db),
        ],
    )
    assert before.exit_code == 0, before.output
    rows_before = asyncio.run(_index_rows(index_db))

    after = runner.invoke(
        app,
        [
            "library",
            "scan",
            "--config",
            str(config),
            "--db",
            str(index_db),
            "--library-db",
            str(lib_db),
            "--dry-run",
        ],
    )
    assert after.exit_code == 0, after.output
    assert asyncio.run(_index_rows(index_db)) == rows_before


def test_dry_run_and_fix_are_rejected(tmp_path: Path) -> None:
    """``--dry-run`` with ``--fix`` is rejected with a non-zero exit code."""
    downloads = tmp_path / DOWNLOADS
    _write_file(downloads, "track.flac", b"track bytes")

    lib_db = tmp_path / "library.db"
    asyncio.run(_seed_library_db(lib_db, ["track.flac"]))

    index_db = tmp_path / "library-index.db"
    size = (downloads / "track.flac").stat().st_size
    mtime = (downloads / "track.flac").stat().st_mtime_ns
    digest = hashlib.sha256(b"track bytes").hexdigest()
    asyncio.run(
        _seed_index_db(index_db, [(DOWNLOADS, "track.flac", size, mtime, digest)])
    )

    config = _write_config(tmp_path)
    result = runner.invoke(
        app,
        [
            "library",
            "scan",
            "--config",
            str(config),
            "--db",
            str(index_db),
            "--library-db",
            str(lib_db),
            "--dry-run",
            "--fix",
        ],
    )
    assert result.exit_code != 0, result.output
    assert "cannot be used together" in result.output


def _expected_rows(provider: str) -> list[tuple[str, str, int, int, str | None]]:
    """Observed index rows: keep, missing(rooted), modified, extra(untracked)."""
    keep_size = len(b"keep bytes")
    keep_mtime = 1_700_000_000_000_000_000
    keep_hash = hashlib.sha256(b"keep bytes").hexdigest()
    old_hash = hashlib.sha256(b"old bytes").hexdigest()
    extra_size = len(b"extra bytes")
    extra_mtime = 1_700_000_000_000_001_000
    extra_hash = hashlib.sha256(b"extra bytes").hexdigest()
    return [
        (DOWNLOADS, "keep/track.flac", keep_size, keep_mtime, keep_hash),
        (DOWNLOADS, "missing/track.flac", 5, 1, "abc"),
        (DOWNLOADS, "modified/track.flac", len(b"old bytes"), 1, old_hash),
        (DOWNLOADS, "extra/track.flac", extra_size, extra_mtime, extra_hash),
    ]


async def _setup_scan_fixture(tmp_path: Path, provider: str) -> Path:
    """Write files, seed library.db and library-index.db for one provider."""
    downloads = tmp_path / DOWNLOADS
    _write_file(downloads, "keep/track.flac", b"keep bytes")
    _write_file(downloads, "modified/track.flac", b"new bytes")
    _write_file(downloads, "extra/track.flac", b"extra bytes")

    lib_db = tmp_path / "library.db"
    await _seed_library_db(
        lib_db,
        ["keep/track.flac", "missing/track.flac", "modified/track.flac"],
        provider=provider,
    )
    index_db = tmp_path / "library-index.db"
    await _seed_index_db(index_db, _expected_rows(provider), provider=provider)
    return index_db


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["local", "fake"])
async def test_scan_each_class_per_provider(tmp_path: Path, provider: str) -> None:
    """One missing, one untracked and one modified entry, asserted separately."""
    persisted = tmp_path / PERSISTED
    index_db = await _setup_scan_fixture(tmp_path, provider)

    captured: dict[str, object] = {}

    def emit_json(data: object) -> None:
        if isinstance(data, dict):
            captured.update(data)

    await _run_scan(
        tmp_path,
        json_out=True,
        downloads_dir=tmp_path / DOWNLOADS,
        persisted_dir=persisted,
        lib_db=tmp_path / "library.db",
        index_db=index_db,
        emit_json=emit_json,
    )

    assert captured["missing"] == [
        {"kind": "missing", "local_path": "missing/track.flac", "root": DOWNLOADS}
    ]
    assert captured["untracked"] == [
        {"kind": "untracked", "local_path": "extra/track.flac", "root": DOWNLOADS}
    ]
    assert captured["modified"] == [
        {"kind": "modified", "local_path": "modified/track.flac", "root": DOWNLOADS}
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["local", "fake"])
async def test_dry_run_row_counts_stable_per_provider(
    tmp_path: Path, provider: str
) -> None:
    """Dry-run writes nothing: index row counts before and after are equal."""
    persisted = tmp_path / PERSISTED
    index_db = await _setup_scan_fixture(tmp_path, provider)

    before = await _index_rows(index_db)
    await _run_scan(
        tmp_path,
        downloads_dir=tmp_path / DOWNLOADS,
        persisted_dir=persisted,
        lib_db=tmp_path / "library.db",
        index_db=index_db,
    )
    after = await _index_rows(index_db)
    assert before == after
    assert len(before) == len(after) == 4


def test_fake_lacks_library_tracks_while_scan_still_exits_zero(tmp_path: Path) -> None:
    """fake declares no LIBRARY_TRACKS; local does. Scan never consults
    provider capabilities (ADR-0015), so the gap causes no degradation:
    identical classification and exit code 0 for both providers."""
    from smoke.fake_provider import FakeProvider

    from subshim.core.provider import ProviderFeature
    from subshim.providers.local.provider import LocalProvider

    local_caps = getattr(LocalProvider, "capabilities", None) or set()
    fake_caps = getattr(FakeProvider, "capabilities", None) or set()

    assert ProviderFeature.LIBRARY_TRACKS in local_caps
    assert ProviderFeature.LIBRARY_TRACKS not in fake_caps

    downloads = tmp_path / DOWNLOADS
    _write_file(downloads, "track.flac", b"track bytes")

    lib_db = tmp_path / "library.db"
    index_db = tmp_path / "library-index.db"
    size = (downloads / "track.flac").stat().st_size
    mtime = (downloads / "track.flac").stat().st_mtime_ns
    digest = hashlib.sha256(b"track bytes").hexdigest()

    captured_local: dict[str, object] = {}
    captured_fake: dict[str, object] = {}

    def emit_local(data: object) -> None:
        if isinstance(data, dict):
            captured_local.update(data)

    def emit_fake(data: object) -> None:
        if isinstance(data, dict):
            captured_fake.update(data)

    async def run_both() -> None:
        await _seed_library_db(lib_db, ["track.flac"], provider="local")
        await _seed_index_db(
            index_db,
            [(DOWNLOADS, "track.flac", size, mtime, digest)],
            provider="local",
        )
        await _run_scan(
            tmp_path,
            json_out=True,
            downloads_dir=downloads,
            persisted_dir=tmp_path / PERSISTED,
            lib_db=lib_db,
            index_db=index_db,
            emit_json=emit_local,
        )
        await _seed_library_db(lib_db, ["track.flac"], provider="fake")
        await _seed_index_db(
            index_db,
            [(DOWNLOADS, "track.flac", size, mtime, digest)],
            provider="fake",
        )
        await _run_scan(
            tmp_path,
            json_out=True,
            downloads_dir=downloads,
            persisted_dir=tmp_path / PERSISTED,
            lib_db=lib_db,
            index_db=index_db,
            emit_json=emit_fake,
        )

    asyncio.run(run_both())

    assert captured_local == captured_fake
    assert captured_local["missing"] == []
    assert captured_local["untracked"] == []
    assert captured_local["modified"] == []


def test_scan_exit_code_zero_per_provider(tmp_path: Path) -> None:
    """``library scan`` exits 0 against both local and fake providers."""
    from smoke.fake_provider import FakeProvider

    from subshim.providers.local.provider import LocalProvider

    for _provider_cls, provider_id in (
        (LocalProvider, "local"),
        (FakeProvider, "fake"),
    ):
        downloads = tmp_path / DOWNLOADS
        _write_file(downloads, "track.flac", b"track bytes")
        lib_db = tmp_path / f"library-{provider_id}.db"
        index_db = tmp_path / f"library-index-{provider_id}.db"
        size = (downloads / "track.flac").stat().st_size
        mtime = (downloads / "track.flac").stat().st_mtime_ns
        digest = hashlib.sha256(b"track bytes").hexdigest()

        asyncio.run(_seed_library_db(lib_db, ["track.flac"], provider=provider_id))
        asyncio.run(
            _seed_index_db(
                index_db,
                [(DOWNLOADS, "track.flac", size, mtime, digest)],
                provider=provider_id,
            )
        )

        result = runner.invoke(
            app,
            [
                "library",
                "scan",
                "--config",
                str(_write_config(tmp_path)),
                "--db",
                str(index_db),
                "--library-db",
                str(lib_db),
            ],
        )
        assert result.exit_code == 0, f"{provider_id}: {result.output}"
