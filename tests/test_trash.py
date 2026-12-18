"""Tests for trash retention and `subshim library trash purge` (roadmap 3.2.4)."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError
from typer.testing import CliRunner

from subshim.cli.main import _library_trash_purge, app
from subshim.core.config import LibraryConfig
from subshim.services.trash import purge_trash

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


def _write_config(tmp_path: Path, *, library_yaml: str = "") -> tuple[Path, Path, Path]:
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
    return config, downloads, persisted


@pytest.mark.asyncio
async def test_purge_retention_boundary_30_days(tmp_path: Path) -> None:
    """Less than 30 days old is kept; exactly 30 days is kept; older is purged."""
    downloads = tmp_path / "downloads"
    _write_aged(downloads / ".trash" / "fresh.mp3", 29)
    _write_aged(downloads / ".trash" / "boundary.mp3", 30)
    _write_aged(downloads / ".trash" / "old.mp3", 31)

    result = await purge_trash({"downloads": downloads}, 30, now=NOW)

    assert [e.path for e in result.purged] == ["old.mp3"]
    assert [e.path for e in result.kept] == ["boundary.mp3", "fresh.mp3"]
    assert not (downloads / ".trash" / "old.mp3").exists()
    assert (downloads / ".trash" / "boundary.mp3").exists()
    assert (downloads / ".trash" / "fresh.mp3").exists()


@pytest.mark.asyncio
async def test_purge_deletes_only_trash_files(tmp_path: Path) -> None:
    """Files outside a root's .trash/ are never touched, in both roots."""
    downloads = tmp_path / "downloads"
    persisted = tmp_path / "persisted"
    _write_aged(downloads / "artist" / "track.mp3", 100)
    _write_aged(downloads / "other" / "old.mp3", 100)
    _write_aged(downloads / ".trash" / "artist" / "old.mp3", 31)
    _write_aged(downloads / ".trash" / "young.mp3", 5)
    _write_aged(persisted / "kept.mp3", 100)
    _write_aged(persisted / ".trash" / "old.flac", 31)

    result = await purge_trash(
        {"downloads": downloads, "persisted": persisted}, 30, now=NOW
    )

    assert [(e.root, e.path) for e in result.purged] == [
        ("downloads", "artist/old.mp3"),
        ("persisted", "old.flac"),
    ]
    assert [(e.root, e.path) for e in result.kept] == [("downloads", "young.mp3")]
    assert not (downloads / ".trash" / "artist" / "old.mp3").exists()
    assert not (downloads / ".trash" / "artist").exists()
    assert not (persisted / ".trash" / "old.flac").exists()
    assert (downloads / "artist" / "track.mp3").exists()
    assert (downloads / "other" / "old.mp3").exists()
    assert (persisted / "kept.mp3").exists()


@pytest.mark.asyncio
async def test_purge_dry_run_touches_nothing(tmp_path: Path) -> None:
    """dry_run reports expired entries but leaves every file in place."""
    downloads = tmp_path / "downloads"
    old = downloads / ".trash" / "old.mp3"
    _write_aged(old, 31)

    result = await purge_trash({"downloads": downloads}, 30, dry_run=True, now=NOW)

    assert result.dry_run is True
    assert [e.path for e in result.purged] == ["old.mp3"]
    assert result.kept == ()
    assert old.exists()


@pytest.mark.asyncio
async def test_purge_retention_zero_keeps_forever(tmp_path: Path) -> None:
    """retention_days=0 disables deletion: even a very old entry is kept."""
    downloads = tmp_path / "downloads"
    old = downloads / ".trash" / "ancient.mp3"
    _write_aged(old, 500)

    result = await purge_trash({"downloads": downloads}, 0, dry_run=False, now=NOW)

    assert result.purged == ()
    assert [e.path for e in result.kept] == ["ancient.mp3"]
    assert old.exists()


