"""Tests for `subshim library backup export` (item 228, epic 3.4)."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from subshim.cli.main import (
    LIBRARY_EXPORT_SCHEMA_VERSION,
    _library_backup_export,
    app,
    parse_library_export,
)
from subshim.storage.sqlite_index import LibraryIndexStore

runner = CliRunner()

ROWS = [("downloads", "a/01.flac", "yandex"), ("persisted", "a/02.flac", None)]


async def _seed(db: Path) -> None:
    store = LibraryIndexStore(str(db))
    try:
        await store.initialize()
        for i, (root, local_path, provider) in enumerate(ROWS, start=1):
            await store.upsert_file(
                root=root,
                local_path=local_path,
                file_size=100 + i,
                mtime_ns=1000 + i,
                provider=provider,
                external_id=f"ext-{i}" if provider else None,
                content_hash=f"hash-{i}" if provider else None,
                first_seen_at="2026-01-01T00:00:00Z",
                last_seen_at="2026-01-02T00:00:00Z",
                last_scan_id=1,
            )
    finally:
        await store.close()


def test_cli_export_header_first_and_one_record_per_line(tmp_path: Path) -> None:
    db = tmp_path / "library-index.db"
    asyncio.run(_seed(db))
    out = tmp_path / "out.jsonl"
    result = runner.invoke(
        app, ["library", "backup", "export", "-d", str(db), "-o", str(out)]
    )
    assert result.exit_code == 0, result.output
    lines = out.read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[0]) == {"schema_version": LIBRARY_EXPORT_SCHEMA_VERSION}
    assert len(lines) == 1 + len(ROWS)
    for line in lines[1:]:
        record = json.loads(line)
        assert isinstance(record, dict)
        assert all(not isinstance(value, (dict, list)) for value in record.values())


@pytest.mark.asyncio
async def test_export_matches_store_contents(tmp_path: Path) -> None:
    db = tmp_path / "library-index.db"
    await _seed(db)
    out = tmp_path / "out.jsonl"
    exported = await _library_backup_export(out, db)
    store = LibraryIndexStore(str(db))
    try:
        await store.initialize()
        assert store._conn is not None
        rows = store._conn.execute(
            "SELECT * FROM library_files ORDER BY root, local_path"
        ).fetchall()
        expected = [dict(row) for row in rows]
    finally:
        await store.close()
    assert exported == expected
    assert parse_library_export(out.read_text(encoding="utf-8")) == expected


@pytest.mark.asyncio
async def test_read_back_round_trip(tmp_path: Path) -> None:
    db = tmp_path / "library-index.db"
    await _seed(db)
    out = tmp_path / "backup.jsonl"
    exported = await _library_backup_export(out, db)
    parsed = parse_library_export(out.read_text(encoding="utf-8"))
    assert parsed == exported
    assert [record["local_path"] for record in parsed] == [row[1] for row in ROWS]


@pytest.mark.parametrize(
    "text",
    [
        "",
        '{"schema_version": 0}\n{"root": "downloads"}\n',
        '{"schema_version": 2}\n{"root": "downloads"}\n',
        '{"format": "library"}\n{"root": "downloads"}\n',
        '{"schema_version": 1}\n[1]\n',
    ],
)
def test_unknown_or_older_version_refused(text: str) -> None:
    with pytest.raises(ValueError, match="schema_version|not an object"):
        parse_library_export(text)


def test_export_refuses_index_it_cannot_open(tmp_path: Path) -> None:
    db = tmp_path / "bad.db"
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA user_version = 99")
    conn.close()
    with pytest.raises(SystemExit):
        asyncio.run(_library_backup_export(tmp_path / "o.jsonl", db))
