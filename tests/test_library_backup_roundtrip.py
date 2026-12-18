"""Round-trip test for library backup export -> drop index -> restore (item 230).

Exports a seeded library index, drops and recreates the library_files table
(empty index), restores the export, and asserts that row counts and per-row
stable-hash digests match exactly before and after.
"""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from typing import TypedDict

from typer.testing import CliRunner

from subshim.cli.main import (
    _LIBRARY_EXPORT_FIELDS,
    app,
    parse_library_export,
)
from subshim.storage.sqlite_index import LibraryIndexStore

runner = CliRunner()

FIELDS = tuple(_LIBRARY_EXPORT_FIELDS)


class _Row(TypedDict):
    root: str
    local_path: str
    provider: str | None
    external_id: str | None
    file_size: int
    mtime_ns: int
    content_hash: str | None
    first_seen_at: str
    last_seen_at: str
    last_scan_id: int


ROWS: list[_Row] = [
    {
        "root": "downloads",
        "local_path": "music/01.flac",
        "provider": "yandex",
        "external_id": "ext-101",
        "file_size": 42_123_456,
        "mtime_ns": 1_700_000_000_000_000_000,
        "content_hash": "sha256:aaa...101",
        "first_seen_at": "2026-01-05T08:30:00Z",
        "last_seen_at": "2026-01-05T09:00:00Z",
        "last_scan_id": 7,
    },
    {
        "root": "persisted",
        "local_path": "albums/02.mp3",
        "provider": None,
        "external_id": None,
        "file_size": 10_485_760,
        "mtime_ns": 1_701_000_000_000_000_000,
        "content_hash": None,
        "first_seen_at": "2026-02-01T00:00:00Z",
        "last_seen_at": "2026-02-01T00:00:00Z",
        "last_scan_id": 3,
    },
    {
        "root": "downloads",
        "local_path": "podcasts/03.opus",
        "provider": "yandex",
        "external_id": "ext-103",
        "file_size": 5_242_880,
        "mtime_ns": 1_702_000_000_000_000_000,
        "content_hash": "sha256:bbb...103",
        "first_seen_at": "2026-03-10T12:00:00Z",
        "last_seen_at": "2026-03-10T12:30:00Z",
        "last_scan_id": 11,
    },
    {
        "root": "persisted",
        "local_path": "archives/04.flac",
        "provider": None,
        "external_id": None,
        "file_size": 31_457_280,
        "mtime_ns": 1_703_000_000_000_000_000,
        "content_hash": None,
        "first_seen_at": "2026-04-12T05:15:00Z",
        "last_seen_at": "2026-04-12T06:15:00Z",
        "last_scan_id": 13,
    },
]


def _row_hash(row: dict[str, object]) -> str:
    """Stable per-row digest over all export columns in field order."""
    payload = "|".join(str(row[field]) for field in FIELDS)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


async def _seed(db: Path, rows: list[_Row]) -> None:
    store = LibraryIndexStore(str(db))
    try:
        await store.initialize()
        for row in rows:
            await store.upsert_file(**row)
    finally:
        await store.close()


async def _rows(db: Path) -> list[dict[str, object]]:
    store = LibraryIndexStore(str(db))
    try:
        await store.initialize()
        conn = store._conn
        assert conn is not None
        fetched = conn.execute(
            "SELECT * FROM library_files ORDER BY root, local_path"
        ).fetchall()
    finally:
        await store.close()
    return [dict(row) for row in fetched]


async def _drop_and_recreate_table(db: Path) -> None:
    """Drop library_files and recreate it with the same schema (empty index)."""
    store = LibraryIndexStore(str(db))
    try:
        await store.initialize()
        conn = store._conn
        assert conn is not None
        conn.execute("DROP TABLE IF EXISTS library_files")
        await store._create_tables()
        conn.commit()
    finally:
        await store.close()


def _export(db: Path, output: Path) -> None:
    result = runner.invoke(
        app, ["library", "backup", "export", "-d", str(db), "-o", str(output)]
    )
    assert result.exit_code == 0, result.output


def _restore(db: Path, input_path: Path, *, overwrite: bool = False) -> None:
    args = ["library", "backup", "restore", "-i", str(input_path), "-d", str(db)]
    if overwrite:
        args.append("--overwrite")
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output


def test_backup_roundtrip_matches_counts_and_row_hashes(tmp_path: Path) -> None:
    db = tmp_path / "library-index.db"
    asyncio.run(_seed(db, ROWS))

    before = asyncio.run(_rows(db))
    assert len(before) == len(ROWS)
    before_hashes = {_row_hash(row) for row in before}

    export_path = tmp_path / "backup.jsonl"
    _export(db, export_path)

    # The export round-trips through the parser and preserves every row hash.
    parsed = parse_library_export(export_path.read_text(encoding="utf-8"))
    assert len(parsed) == len(ROWS)
    assert {_row_hash(record) for record in parsed} == before_hashes

    # Drop and recreate the library_files table (empty index).
    asyncio.run(_drop_and_recreate_table(db))
    assert asyncio.run(_rows(db)) == []

    # Restore into the empty index (add-only default).
    _restore(db, export_path)

    after = asyncio.run(_rows(db))
    assert len(after) == len(ROWS)
    assert {_row_hash(row) for row in after} == before_hashes

    # Per-row exact match: every before row has an identical after row.
    before_by_key = {(row["root"], row["local_path"]): row for row in before}
    after_by_key = {(row["root"], row["local_path"]): row for row in after}
    assert before_by_key.keys() == after_by_key.keys()
    for key in before_by_key:
        assert before_by_key[key] == after_by_key[key]
