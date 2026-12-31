"""Tests for the B10 ``subshim config validate`` / ``dump`` CLI commands."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

import subshim.cli.config as cli_config
from subshim.cli.main import app

runner = CliRunner()

CORE_SECTIONS = (
    "server",
    "upstreams",
    "clients",
    "auth",
    "storage",
    "logging",
    "observability",
    "path_templates",
    "tagging",
    "lyrics",
    "negative_cache",
    "download",
    "circuit_breaker",
    "enrichment",
    "subsonic",
    "library",
    "playlist_sync",
)


@pytest.fixture(autouse=True)
def _restore_global_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep CLI config loads from leaking into other test modules."""
    import subshim.core.config as config_module

    monkeypatch.setattr(config_module, "settings", config_module.settings)


def _write_config(tmp_path: Path, data: dict[str, Any]) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def _minimal_config() -> dict[str, Any]:
    return {
        "upstreams": [
            {
                "name": "test",
                "type": "local",
                "default": True,
            }
        ],
        "clients": [
            {
                "username": "player",
                "password": "client-secret-value",
            }
        ],
    }


def _invoke(args: list[str]) -> Any:
    return runner.invoke(app, args)


def test_config_help_lists_validate_and_dump() -> None:
    result = _invoke(["config", "--help"])
    assert result.exit_code == 0
    assert "validate" in result.output
    assert "dump" in result.output


def test_config_validate_valid_exits_zero(tmp_path: Path) -> None:
    config = _write_config(tmp_path, _minimal_config())
    result = _invoke(["config", "validate", "--config", str(config)])
    assert result.exit_code == 0
    assert "Configuration is valid" in result.output
    assert str(config) in result.output
    assert "cache_dir:" in result.output
    assert "download.downloads_dir:" in result.output
    assert "download.persisted_dir:" in result.output


def test_config_dump_shows_effective_cache_and_media_dirs(tmp_path: Path) -> None:
    data = _minimal_config()
    cache_dir = tmp_path / "cache"
    data["cache_dir"] = str(cache_dir)
    config = _write_config(tmp_path, data)

    result = _invoke(["config", "dump", "--config", str(config)])

    assert result.exit_code == 0
    parsed = yaml.safe_load(result.output)
    assert parsed["cache_dir"] == str(cache_dir)
    assert parsed["download"]["downloads_dir"] == f"{cache_dir}/downloads"
    assert parsed["download"]["persisted_dir"] == f"{cache_dir}/persisted"
    assert Path(parsed["storage"]["sqlite_path"]).name == "library.db"


@pytest.mark.parametrize("command", ["validate", "dump"])
def test_config_rejects_file_downloads_dir_with_key_path(
    command: str, tmp_path: Path
) -> None:
    blocked = tmp_path / "not-a-dir"
    blocked.write_text("file", encoding="utf-8")
    data = _minimal_config()
    data["download"] = {"downloads_dir": str(blocked)}
    config = _write_config(tmp_path, data)

    result = _invoke(["config", command, "--config", str(config)])

    assert result.exit_code != 0
    assert "download.downloads_dir" in result.output
    assert "not a directory" in result.output
    assert "Traceback" not in result.output


