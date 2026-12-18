"""Tests for `subshim library backup restore` (item 229, epic 3.4).

Default (no flag): add-only into the library index — tracks absent from the
index are added; tracks that already exist are reported as conflicts and are
NOT modified. With --overwrite, existing entries are replaced by the restore
content. Nothing in the default path deletes or modifies existing data.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import TypedDict

import pytest
from typer.testing import CliRunner

from subshim.cli.main import (
    LIBRARY_EXPORT_SCHEMA_VERSION,
    app,
    parse_library_export,
)
from subshim.storage.sqlite_index import LibraryIndexStore

runner = CliRunner()

FIELDS = (
    "root local_path provider external_id file_size mtime_ns "
    "content_hash first_seen_at last_seen_at last_scan_id"
).split()


class _RestoreRow(TypedDict):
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


def _record(
    root: str = "downloads",
    local_path: str = "a/01.flac",
    provider: str | None = "yandex",
    external_id: str | None = "ext-1",
    file_size: int = 100,
    mtime_ns: int = 1000,
    content_hash: str | None = "hash-1",
    first_seen_at: str = "2026-01-01T00:00:00Z",
    last_seen_at: str = "2026-01-02T00:00:00Z",
    last_scan_id: int = 1,
) -> _RestoreRow:
    return {
        "root": root,
        "local_path": local_path,
        "provider": provider,
        "external_id": external_id,
        "file_size": file_size,
        "mtime_ns": mtime_ns,
        "content_hash": content_hash,
        "first_seen_at": first_seen_at,
        "last_seen_at": last_seen_at,
        "last_scan_id": last_scan_id,
    }


def _write_jsonl(path: Path, records: list[_RestoreRow]) -> None:
    lines = [json.dumps({"schema_version": LIBRARY_EXPORT_SCHEMA_VERSION})]
    lines.extend(json.dumps(record, ensure_ascii=False) for record in records)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


async def _seed(db: Path, rows: list[_RestoreRow]) -> None:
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


def test_restore_adds_only_new_entries(tmp_path: Path) -> None:
    db = tmp_path / "library-index.db"
    existing: list[_RestoreRow] = [
        {
            "root": "downloads",
            "local_path": "a/01.flac",
            "file_size": 100,
            "mtime_ns": 1000,
            "provider": "yandex",
            "external_id": "ext-1",
            "content_hash": "hash-1",
            "first_seen_at": "2026-01-01T00:00:00Z",
            "last_seen_at": "2026-01-02T00:00:00Z",
            "last_scan_id": 1,
        },
    ]
    asyncio.run(_seed(db, existing))

    out = tmp_path / "restore.jsonl"
    _write_jsonl(
        out,
        [
            _record(local_path="a/01.flac"),  # already exists -> conflict
            _record(local_path="b/02.flac", external_id="ext-2", file_size=200),
            _record(local_path="c/03.flac", file_size=300),
        ],
    )

    result = runner.invoke(
        app,
        ["library", "backup", "restore", "-i", str(out), "-d", str(db)],
    )
    assert result.exit_code == 0, result.output
    assert "Conflict:" in result.output
    assert "b/02.flac" not in result.output.split("Conflict:")[0]

    rows = asyncio.run(_rows(db))
    paths = {(row["root"], row["local_path"]) for row in rows}
    assert ("downloads", "a/01.flac") in paths
    assert ("downloads", "b/02.flac") in paths
    assert ("downloads", "c/03.flac") in paths
    # a/01.flac untouched: original values still present
    row_a = next(row for row in rows if row["local_path"] == "a/01.flac")
    assert row_a["file_size"] == 100
    assert row_a["content_hash"] == "hash-1"


def test_restore_overwrite_replaces_existing(tmp_path: Path) -> None:
    db = tmp_path / "library-index.db"
    existing: list[_RestoreRow] = [
        {
            "root": "downloads",
            "local_path": "a/01.flac",
            "file_size": 100,
            "mtime_ns": 1000,
            "provider": "yandex",
            "external_id": "ext-1",
            "content_hash": "hash-1",
            "first_seen_at": "2026-01-01T00:00:00Z",
            "last_seen_at": "2026-01-02T00:00:00Z",
            "last_scan_id": 1,
        },
    ]
    asyncio.run(_seed(db, existing))

    out = tmp_path / "restore.jsonl"
    _write_jsonl(
        out,
        [
            _record(
                local_path="a/01.flac",
                file_size=999,
                content_hash="new-hash",
                external_id="ext-overwritten",
            )
        ],
    )

    result = runner.invoke(
        app,
        [
            "library",
            "backup",
            "restore",
            "-i",
            str(out),
            "-d",
            str(db),
            "--overwrite",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "Conflicts" not in result.output

    rows = asyncio.run(_rows(db))
    row_a = next(row for row in rows if row["local_path"] == "a/01.flac")
    assert row_a["file_size"] == 999
    assert row_a["content_hash"] == "new-hash"
    assert row_a["external_id"] == "ext-overwritten"


def test_restore_conflict_report_and_exit_code(tmp_path: Path) -> None:
    db = tmp_path / "library-index.db"
    asyncio.run(
        _seed(
            db,
            [
                {
                    "root": "downloads",
                    "local_path": "a/01.flac",
                    "file_size": 100,
                    "mtime_ns": 1000,
                    "provider": "yandex",
                    "external_id": "ext-1",
                    "content_hash": "hash-1",
                    "first_seen_at": "2026-01-01T00:00:00Z",
                    "last_seen_at": "2026-01-02T00:00:00Z",
                    "last_scan_id": 1,
                },
            ],
        )
    )

    out = tmp_path / "restore.jsonl"
    _write_jsonl(out, [_record(local_path="a/01.flac")])

    result = runner.invoke(
        app,
        ["library", "backup", "restore", "-i", str(out), "-d", str(db)],
    )
    assert result.exit_code == 0, result.output
    assert "Conflict:" in result.output
    assert "a/01.flac" in result.output


def test_restore_refuses_unsupported_jsonl_version(tmp_path: Path) -> None:
    db = tmp_path / "library-index.db"
    out = tmp_path / "restore.jsonl"
    out.write_text(
        json.dumps({"schema_version": 99}) + "\n",
        encoding="utf-8",
    )

    result = runner.invoke(
        app,
        ["library", "backup", "restore", "-i", str(out), "-d", str(db)],
    )
    assert result.exit_code == 1, result.output
    assert "Unsupported library export schema_version" in result.output


def test_parse_library_restore_reuses_export_validation() -> None:
    bad = '{"schema_version": 2}\n{"root": "downloads"}\n'
    with pytest.raises(ValueError, match="Unsupported library export schema_version"):
        parse_library_export(bad)

    good = (
        json.dumps({"schema_version": LIBRARY_EXPORT_SCHEMA_VERSION})
        + "\n"
        + json.dumps(_record())
        + "\n"
    )
    parsed = parse_library_export(good)
    assert len(parsed) == 1
    assert parsed[0]["root"] == "downloads"


def test_restore_missing_input_file_fails(tmp_path: Path) -> None:
    db = tmp_path / "library-index.db"
    missing = tmp_path / "does-not-exist.jsonl"
    result = runner.invoke(
        app,
        ["library", "backup", "restore", "-i", str(missing), "-d", str(db)],
    )
    assert result.exit_code == 1, result.output