@pytest.mark.asyncio
async def test_purge_missing_trash_dir_is_noop(tmp_path: Path) -> None:
    """A root without .trash/ is skipped and no trash dir is created."""
    downloads = tmp_path / "downloads"
    downloads.mkdir()

    result = await purge_trash({"downloads": downloads}, 30, now=NOW)

    assert result.purged == ()
    assert result.kept == ()
    assert not (downloads / ".trash").exists()


@pytest.mark.asyncio
async def test_purge_rejects_negative_retention(tmp_path: Path) -> None:
    """A negative retention is rejected by the service itself."""
    with pytest.raises(ValueError, match="retention_days must be non-negative"):
        await purge_trash({"downloads": tmp_path}, -1, now=NOW)


@pytest.mark.asyncio
async def test_purge_skips_entry_whose_stat_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A trashed file that cannot be stat'ed is skipped, not fatal."""
    downloads = tmp_path / "downloads"
    bad = downloads / ".trash" / "bad.mp3"
    _write_aged(bad, 31)
    orig_lstat = Path.lstat

    def failing_lstat(self: Path, *args: Any, **kwargs: Any) -> os.stat_result:
        if self == bad:
            raise OSError("stat failed")
        return orig_lstat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", failing_lstat)

    result = await purge_trash({"downloads": downloads}, 30, dry_run=False, now=NOW)

    assert result.purged == ()
    assert result.kept == ()
    assert bad.exists()


@pytest.mark.asyncio
async def test_purge_keeps_entry_when_delete_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A file that cannot be unlinked stays in the trash and is reported kept."""
    downloads = tmp_path / "downloads"
    old = downloads / ".trash" / "old.mp3"
    _write_aged(old, 31)
    orig_unlink = Path.unlink

    def failing_unlink(self: Path, *args: Any, **kwargs: Any) -> None:
        if self == old:
            raise OSError("unlink denied")
        orig_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", failing_unlink)

    result = await purge_trash({"downloads": downloads}, 30, dry_run=False, now=NOW)

    assert result.purged == ()
    assert [e.path for e in result.kept] == ["old.mp3"]
    assert old.exists()


@pytest.mark.asyncio
async def test_purge_survives_prune_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An empty trash subdir that cannot be removed does not fail the sweep."""
    downloads = tmp_path / "downloads"
    old = downloads / ".trash" / "artist" / "old.mp3"
    _write_aged(old, 31)

    def failing_rmdir(self: Path, *args: Any, **kwargs: Any) -> None:
        raise OSError("rmdir denied")

    monkeypatch.setattr(Path, "rmdir", failing_rmdir)

    result = await purge_trash({"downloads": downloads}, 30, dry_run=False, now=NOW)

    assert [e.path for e in result.purged] == ["artist/old.mp3"]
    assert not old.exists()
    assert (downloads / ".trash" / "artist").exists()


def test_config_trash_retention_defaults_to_30_days() -> None:
    """Absent library.trash_retention_days means the 30-day default."""
    assert LibraryConfig().trash_retention_days == 30
    assert LibraryConfig(trash_retention_days=0).trash_retention_days == 0
    assert LibraryConfig(trash_retention_days=7).trash_retention_days == 7


def test_config_trash_retention_rejects_negative() -> None:
    """A negative retention fails validation and names the key."""
    with pytest.raises(ValidationError, match="library.trash_retention_days"):
        LibraryConfig(trash_retention_days=-1)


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
    config, downloads, _persisted = _write_config(tmp_path)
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
    config, downloads, _persisted = _write_config(tmp_path)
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


def test_cli_purge_dry_run_and_yes_conflict(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """--dry-run with --yes is rejected and leaves the trash in place."""
    config, downloads, _persisted = _write_config(tmp_path)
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
    config, downloads, _persisted = _write_config(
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


def test_cli_purge_table_run_is_dry_run(tmp_path: Path) -> None:
    """Without --json or --yes, the table run reports the dry run."""
    config, downloads, _persisted = _write_config(tmp_path)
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
    config, downloads, _persisted = _write_config(tmp_path)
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
