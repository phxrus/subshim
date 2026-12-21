"""Tests for the `subshim diagnose` command.

Covers: self-check pass (config + testkit importability + conformance command
name + entry points), self-check skip/fail reasons, per-track ordered checks
(fixture DB + local file), skip-never-fails, exit non-zero on fail only, and
clean non-zero errors with no traceback on missing config / unreadable index DB.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from typer.testing import CliRunner

from subshim.cli.main import app

runner = CliRunner()


def _patch_settings(
    monkeypatch: pytest.MonkeyPatch, upstreams: list[Any] | None = None
) -> None:
    import subshim.core.config as cfg_mod

    monkeypatch.setattr(cfg_mod, "load_config", lambda config_path=None: None)
    settings = MagicMock(upstreams=upstreams or [])
    settings.storage = MagicMock(sqlite_path="/data/library.db")
    monkeypatch.setattr(cfg_mod, "get_settings", lambda: settings)


def test_diagnose_self_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    """diagnose (no arg): all self-checks pass, exit 0."""
    _patch_settings(monkeypatch)

    result = runner.invoke(app, ["diagnose"])
    assert result.exit_code == 0
    assert "config" in result.output
    assert "testkit" in result.output
    assert "entry-points" in result.output


def test_diagnose_self_missing_config_clean_non_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """diagnose: missing config -> clean non-zero exit, no traceback."""
    import subshim.core.config as cfg_mod

    monkeypatch.setattr(cfg_mod, "load_config", lambda config_path=None: None)
    monkeypatch.setattr(
        cfg_mod,
        "get_settings",
        lambda: (_ for _ in ()).throw(RuntimeError("Config not loaded")),
    )

    result = runner.invoke(app, ["diagnose"])
    assert result.exit_code != 0
    assert "Traceback" not in result.output


def test_diagnose_track_skip_never_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """diagnose <track_id>: missing fixture DB and local file -> all skips, exit 0."""
    missing_db = tmp_path / "missing.db"
    missing_local = tmp_path / "missing.mp3"

    result = runner.invoke(
        app,
        ["diagnose", "track:1", "--db", str(missing_db), "--local", str(missing_local)],
    )
    assert result.exit_code == 0
    assert "skip" in result.output
    assert "fail" not in result.output


def test_diagnose_track_pass(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """diagnose <track_id>: present fixture DB + local file -> all pass, exit 0."""
    db_path = tmp_path / "library.db"
    local_path = tmp_path / "track.mp3"
    local_path.write_bytes(b"audio")

    import sqlite3

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("CREATE TABLE tracks (external_id TEXT PRIMARY KEY)")
        conn.execute("INSERT INTO tracks (external_id) VALUES ('track:1')")
        conn.commit()
    finally:
        conn.close()

    result = runner.invoke(
        app,
        ["diagnose", "track:1", "--db", str(db_path), "--local", str(local_path)],
    )
    assert result.exit_code == 0
    assert "fixture-db" in result.output
    assert "local-file" in result.output
    assert "db-track" in result.output
    assert "local-file-content" in result.output


def test_diagnose_track_fail_non_zero(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """diagnose <track_id>: corrupt fixture DB -> fail, exit non-zero."""
    db_path = tmp_path / "library.db"
    db_path.write_text("not a sqlite database")
    local_path = tmp_path / "track.mp3"
    local_path.write_bytes(b"audio")

    result = runner.invoke(
        app,
        ["diagnose", "track:1", "--db", str(db_path), "--local", str(local_path)],
    )
    assert result.exit_code != 0
    assert "fail" in result.output


def test_diagnose_track_missing_track_skip(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """diagnose <track_id>: track not in fixture DB -> db-track skip, not fail."""
    db_path = tmp_path / "library.db"
    local_path = tmp_path / "track.mp3"
    local_path.write_bytes(b"audio")

    import sqlite3

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("CREATE TABLE tracks (external_id TEXT PRIMARY KEY)")
        conn.commit()
    finally:
        conn.close()

    result = runner.invoke(
        app,
        ["diagnose", "track:999", "--db", str(db_path), "--local", str(local_path)],
    )
    assert result.exit_code == 0
    assert "skip" in result.output
    assert "fail" not in result.output


def test_diagnose_help_lists_command() -> None:
    """app --help lists the diagnose command."""
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "diagnose" in result.output


def test_self_check_accepts_explicit_config_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """self_check(config_path=...) passes the path to load_config."""
    import subshim.core.config as cfg_mod
    from subshim.services.diagnose_service import self_check

    seen: list[Path | None] = []
    monkeypatch.setattr(
        cfg_mod, "load_config", lambda config_path=None: seen.append(config_path)
    )
    monkeypatch.setattr(cfg_mod, "get_settings", lambda: MagicMock(upstreams=[]))
    config_path = tmp_path / "config.yaml"

    result = self_check(config_path)

    assert seen == [config_path]
    assert result.all_pass is True


def test_self_check_missing_conformance_plugin_is_a_fail_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing pytest/conformance plugin reports a fail check, not a crash."""
    import subshim.core.config as cfg_mod
    from subshim.services.diagnose_service import self_check

    monkeypatch.setattr(cfg_mod, "load_config", lambda config_path=None: None)
    monkeypatch.setattr(cfg_mod, "get_settings", lambda: MagicMock(upstreams=[]))
    monkeypatch.setitem(sys.modules, "subshim.testkit.conformance_plugin", None)

    result = self_check()

    check = next(c for c in result.checks if c.name == "conformance-command")
    assert check.status == "fail"
    assert "subshim.testkit.conformance" in check.detail
    assert result.all_pass is False
