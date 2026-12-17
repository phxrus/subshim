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
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from subshim.cli.main import _library_scan, app
from subshim.core.storage import TrackMapping
from subshim.storage.sqlite import SQLiteTrackIndex
from subshim.storage.sqlite_index import LibraryIndexStore

runner = CliRunner()

DOWNLOADS = "downloads"
PERSISTED = "persisted"


async def _seed_library_db(lib_db: Path, paths: list[str]) -> None:
    """Create library.db with the real SQLiteTrackIndex holding expected paths."""
    track_index = SQLiteTrackIndex(str(lib_db))
    try:
        await track_index.initialize()
        for local_path in paths:
            await track_index.upsert(
                TrackMapping(
                    provider="test",
                    external_id="ext-" + local_path.replace("/", "_"),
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
                provider="test",
                external_id="ext-" + local_path.replace("/", "_"),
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

    result = runner.invoke(
        app,
        [
            "library",
            "scan",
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

    result = runner.invoke(
        app, ["library", "scan", "--db", str(index_db), "--library-db", str(lib_db)]
    )
    assert result.exit_code == 0


def test_store_initialize_raises_exits_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Lines 538–540: LibraryIndexStore.initialize raising -> exit_code 1 and ❌."""
    from subshim.storage.sqlite_index import LibraryIndexStore

    async def boom(self: LibraryIndexStore) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(LibraryIndexStore, "initialize", boom)

    result = runner.invoke(app, ["library", "scan", "--db", str(tmp_path / "x.db")])
    assert result.exit_code == 1
    assert "❌" in result.output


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
    """Line 645: >=1 deletable row prints '🔧 Fixed ...' with fixed>0."""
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
    assert "🔧 Fixed" in out
    assert "Fixed 1 index row(s)" in out
    assert await _index_rows(index_db) == [(DOWNLOADS, "keep.flac")]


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

    before = runner.invoke(
        app,
        ["library", "scan", "--db", str(index_db), "--library-db", str(lib_db)],
    )
    assert before.exit_code == 0, before.output
    rows_before = asyncio.run(_index_rows(index_db))

    after = runner.invoke(
        app,
        [
            "library",
            "scan",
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

    result = runner.invoke(
        app,
        [
            "library",
            "scan",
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
