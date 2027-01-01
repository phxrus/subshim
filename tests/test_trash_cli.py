"""Tests for `subshim library trash purge` (roadmap 3.2.4)."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from subshim.cli.main import _library_trash_purge, app

runner = CliRunner()

NOW = datetime.now(UTC).replace(microsecond=0)
DAY_NS = 86_400 * 1_000_000_000
NOW_NS = int(NOW.timestamp()) * 1_000_000_000


@pytest.fixture(autouse=True)
def _console_stdout(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep CLI output on the captured stdout.

    Other suites assign ``console.file`` directly and leave the module-level
    console bound to their buffer; reset it so CLI assertions see CliRunner's
    captured output.
    """
    from subshim.cli.main import console

    monkeypatch.setattr(console, "_file", None)


def _write_aged(path: Path, days_old: float) -> None:
    """Create a trash file with an mtime exactly ``days_old`` days before NOW."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"trashed bytes")
    mtime_ns = NOW_NS - int(days_old * DAY_NS)
    os.utime(path, ns=(mtime_ns, mtime_ns))


def _write_config(tmp_path: Path, *, library_yaml: str = "") -> tuple[Path, Path]:
    downloads = tmp_path / "downloads"
    persisted = tmp_path / "persisted"
    downloads.mkdir(parents=True, exist_ok=True)
    persisted.mkdir(parents=True, exist_ok=True)
    config_data: dict[str, Any] = {
        "upstreams": [
            {"name": "test", "type": "local", "default": True, "priority": 10}
        ],
        "clients": [{"username": "testuser", "password": "testpass"}],
        "download": {
            "downloads_dir": str(downloads),
            "persisted_dir": str(persisted),
        },
    }
    config = tmp_path / "config.yaml"
    config.write_text(yaml.safe_dump(config_data) + library_yaml, encoding="utf-8")
    return config, downloads


def _capture_json(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    import subshim.cli.main as main_module

    captured: dict[str, Any] = {}

    def fake_print_json(data: object) -> None:
        if isinstance(data, dict):
            captured.update(data)

    monkeypatch.setattr(main_module.console, "print_json", fake_print_json)
    return captured


def test_cli_purge_default_is_dry_run_and_json(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Plain `library trash purge --json` is a dry run and deletes nothing."""
    config, downloads = _write_config(tmp_path)
    old = downloads / ".trash" / "old.mp3"
    _write_aged(old, 31)
    captured = _capture_json(monkeypatch)

    result = runner.invoke(
        app,
        ["library", "trash", "purge", "--config", str(config), "--json"],
    )

    assert result.exit_code == 0, result.output
    assert captured["schema_version"] == 1
    assert captured["dry_run"] is True
    assert captured["retention_days"] == 30
    assert [e["path"] for e in captured["purged"]] == ["old.mp3"]
    assert old.exists()


def test_cli_purge_yes_deletes_expired_entries(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`library trash purge --yes` deletes only expired trash entries."""
    config, downloads = _write_config(tmp_path)
    old = downloads / ".trash" / "old.mp3"
    young = downloads / ".trash" / "young.mp3"
    library_file = downloads / "artist" / "track.mp3"
    for path, days in ((old, 31), (young, 5), (library_file, 100)):
        _write_aged(path, days)
    captured = _capture_json(monkeypatch)

    result = runner.invoke(
        app,
        [
            "library",
            "trash",
            "purge",
            "--config",
            str(config),
            "--yes",
            "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    assert captured["dry_run"] is False
    assert [e["path"] for e in captured["purged"]] == ["old.mp3"]
    assert not old.exists()
    assert young.exists()
    assert library_file.exists()


def test_cli_purge_dry_run_and_yes_conflict(tmp_path: Path) -> None:
    """--dry-run with --yes is rejected and leaves the trash in place."""
    config, downloads = _write_config(tmp_path)
    old = downloads / ".trash" / "old.mp3"
    _write_aged(old, 31)

    result = runner.invoke(
        app,
        [
            "library",
            "trash",
            "purge",
            "--config",
            str(config),
            "--dry-run",
            "--yes",
        ],
    )

    assert result.exit_code == 1
    assert "--dry-run and --yes cannot be used together" in result.output
    assert old.exists()


def test_cli_purge_uses_configured_retention(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """library.trash_retention_days from config overrides the 30-day default."""
    config, downloads = _write_config(
        tmp_path, library_yaml="library:\n  trash_retention_days: 7\n"
    )
    old = downloads / ".trash" / "old.mp3"
    young = downloads / ".trash" / "young.mp3"
    for path, days in ((old, 10), (young, 5)):
        _write_aged(path, days)
    captured = _capture_json(monkeypatch)

    result = runner.invoke(
        app,
        [
            "library",
            "trash",
            "purge",
            "--config",
            str(config),
            "--yes",
            "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    assert captured["retention_days"] == 7
    assert [e["path"] for e in captured["purged"]] == ["old.mp3"]
    assert not old.exists()
    assert young.exists()


def test_cli_purge_quality_keep_original_days_overrides_trash_retention(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """quality_upgrade.keep_original_days wins over trash_retention_days."""
    config, downloads = _write_config(
        tmp_path,
        library_yaml=(
            "library:\n"
            "  trash_retention_days: 30\n"
            "  quality_upgrade:\n"
            "    keep_original_days: 7\n"
        ),
    )
    old = downloads / ".trash" / "old.mp3"
    young = downloads / ".trash" / "young.mp3"
    for path, days in ((old, 10), (young, 5)):
        _write_aged(path, days)
    captured = _capture_json(monkeypatch)

    result = runner.invoke(
        app,
        [
            "library",
            "trash",
            "purge",
            "--config",
            str(config),
            "--yes",
            "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    assert captured["retention_days"] == 7
    assert [e["path"] for e in captured["purged"]] == ["old.mp3"]
    assert not old.exists()
    assert young.exists()


def test_cli_purge_table_run_is_dry_run(tmp_path: Path) -> None:
    """Without --json or --yes, the table run reports the dry run."""
    config, downloads = _write_config(tmp_path)
    old = downloads / ".trash" / "old.mp3"
    _write_aged(old, 31)
    young = downloads / ".trash" / "young.mp3"
    _write_aged(young, 5)

    result = runner.invoke(
        app,
        ["library", "trash", "purge", "--config", str(config)],
    )

    assert result.exit_code == 0, result.output
    assert "Dry run: nothing deleted" in result.output
    assert "would purge" in result.output
    assert "kept" in result.output
    assert old.exists()
    assert young.exists()


@pytest.mark.asyncio
async def test_library_trash_purge_emit_json_callback(tmp_path: Path) -> None:
    """The helper hands its payload to emit_json when one is supplied."""
    config, downloads = _write_config(tmp_path)
    old = downloads / ".trash" / "old.mp3"
    _write_aged(old, 31)
    captured: dict[str, object] = {}

    def emit_json(data: object) -> None:
        captured["payload"] = data

    await _library_trash_purge(config, json=True, emit_json=emit_json)

    payload = captured["payload"]
    assert isinstance(payload, dict)
    assert payload["schema_version"] == 1
    assert payload["dry_run"] is True
    assert [e["path"] for e in payload["purged"]] == ["old.mp3"]