def test_config_accepts_existing_writable_paths(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    sqlite_path = data_dir / "library.db"
    sqlite_path.write_text("", encoding="utf-8")
    downloads_dir = data_dir / "downloads"
    downloads_dir.mkdir()
    persisted_dir = data_dir / "persisted"
    persisted_dir.mkdir()
    data = _minimal_config()
    data["data_dir"] = str(data_dir)
    data["storage"] = {
        "sqlite_path": str(sqlite_path),
        "cover_cache_dir": str(data_dir),
    }
    data["download"] = {
        "downloads_dir": str(downloads_dir),
        "persisted_dir": str(persisted_dir),
    }
    config = _write_config(tmp_path, data)

    result = _invoke(["config", "validate", "--config", str(config)])

    assert result.exit_code == 0
    assert "Configuration is valid" in result.output


def test_config_rejects_explicit_data_dir_file_with_key_path(tmp_path: Path) -> None:
    blocked = tmp_path / "not-a-dir"
    blocked.write_text("file", encoding="utf-8")
    data = _minimal_config()
    data["data_dir"] = str(blocked)
    config = _write_config(tmp_path, data)

    result = _invoke(["config", "validate", "--config", str(config)])

    assert result.exit_code != 0
    assert "data_dir" in result.output
    assert "not a directory" in result.output


def test_config_rejects_explicit_storage_paths_with_key_paths(tmp_path: Path) -> None:
    blocked = tmp_path / "not-a-dir"
    blocked.write_text("file", encoding="utf-8")
    data = _minimal_config()
    data["storage"] = {
        "sqlite_path": str(tmp_path),
        "cover_cache_dir": str(blocked),
    }
    config = _write_config(tmp_path, data)

    result = _invoke(["config", "validate", "--config", str(config)])

    assert result.exit_code != 0
    assert "storage.sqlite_path" in result.output
    assert "is a directory, expected a file" in result.output
    assert "storage.cover_cache_dir" in result.output
    assert "not a directory" in result.output


def test_config_rejects_explicit_persisted_dir_with_key_path(tmp_path: Path) -> None:
    blocked = tmp_path / "not-a-dir"
    blocked.write_text("file", encoding="utf-8")
    data = _minimal_config()
    data["download"] = {"persisted_dir": str(blocked)}
    config = _write_config(tmp_path, data)

    result = _invoke(["config", "validate", "--config", str(config)])

    assert result.exit_code != 0
    assert "download.persisted_dir" in result.output
    assert "not a directory" in result.output


def test_config_rejects_path_under_file_ancestor(tmp_path: Path) -> None:
    blocked = tmp_path / "not-a-dir"
    blocked.write_text("file", encoding="utf-8")
    data = _minimal_config()
    data["download"] = {"downloads_dir": str(blocked / "nested")}
    config = _write_config(tmp_path, data)

    result = _invoke(["config", "validate", "--config", str(config)])

    assert result.exit_code != 0
    assert "download.downloads_dir" in result.output
    assert "exists and is not a directory" in result.output


def test_config_rejects_path_under_read_only_ancestor(tmp_path: Path) -> None:
    if os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0:
        pytest.skip("root bypasses directory permission bits")
    ancestor = tmp_path / "read-only"
    ancestor.mkdir()
    ancestor.chmod(0o500)
    data = _minimal_config()
    data["download"] = {"downloads_dir": str(ancestor / "nested")}
    config = _write_config(tmp_path, data)
    try:
        result = _invoke(["config", "validate", "--config", str(config)])
    finally:
        ancestor.chmod(0o700)

    assert result.exit_code != 0
    assert "download.downloads_dir" in result.output
    assert "is not writable" in result.output


def test_config_rejects_read_only_sqlite_file(tmp_path: Path) -> None:
    if os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0:
        pytest.skip("root bypasses directory permission bits")
    sqlite_path = tmp_path / "library.db"
    sqlite_path.write_text("", encoding="utf-8")
    sqlite_path.chmod(0o400)
    data = _minimal_config()
    data["storage"] = {"sqlite_path": str(sqlite_path)}
    config = _write_config(tmp_path, data)
    try:
        result = _invoke(["config", "validate", "--config", str(config)])
    finally:
        sqlite_path.chmod(0o600)

    assert result.exit_code != 0
    assert "storage.sqlite_path" in result.output
    assert "is not writable" in result.output


def test_directory_path_error_without_existing_ancestor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Path, "exists", lambda _self: False)

    assert cli_config._nearest_existing_ancestor(Path("/a/b")) == Path("/")
    assert (
        cli_config._directory_path_error("/a/b")
        == f"no existing parent directory for {Path('/a/b')}"
    )


