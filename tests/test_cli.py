"""Tests for cli/main.py — CLI argument parsing and branches (no live server)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from subshim import __version__
from subshim.cli.main import app

runner = CliRunner()


def test_version_prints_project_version() -> None:
    """version: exit_code 0 and output contains the project version number."""
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert __version__ in result.output
    assert "Subshim" in result.output


def test_help_lists_commands() -> None:
    """app --help: exit_code 0, output contains "subshim" and command names."""
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "subshim" in result.output
    assert "serve" in result.output
    assert "migrate-mappings" in result.output
    assert "version" in result.output


def test_serve_missing_config_fails(tmp_path: Path) -> None:
    """serve: missing --config -> typer exits with code 2 (exists=True)."""
    os.environ.pop("SUBSHIM_SERVER_HOST", None)
    os.environ.pop("SUBSHIM_SERVER_PORT", None)
    os.environ.pop("SUBSHIM_CONFIG_FILE", None)

    result = runner.invoke(
        app, ["serve", "--config", str(tmp_path / "nonexistent.yaml")]
    )
    assert result.exit_code == 2


def test_serve_invalid_config_fails(tmp_path: Path) -> None:
    """serve: invalid YAML config -> non-zero exit, server not started."""
    os.environ.pop("SUBSHIM_SERVER_HOST", None)
    os.environ.pop("SUBSHIM_SERVER_PORT", None)
    os.environ.pop("SUBSHIM_CONFIG_FILE", None)

    bad_config = tmp_path / "bad.yaml"
    bad_config.write_text("{{{ not valid yaml {{{")

    result = runner.invoke(app, ["serve", "--config", str(bad_config)])
    assert result.exit_code != 0
    assert "uvicorn" not in result.output


def test_serve_uses_config_host_port(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """serve: valid config -> uvicorn.run uses config host/port.

    Note: CLI --host/--port set env vars, but pydantic-settings gives init args
    (YAML) priority over env vars, so CLI flags do not override config values.
    This matches actual code behaviour (not the help text's claim of override).
    """
    os.environ.pop("SUBSHIM_SERVER_HOST", None)
    os.environ.pop("SUBSHIM_SERVER_PORT", None)
    os.environ.pop("SUBSHIM_CONFIG_FILE", None)

    config = tmp_path / "config.yaml"
    config.write_text(
        "server:\n  host: 1.2.3.4\n  port: 3000\nupstreams:\n  - name: local\n    type: local\nclients:\n  - username: test\n    password: test\n"
    )

    calls: dict[str, object] = {}

    import uvicorn

    def fake_run(
        app_obj: object, host: str, port: int, log_config: object = None
    ) -> None:
        calls["host"] = host
        calls["port"] = port

    monkeypatch.setattr(uvicorn, "run", fake_run)

    result = runner.invoke(app, ["serve", "--config", str(config)])
    assert result.exit_code == 0
    assert calls["host"] == "1.2.3.4"
    assert calls["port"] == 3000


def test_serve_cli_flags_set_env_vars(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """serve: CLI --host/--port set env vars, but config values win (pydantic priority)."""
    os.environ.pop("SUBSHIM_SERVER_HOST", None)
    os.environ.pop("SUBSHIM_SERVER_PORT", None)
    os.environ.pop("SUBSHIM_CONFIG_FILE", None)

    config = tmp_path / "config.yaml"
    config.write_text(
        "server:\n  host: 0.0.0.0\n  port: 8080\nupstreams:\n  - name: local\n    type: local\nclients:\n  - username: test\n    password: test\n"
    )

    calls: dict[str, object] = {}

    import uvicorn

    def fake_run(
        app_obj: object, host: str, port: int, log_config: object = None
    ) -> None:
        calls["host"] = host
        calls["port"] = port

    monkeypatch.setattr(uvicorn, "run", fake_run)

    result = runner.invoke(
        app,
        ["serve", "--config", str(config), "--host", "127.0.0.1", "--port", "9999"],
    )
    assert result.exit_code == 0
    # Config values win over CLI env vars (pydantic-settings: init args > env vars)
    assert calls["host"] == "0.0.0.0"
    assert calls["port"] == 8080


def test_migrate_mappings_dry_run(tmp_path: Path) -> None:
    """migrate_mappings --dry-run: exit 0, dry-run message, nothing written to db."""
    mappings = tmp_path / "mappings.json"
    mappings.write_text(json.dumps({"version": 1, "tracks": []}))
    db_path = tmp_path / "library.db"

    result = runner.invoke(
        app,
        [
            "migrate-mappings",
            "--input",
            str(mappings),
            "--db",
            str(db_path),
            "--dry-run",
        ],
    )
    assert result.exit_code == 0
    assert "Dry run" in result.output
    assert not db_path.exists()


def test_migrate_mappings_applies_changes(tmp_path: Path) -> None:
    """migrate_mappings without --dry-run: changes applied to the database."""
    mappings = tmp_path / "mappings.json"
    mappings.write_text(
        json.dumps(
            {
                "version": 1,
                "tracks": [
                    {
                        "provider": "mock",
                        "externalId": "ext-1",
                        "localPath": "/music/1.mp3",
                        "title": "Track One",
                        "artist": "Artist One",
                    }
                ],
            }
        )
    )
    db_path = tmp_path / "library.db"

    result = runner.invoke(
        app,
        ["migrate-mappings", "--input", str(mappings), "--db", str(db_path)],
    )
    assert result.exit_code == 0
    assert "Успешно: 1" in result.output
    assert db_path.exists()


def test_migrate_mappings_missing_input_fails(tmp_path: Path) -> None:
    """migrate_mappings: missing input file -> non-zero exit, clean message, no traceback."""
    db_path = tmp_path / "library.db"
    result = runner.invoke(
        app,
        [
            "migrate-mappings",
            "--input",
            str(tmp_path / "nonexistent.json"),
            "--db",
            str(db_path),
        ],
    )
    assert result.exit_code == 1
    output_lower = result.output.lower()
    assert "не найден" in output_lower or "not found" in output_lower
    assert "Traceback" not in result.output


def test_migrate_mappings_unsupported_version(tmp_path: Path) -> None:
    """migrate: version != 1 -> exit 1, version message, DB not created."""
    mappings = tmp_path / "mappings.json"
    mappings.write_text(json.dumps({"version": 2, "tracks": []}))
    db_path = tmp_path / "library.db"

    result = runner.invoke(
        app,
        ["migrate-mappings", "--input", str(mappings), "--db", str(db_path)],
    )
    assert result.exit_code == 1
    assert "Неподдерживаемая версия" in result.output
    assert not db_path.exists()


def test_migrate_mappings_skip_existing_without_force(tmp_path: Path) -> None:
    """migrate без --force на заполненной БД -> пропускает существующие записи."""
    mappings = tmp_path / "mappings.json"
    mappings.write_text(
        json.dumps(
            {
                "version": 1,
                "tracks": [
                    {
                        "provider": "mock",
                        "externalId": "ext-1",
                        "localPath": "/music/1.mp3",
                        "title": "Track One",
                        "artist": "Artist One",
                    }
                ],
            }
        )
    )
    db_path = tmp_path / "library.db"

    # First run without --force to populate DB
    result1 = runner.invoke(
        app,
        ["migrate-mappings", "--input", str(mappings), "--db", str(db_path)],
    )
    assert result1.exit_code == 0
    assert "Успешно: 1" in result1.output

    # Second run without --force -> existing record skipped, success=0, skipped=1
    result2 = runner.invoke(
        app,
        ["migrate-mappings", "--input", str(mappings), "--db", str(db_path)],
    )
    assert result2.exit_code == 0
    assert "Успешно: 0" in result2.output
    assert "Пропущено: 1" in result2.output


def test_migrate_mappings_force_overwrites(tmp_path: Path) -> None:
    """migrate --force on filled DB -> records overwritten, skipped=0."""
    mappings = tmp_path / "mappings.json"
    mappings.write_text(
        json.dumps(
            {
                "version": 1,
                "tracks": [
                    {
                        "provider": "mock",
                        "externalId": "ext-1",
                        "localPath": "/music/1.mp3",
                        "title": "Track One",
                        "artist": "Artist One",
                    }
                ],
            }
        )
    )
    db_path = tmp_path / "library.db"

    # First run without --force to populate DB
    result1 = runner.invoke(
        app,
        ["migrate-mappings", "--input", str(mappings), "--db", str(db_path)],
    )
    assert result1.exit_code == 0
    assert "Успешно: 1" in result1.output

    # Second run with --force -> existing records overwritten, skipped=0
    result2 = runner.invoke(
        app,
        [
            "migrate-mappings",
            "--input",
            str(mappings),
            "--db",
            str(db_path),
            "--force",
        ],
    )
    assert result2.exit_code == 0
    assert "Успешно: 1" in result2.output
    assert "Пропущено: 0" in result2.output


def test_migrate_mappings_batch_progress(tmp_path: Path) -> None:
    """migrate batch_size=1 on multiple tracks -> batch progress printed."""
    mappings = tmp_path / "mappings.json"
    mappings.write_text(
        json.dumps(
            {
                "version": 1,
                "tracks": [
                    {
                        "provider": "mock",
                        "externalId": f"ext-{i}",
                        "localPath": f"/music/{i}.mp3",
                        "title": f"Track {i}",
                        "artist": "Artist",
                    }
                    for i in range(3)
                ],
            }
        )
    )
    db_path = tmp_path / "library.db"

    result = runner.invoke(
        app,
        [
            "migrate-mappings",
            "--input",
            str(mappings),
            "--db",
            str(db_path),
            "--batch-size",
            "1",
        ],
    )
    assert result.exit_code == 0
    assert "Обработано 1/3..." in result.output
    assert "Обработано 2/3..." in result.output
    assert "Обработано 3/3..." in result.output


def test_migrate_mappings_summary(tmp_path: Path) -> None:
    """migrate without --dry-run -> final summary printed."""
    mappings = tmp_path / "mappings.json"
    mappings.write_text(json.dumps({"version": 1, "tracks": []}))
    db_path = tmp_path / "library.db"

    result = runner.invoke(
        app,
        ["migrate-mappings", "--input", str(mappings), "--db", str(db_path)],
    )
    assert result.exit_code == 0
    assert "Успешно: 0" in result.output
    assert "Пропущено: 0" in result.output
    assert "Ошибок: 0" in result.output


def test_main_entry_point() -> None:
    """main() -> вызывает app(), exit_code 0 с --help."""
    from subshim.cli.main import main

    old_argv = sys.argv
    sys.argv = ["subshim", "--help"]
    try:
        with pytest.raises(SystemExit) as exc_info:
            main()
        assert exc_info.value.code == 0
    finally:
        sys.argv = old_argv


def test_migrate_mappings_track_error(tmp_path: Path) -> None:
    """migrate: трек с ошибкой -> ошибка подсчитывается, migrate продолжается."""
    mappings = tmp_path / "mappings.json"
    mappings.write_text(
        json.dumps(
            {
                "version": 1,
                "tracks": [
                    {
                        # Missing required "provider" -> KeyError -> caught by except
                        "externalId": "ext-bad",
                        "localPath": "/music/bad.mp3",
                        "title": "Bad Track",
                        "artist": "Artist",
                    }
                ],
            }
        )
    )
    db_path = tmp_path / "library.db"

    result = runner.invoke(
        app,
        ["migrate-mappings", "--input", str(mappings), "--db", str(db_path)],
    )
    assert result.exit_code == 0
    assert "Ошибок: 1" in result.output
    assert "Успешно: 0" in result.output


def test_preview_path_renders_default_template() -> None:
    """preview-path: рендерит путь по шаблону по умолчанию."""
    result = runner.invoke(
        app,
        [
            "preview-path",
            "--artist",
            "Artist Name",
            "--album",
            "Album Name",
            "--title",
            "Song Title",
            "--track",
            "3",
        ],
    )
    assert result.exit_code == 0
    assert "Artist Name/Album Name/03 - Song Title" in result.output


def test_preview_path_skips_missing_album() -> None:
    """preview-path: без альбома сегмент пропускается."""
    result = runner.invoke(
        app,
        [
            "preview-path",
            "--artist",
            "Artist Name",
            "--title",
            "Song Title",
            "--track",
            "3",
            "--album",
            "",
        ],
    )
    assert result.exit_code == 0
    assert "Artist Name/03 - Song Title" in result.output


def test_preview_path_conditional_block() -> None:
    """preview-path: условный блок рендерится только при наличии значения."""
    result = runner.invoke(
        app,
        [
            "preview-path",
            "--artist",
            "Artist",
            "--title",
            "Song",
            "--album",
            "",
            "--template",
            "{artist}/{if:album}{album}{/if}/{title}",
        ],
    )
    assert result.exit_code == 0
    assert "Artist/Song" in result.output


def test_preview_path_help_lists_command() -> None:
    """preview-path: команда видна в --help."""
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "preview-path" in result.output
