"""Tests for the `library duplicates --by|--json|--db` command.

Reads tracks from the main library ``tracks`` table via ``SQLiteTrackIndex``,
not from ``library-index.db``.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import cast

import pytest_mock
from typer.testing import CliRunner

from subshim.cli.main import app
from subshim.core.storage import TrackMapping
from subshim.storage.sqlite import SQLiteTrackIndex

runner = CliRunner()


async def _seed_track(index: SQLiteTrackIndex, **fields: object) -> None:
    """Upsert one TrackMapping into the index."""
    record = TrackMapping(
        provider="local",
        external_id=str(fields.get("external_id", "n/a")),
        title=str(fields.get("title", "Untitled")),
        artist=str(fields.get("artist", "Unknown")),
        isrc=cast("str | None", fields.get("isrc")),
        content_hash=cast("str | None", fields.get("content_hash")),
        local_path=str(
            fields.get("local_path", f"/music/{fields.get('external_id', 'x')}.mp3")
        ),
        album=None,
        album_artist=None,
        duration_seconds=None,
        track_number=None,
        disc_number=None,
        year=None,
        genre=None,
        artist_genres="",
        explicit=None,
        cover_url=None,
        bitrate=None,
        codec=None,
        downloaded_quality=str(fields.get("downloaded_quality", "unknown")),
        file_size=None,
        downloaded_at=str(fields.get("downloaded_at", "1970-01-01T00:00:00Z")),
        updated_at=None,
    )
    await index.upsert(record)


async def _build_db(tmp_path: Path, tracks: list[dict[str, object]]) -> Path:
    """Create a library.db at tmp_path seeded with tracks."""
    db_path = tmp_path / "library.db"
    index = SQLiteTrackIndex(str(db_path))
    await index.initialize()
    for fields in tracks:
        await _seed_track(index, **fields)
    await index.close()
    return db_path


def _make_db(tmp_path: Path, tracks: list[dict[str, object]]) -> Path:
    """Sync wrapper around _build_db for use in tests."""
    return asyncio.run(_build_db(tmp_path, tracks))


def test_help_lists_duplicates_command() -> None:
    """duplicates: command visible in library --help."""
    result = runner.invoke(app, ["library", "--help"])
    assert result.exit_code == 0
    assert "duplicates" in result.output


def test_duplicates_invalid_by_exits_nonzero(tmp_path: Path) -> None:
    """--by invalid: exit_code 1 with an error message, no traceback."""
    db_path = _make_db(tmp_path, [])
    result = runner.invoke(
        app, ["library", "duplicates", "--by", "fuzzy", "--db", str(db_path)]
    )
    assert result.exit_code == 1, result.output
    assert "invalid" in result.output.lower()
    assert "Traceback" not in result.output


def test_duplicates_hash_groups_on_content_hash(tmp_path: Path) -> None:
    """--by hash: groups tracks sharing a content_hash."""
    db_path = _make_db(
        tmp_path,
        [
            {"external_id": "a", "content_hash": "h1"},
            {"external_id": "b", "content_hash": "h1"},
            {"external_id": "c", "content_hash": "h2"},
        ],
    )
    result = runner.invoke(
        app,
        ["library", "duplicates", "--by", "hash", "--db", str(db_path)],
    )
    assert result.exit_code == 0, result.output
    assert "local:a" in result.output
    assert "local:b" in result.output
    assert "h1" in result.output


def test_duplicates_isrc_groups_on_isrc(tmp_path: Path) -> None:
    """--by isrc: groups tracks sharing an isrc."""
    db_path = _make_db(
        tmp_path,
        [
            {"external_id": "a", "isrc": "ABC123456789"},
            {"external_id": "b", "isrc": "ABC123456789"},
            {"external_id": "c", "isrc": None},
        ],
    )
    result = runner.invoke(
        app,
        ["library", "duplicates", "--by", "isrc", "--db", str(db_path)],
    )
    assert result.exit_code == 0, result.output
    assert "local:a" in result.output
    assert "local:b" in result.output


def test_duplicates_no_duplicates_message(tmp_path: Path) -> None:
    """No duplicates: clean 'No duplicates found' message."""
    db_path = _make_db(
        tmp_path,
        [
            {"external_id": "a", "isrc": "ABC123456789"},
            {"external_id": "b", "isrc": "DEF987654321"},
        ],
    )
    result = runner.invoke(
        app,
        ["library", "duplicates", "--by", "isrc", "--db", str(db_path)],
    )
    assert result.exit_code == 0, result.output
    assert "No duplicates found by isrc." in result.output


def test_duplicates_json_shape_includes_by(tmp_path: Path) -> None:
    """--json: payload has by + groups with members carrying isrc/content_hash."""
    db_path = _make_db(
        tmp_path,
        [
            {"external_id": "a", "isrc": "ABC123456789", "content_hash": "h1"},
            {"external_id": "b", "isrc": "ABC123456789", "content_hash": "h1"},
        ],
    )
    result = runner.invoke(
        app,
        ["library", "duplicates", "--by", "isrc", "--json", "--db", str(db_path)],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["by"] == "isrc"
    assert len(payload["groups"]) == 1
    assert len(payload["groups"][0]["members"]) == 2
    assert payload["groups"][0]["members"][0]["provider"] == "local"


def test_duplicates_table_output(tmp_path: Path) -> None:
    """Default output is a table with provider/title/content hash columns."""
    db_path = _make_db(
        tmp_path,
        [
            {"external_id": "a", "content_hash": "h1"},
            {"external_id": "b", "content_hash": "h1"},
        ],
    )
    result = runner.invoke(
        app,
        ["library", "duplicates", "--by", "hash", "--db", str(db_path)],
    )
    assert result.exit_code == 0, result.output
    assert "local:a" in result.output
    assert "local:b" in result.output
    assert "Duplicates by hash" in result.output


def test_duplicates_missing_db_exits_nonzero(tmp_path: Path) -> None:
    """Missing database: exit_code non-zero with a clean message, no traceback."""
    missing = tmp_path / "does-not-exist.db"
    result = runner.invoke(
        app,
        ["library", "duplicates", "--by", "hash", "--db", str(missing)],
    )
    assert result.exit_code != 0, result.output
    assert "not found" in result.output.lower()
    assert "Traceback" not in result.output


def test_duplicates_two_runs_deterministic(tmp_path: Path) -> None:
    """Two runs on the same DB produce identical output."""
    db_path = _make_db(
        tmp_path,
        [
            {"external_id": "a", "isrc": "ABC123456789", "content_hash": "h1"},
            {"external_id": "b", "isrc": "ABC123456789", "content_hash": "h1"},
        ],
    )
    first = runner.invoke(
        app,
        ["library", "duplicates", "--by", "isrc", "--db", str(db_path)],
    )
    second = runner.invoke(
        app,
        ["library", "duplicates", "--by", "isrc", "--db", str(db_path)],
    )
    assert first.exit_code == 0 and second.exit_code == 0
    assert first.output == second.output


def test_duplicates_initialize_error(tmp_path: Path) -> None:
    """Corrupt database: initialize() raises; exit nonzero, clean message."""
    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"not a sqlite database")
    result = runner.invoke(
        app,
        ["library", "duplicates", "--by", "hash", "--db", str(corrupt)],
    )
    assert result.exit_code != 0, result.output
    assert "Traceback" not in result.output
    assert "Error:" in result.output


def test_duplicates_apply_moves_loser_to_trash(tmp_path: Path) -> None:
    """--apply moves the loser to .trash and prints keep/trash/summary."""
    db_path = _make_db(
        tmp_path,
        [
            {
                "external_id": "keep",
                "title": "Title",
                "artist": "Artist",
                "content_hash": "h1",
                "local_path": "music/keep.mp3",
                "downloaded_quality": "lossless",
                "downloaded_at": "2024-01-01T00:00:00Z",
            },
            {
                "external_id": "drop",
                "title": "Title",
                "artist": "Artist",
                "content_hash": "h1",
                "local_path": "music/drop.mp3",
                "downloaded_quality": "high",
                "downloaded_at": "2024-01-02T00:00:00Z",
            },
        ],
    )
    loser_file = tmp_path / "music" / "drop.mp3"
    loser_file.parent.mkdir(parents=True)
    loser_file.write_bytes(b"x")

    result = runner.invoke(
        app,
        [
            "library",
            "duplicates",
            "--by",
            "hash",
            "--apply",
            "--db",
            str(db_path),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "keep local:keep" in result.output
    assert "trash local:drop ->" in result.output
    assert "Kept: 1, trashed: 1, skipped: 0, failed: 0" in result.output
    assert not loser_file.exists()
    trash_root = tmp_path / ".trash"
    assert any("drop" in p.name for p in trash_root.rglob("*"))


def test_duplicates_count_error(
    tmp_path: Path, mocker: pytest_mock.MockerFixture
) -> None:
    """count() raises: command exits nonzero with clean message."""
    db_path = _make_db(tmp_path, [{"external_id": "a", "content_hash": "h1"}])
    mocker.patch.object(
        SQLiteTrackIndex, "count", side_effect=RuntimeError("disk gone")
    )
    result = runner.invoke(
        app,
        ["library", "duplicates", "--by", "hash", "--db", str(db_path)],
    )
    assert result.exit_code != 0, result.output
    assert "Traceback" not in result.output
    assert "Error:" in result.output


def test_duplicates_search_error(
    tmp_path: Path, mocker: pytest_mock.MockerFixture
) -> None:
    """search() raises: command exits nonzero with clean message."""
    db_path = _make_db(tmp_path, [{"external_id": "a", "content_hash": "h1"}])
    mocker.patch.object(
        SQLiteTrackIndex, "search", side_effect=RuntimeError("disk gone")
    )
    result = runner.invoke(
        app,
        ["library", "duplicates", "--by", "hash", "--db", str(db_path)],
    )
    assert result.exit_code != 0, result.output
    assert "Traceback" not in result.output
    assert "Error:" in result.output