@pytest.mark.parametrize("command", ["validate", "dump"])
def test_config_rejects_read_only_cache_dir_with_key_path(
    command: str,
    tmp_path: Path,
) -> None:
    if os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0:
        pytest.skip("root bypasses directory permission bits")
    cache_dir = tmp_path / "read-only-cache"
    cache_dir.mkdir()
    cache_dir.chmod(0o500)
    data = _minimal_config()
    data["cache_dir"] = str(cache_dir)
    config = _write_config(tmp_path, data)
    try:
        result = _invoke(["config", command, "--config", str(config)])
    finally:
        cache_dir.chmod(0o700)

    assert result.exit_code != 0
    assert "cache_dir" in result.output
    assert "not writable" in result.output


def test_config_validate_reports_all_errors_with_key_paths(tmp_path: Path) -> None:
    data = _minimal_config()
    data["promote_min_rating"] = 9
    data["server"] = {"port": "not-a-number"}
    config = _write_config(tmp_path, data)

    result = _invoke(["config", "validate", "--config", str(config)])
    assert result.exit_code != 0
    assert "Configuration validation failed" in result.output
    assert "server.port" in result.output
    assert "promote_min_rating" in result.output
    assert "Traceback" not in result.output


def test_config_validate_reports_whole_config_error_path(tmp_path: Path) -> None:
    data = _minimal_config()
    del data["clients"]
    config = _write_config(tmp_path, data)

    result = _invoke(["config", "validate", "--config", str(config)])
    assert result.exit_code != 0
    assert "config:" in result.output
    assert "At least one client is required" in result.output


def test_config_validate_reports_shutdown_timeout_key_path(tmp_path: Path) -> None:
    data = _minimal_config()
    data["server"] = {"shutdown_timeout_seconds": 0}
    config = _write_config(tmp_path, data)

    result = _invoke(["config", "validate", "--config", str(config)])
    assert result.exit_code != 0
    assert "server.shutdown_timeout_seconds" in result.output


def test_config_validate_reports_env_overlay_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _write_config(tmp_path, _minimal_config())
    monkeypatch.setenv("SUBSHIM_SERVER__PORT", "not-a-number")
    result = _invoke(["config", "validate", "--config", str(config)])
    assert result.exit_code != 0
    assert "server.port" in result.output


def test_config_validate_env_overlay_valid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _write_config(tmp_path, _minimal_config())
    monkeypatch.setenv("SUBSHIM_LOGGING__LEVEL", "debug")
    result = _invoke(["config", "validate", "--config", str(config)])
    assert result.exit_code == 0


def test_config_validate_invalid_yaml_reports_error(tmp_path: Path) -> None:
    config = tmp_path / "broken.yaml"
    config.write_text("{{{ not valid yaml {{{", encoding="utf-8")
    result = _invoke(["config", "validate", "--config", str(config)])
    assert result.exit_code != 0
    assert "invalid YAML" in result.output
    assert "Traceback" not in result.output


def test_config_validate_reports_read_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _write_config(tmp_path, _minimal_config())

    def fail_read(path: Path) -> None:
        raise OSError("permission denied")

    import subshim.cli.config as config_cli

    monkeypatch.setattr(config_cli, "load_config", fail_read)
    result = _invoke(["config", "validate", "--config", str(config)])
    assert result.exit_code != 0
    assert "cannot read" in result.output
    assert "Traceback" not in result.output


def test_config_dump_outputs_effective_merged_yaml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _minimal_config()
    data["server"] = {"port": 9090}
    data["logging"] = {"level": "warning"}
    config = _write_config(tmp_path, data)
    monkeypatch.setenv("SUBSHIM_LOGGING__FORMAT", "console")

    result = _invoke(["config", "dump", "--config", str(config)])
    assert result.exit_code == 0
    parsed = yaml.safe_load(result.output)
    assert isinstance(parsed, dict)
    for section in CORE_SECTIONS:
        assert section in parsed
    assert parsed["server"]["port"] == 9090
    assert parsed["server"]["host"] == "0.0.0.0"
    assert parsed["server"]["shutdown_timeout_seconds"] == 15.0
    assert parsed["logging"]["level"] == "warning"
    assert parsed["logging"]["format"] == "console"
    assert parsed["download"]["orphan_max_age_seconds"] == 86400
    assert "upstream_pass" not in parsed
    assert "client_pass" not in parsed


