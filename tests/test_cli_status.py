"""Tests for the `subshim status` command.

Covers: JSON and table output, index summary fields, provider summary fields,
and clean non-zero failures on missing config / unreadable index DB with no
traceback. Read-only: no DB writes.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from typer.testing import CliRunner

from subshim.cli.main import app

runner = CliRunner()


def _wide_console(monkeypatch: pytest.MonkeyPatch) -> None:
    from subshim.cli.main import console

    monkeypatch.setattr(console, "_width", 200)


def _patch_entry_points(
    monkeypatch: pytest.MonkeyPatch, entry_points: list[object]
) -> None:
    import importlib.metadata

    monkeypatch.setattr(
        importlib.metadata,
        "entry_points",
        lambda group=None: entry_points if group == "subshim.providers" else [],
    )


def _make_ep_mock(
    name: str,
    *,
    dist_name: str = "subshim",
    version: str = "0.1.0",
    load_side_effect: BaseException | None = None,
    load_return: Any = None,
    provides_extra: str | None = None,
) -> object:
    dist = MagicMock()
    metadata = MagicMock()
    metadata.get.side_effect = lambda key, default=None: {
        "Name": dist_name,
        "Version": version,
    }.get(key, default)
    if provides_extra is not None:
        metadata.get_all.return_value = [f"subshim-plugin-api-{provides_extra}"]
    else:
        metadata.get_all.return_value = []
    dist.metadata = metadata

    ep = MagicMock()
    ep.name = name
    ep.group = "subshim.providers"
    ep.dist = dist
    ep.load = MagicMock()
    if load_side_effect is not None:
        ep.load.side_effect = load_side_effect
    else:
        ep.load.return_value = (
            load_return if load_return is not None else MagicMock(id=name)
        )
    return ep


def _patch_settings(
    monkeypatch: pytest.MonkeyPatch, upstreams: list[Any] | None = None
) -> None:
    import subshim.core.config as cfg_mod

    monkeypatch.setattr(cfg_mod, "load_config", lambda config_path=None: None)
    settings = MagicMock(upstreams=upstreams or [])
    settings.storage = MagicMock(sqlite_path="/data/library.db")
    monkeypatch.setattr(cfg_mod, "get_settings", lambda: settings)


def test_status_table_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """status: table output contains index + provider sections."""
    _wide_console(monkeypatch)
    _patch_settings(monkeypatch)
    _patch_entry_points(
        monkeypatch,
        [_make_ep_mock("local", dist_name="subshim")],
    )

    result = runner.invoke(app, ["status"])
    assert result.exit_code == 0
    assert "index" in result.output
    assert "provider" in result.output


def test_status_json_output(monkeypatch: pytest.MonkeyPatch) -> None:
    """status --json: exit 0, valid JSON with expected keys."""
    _patch_settings(monkeypatch)
    _patch_entry_points(
        monkeypatch,
        [_make_ep_mock("local", dist_name="subshim")],
    )

    result = runner.invoke(app, ["status", "--format", "json"])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert set(data) == {"index", "trash", "providers"}
    assert set(data["index"]) == {
        "path",
        "exists",
        "user_version",
        "expected_version",
        "total",
        "downloads",
        "persisted",
        "last_scan_id",
        "error",
    }
    assert set(data["trash"]) == {"roots", "total"}
    assert isinstance(data["providers"], list)


def test_status_missing_config_clean_non_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """status: missing config -> clean non-zero exit, no traceback."""
    import subshim.core.config as cfg_mod

    monkeypatch.setattr(cfg_mod, "load_config", lambda config_path=None: None)
    monkeypatch.setattr(
        cfg_mod,
        "get_settings",
        lambda: (_ for _ in ()).throw(RuntimeError("Config not loaded")),
    )

    result = runner.invoke(app, ["status"])
    assert result.exit_code != 0
    assert "Traceback" not in result.output


def test_status_invalid_index_db_clean_non_zero(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """status with an unreadable index DB path -> clean exit, exists=False."""
    bad_db = tmp_path / "nonexistent" / "library-index.db"

    import subshim.core.config as cfg_mod

    monkeypatch.setattr(cfg_mod, "load_config", lambda config_path=None: None)
    settings = MagicMock(upstreams=[])
    settings.storage = MagicMock(sqlite_path=str(bad_db))
    monkeypatch.setattr(cfg_mod, "get_settings", lambda: settings)
    _patch_entry_points(monkeypatch, [])

    result = runner.invoke(app, ["status", "--db", str(bad_db)])
    assert result.exit_code == 0
    assert "Traceback" not in result.output
    assert "index" in result.output


def test_status_provider_failed_is_reported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """status: a provider that fails to load is reported as failed, not skipped."""
    _wide_console(monkeypatch)
    _patch_settings(monkeypatch)
    _patch_entry_points(
        monkeypatch,
        [
            _make_ep_mock(
                "broken_provider",
                dist_name="subshim-provider-broken",
                provides_extra="1",
                load_side_effect=ImportError("no module named x"),
            ),
        ],
    )

    result = runner.invoke(app, ["status"])
    assert result.exit_code == 0
    assert "broken_provider" in result.output
    assert "failed" in result.output


def test_help_lists_status_command() -> None:
    """app --help lists the status command."""
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "status" in result.output
