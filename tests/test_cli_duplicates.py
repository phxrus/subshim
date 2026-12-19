"""Tests for the `library duplicates --by|--json|--db` command."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from typer.testing import CliRunner

from subshim.cli.main import app

runner = CliRunner()


class _Store:
    """In-memory stand-in for LibraryIndexStore exposing initialize/_conn/close."""

    def __init__(self, rows: list[dict] | None = None) -> None:
        self.rows = rows or []
        self.initialized = False
        self.closed = False

    async def initialize(self) -> None:
        self.initialized = True

    @property
    def _conn(self) -> MagicMock:
        conn = MagicMock()
        conn.execute.return_value.fetchall.return_value = self.rows
        return conn

    async def close(self) -> None:
        self.closed = True


class _BadStore:
    """Stand-in whose initialize() raises sqlite3.Error."""

    async def initialize(self) -> None:
        msg = "database disk image is malformed"
        raise sqlite3.Error(msg)

    async def close(self) -> None:
        pass


def _invoke(monkeypatch: pytest.MonkeyPatch, args: list[str], store: object) -> object:
    import subshim.storage.sqlite_index as si_mod

    monkeypatch.setattr(si_mod, "LibraryIndexStore", lambda path: store)
    return runner.invoke(app, ["library", "duplicates", *args])


def test_help_lists_duplicates_command() -> None:
    """duplicates: command visible in library --help."""
    result = runner.invoke(app, ["library", "--help"])
    assert result.exit_code == 0
    assert "duplicates" in result.output


def test_duplicates_invalid_by_exits_nonzero() -> None:
    """--by invalid: exit_code 1 with an error message."""
    result = runner.invoke(app, ["library", "duplicates", "--by", "fuzzy"])
    assert result.exit_code == 1
    assert "invalid" in result.output.lower()


def test_duplicates_hash_groups_on_content_hash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """--by hash: groups tracks sharing a content_hash."""
    store = _Store(
        [
            {
                "local_path": "/a.mp3",
                "provider": "local",
                "external_id": "a",
                "content_hash": "h1",
            },
            {
                "local_path": "/b.mp3",
                "provider": "local",
                "external_id": "b",
                "content_hash": "h1",
            },
            {
                "local_path": "/c.mp3",
                "provider": "local",
                "external_id": "c",
                "content_hash": "h2",
            },
        ]
    )
    result = _invoke(monkeypatch, ["--by", "hash"], store)
    assert result.exit_code == 0, result.output
    assert "local:a" in result.output
    assert "local:b" in result.output
    assert "h1" in result.output


def test_duplicates_isrc_reports_none_from_index(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """--by isrc: index persists no isrc, so no duplicates found."""
    store = _Store(
        [
            {
                "local_path": "/a.mp3",
                "provider": "local",
                "external_id": "a",
                "content_hash": "h1",
            },
            {
                "local_path": "/b.mp3",
                "provider": "local",
                "external_id": "b",
                "content_hash": "h1",
            },
        ]
    )
    result = _invoke(monkeypatch, ["--by", "isrc"], store)
    assert result.exit_code == 0, result.output
    assert "No duplicates found by isrc." in result.output


def test_duplicates_json_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    """--json: payload has by + groups with members."""
    store = _Store(
        [
            {
                "local_path": "/a.mp3",
                "provider": "local",
                "external_id": "a",
                "content_hash": "h1",
            },
            {
                "local_path": "/b.mp3",
                "provider": "local",
                "external_id": "b",
                "content_hash": "h1",
            },
        ]
    )
    result = _invoke(monkeypatch, ["--by", "hash", "--json"], store)
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["by"] == "hash"
    assert len(payload["groups"]) == 1
    assert len(payload["groups"][0]["members"]) == 2


def test_duplicates_corrupt_db_exits_nonzero(monkeypatch: pytest.MonkeyPatch) -> None:
    """corrupt/unreadable DB: exit_code non-zero with an error message."""
    store = _BadStore()
    result = _invoke(monkeypatch, ["--by", "hash"], store)
    assert result.exit_code != 0
    assert "malformed" in result.output