def test_config_dump_masks_every_secret_path(tmp_path: Path) -> None:
    data = _minimal_config()
    data["upstreams"][0].update(
        {
            "password": "upstream-secret-value",
            "token": "upstream-token-value",
            "extra": {"token": "extra-token-secret"},
        }
    )
    data["clients"][0]["password"] = "client-secret-value"
    config = _write_config(tmp_path, data)

    result = _invoke(["config", "dump", "--config", str(config)])
    assert result.exit_code == 0
    for secret in (
        "upstream-secret-value",
        "upstream-token-value",
        "extra-token-secret",
        "client-secret-value",
    ):
        assert secret not in result.output
    parsed = yaml.safe_load(result.output)
    assert parsed["upstreams"][0]["password"] == "***"
    assert parsed["upstreams"][0]["token"] == "***"
    assert parsed["upstreams"][0]["extra"]["token"] == "***"
    assert parsed["clients"][0]["password"] == "***"


def test_config_dump_masks_file_secret_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret_file = tmp_path / "client-password"
    secret_file.write_text("file-secret-value\n", encoding="utf-8")
    config = _write_config(
        tmp_path,
        {
            "upstreams": [
                {
                    "name": "test",
                    "type": "local",
                    "default": True,
                }
            ]
        },
    )
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "player")
    monkeypatch.setenv("SUBSHIM_CLIENT_PASS_FILE", str(secret_file))

    result = _invoke(["config", "dump", "--config", str(config)])
    assert result.exit_code == 0
    assert "file-secret-value" not in result.output
    parsed = yaml.safe_load(result.output)
    assert parsed["clients"][0]["password"] == "***"


def test_config_dump_has_no_secret_show_flag(tmp_path: Path) -> None:
    config = _write_config(tmp_path, _minimal_config())
    result = _invoke(["config", "dump", "--show-secrets", "--config", str(config)])
    assert result.exit_code != 0
    assert "client-secret-value" not in result.output


@pytest.mark.parametrize("command", ["validate", "dump"])
def test_config_commands_require_existing_file(tmp_path: Path, command: str) -> None:
    missing = tmp_path / "missing.yaml"
    result = _invoke(["config", command, "--config", str(missing)])
    assert result.exit_code != 0
    assert "does not exist" in result.output


def test_config_dump_invalid_config_reports_key_path(tmp_path: Path) -> None:
    data = _minimal_config()
    data["promote_min_rating"] = 9
    config = _write_config(tmp_path, data)
    result = _invoke(["config", "dump", "--config", str(config)])
    assert result.exit_code != 0
    assert "promote_min_rating" in result.output


def test_config_commands_are_read_only_and_offline(tmp_path: Path) -> None:
    data = _minimal_config()
    data_dir = tmp_path / "runtime"
    data["storage"] = {"sqlite_path": str(data_dir / "library.db")}
    data["download"] = {"downloads_dir": str(data_dir / "downloads")}
    config = _write_config(tmp_path, data)
    before = {p.name for p in tmp_path.iterdir()}

    assert _invoke(["config", "validate", "--config", str(config)]).exit_code == 0
    assert _invoke(["config", "dump", "--config", str(config)]).exit_code == 0
    assert not data_dir.exists()
    assert {p.name for p in tmp_path.iterdir()} == before

    import subshim.cli.config as config_cli

    source = Path(config_cli.__file__).read_text(encoding="utf-8")
    assert "subshim.providers" not in source
    assert "httpx" not in source
    assert "sys.modules" not in source
