"""Tests for startup runtime-directory preflight (1.5.0 B1a)."""

from __future__ import annotations

import socket
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from subshim.cli.main import app
from subshim.core.config import Settings
from subshim.core.preflight import (
    PreflightError,
    preflight_runtime_dirs,
    runtime_dirs,
)

runner = CliRunner()


def _settings(tmp_path: Path) -> Settings:
    data = tmp_path / "data"
    return Settings.model_validate(
        {
            "upstreams": [{"name": "local", "type": "local"}],
            "clients": [{"username": "test", "password": "test"}],
            "storage": {
                "sqlite_path": str(data / "db" / "library.db"),
                "cover_cache_dir": str(data / "covers"),
            },
            "download": {
                "downloads_dir": str(data / "nested" / "downloads"),
                "persisted_dir": str(data / "persisted"),
            },
        }
    )


def _serve_config(tmp_path: Path) -> Path:
    config = tmp_path / "config.yaml"
    config.write_text(
        "upstreams:\n  - name: local\n    type: local\n"
        "clients:\n  - username: test\n    password: test\n",
        encoding="utf-8",
    )
    return config


def test_preflight_creates_missing_nested_dirs(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    preflight_runtime_dirs(settings, env={})
    for directory in runtime_dirs(settings, env={}):
        assert directory.is_dir()
        assert list(directory.iterdir()) == []
    assert not (tmp_path / "plugins").exists()


def test_preflight_plugins_dir_only_when_env_set(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    plugins = tmp_path / "plugins" / "nested"
    assert plugins not in runtime_dirs(settings, env={"SUBSHIM_PLUGINS_DIR": "   "})
    assert plugins in runtime_dirs(settings, env={"SUBSHIM_PLUGINS_DIR": str(plugins)})

    preflight_runtime_dirs(settings, env={"SUBSHIM_PLUGINS_DIR": str(plugins)})
    assert plugins.is_dir()


def test_preflight_plugins_dir_may_be_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read-only /plugins mount (compose :ro) must not fail the write probe."""
    settings = _settings(tmp_path)
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    real_mkstemp = tempfile.mkstemp

    def deny_plugins(
        suffix: str | None = None,
        prefix: str | None = None,
        dir: str | Path | None = None,
        text: bool = False,
    ) -> tuple[int, str]:
        if dir is not None and Path(str(dir)) == plugins:
            raise PermissionError(13, "Permission denied")
        return real_mkstemp(suffix=suffix, prefix=prefix, dir=dir, text=text)

    monkeypatch.setattr("subshim.core.preflight.tempfile.mkstemp", deny_plugins)

    preflight_runtime_dirs(settings, env={"SUBSHIM_PLUGINS_DIR": str(plugins)})

    assert plugins.is_dir()
    assert list(plugins.iterdir()) == []


def test_preflight_plugins_existing_file_is_failure(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    plugins = tmp_path / "plugins"
    plugins.write_text("not a directory", encoding="utf-8")

    with pytest.raises(PreflightError) as excinfo:
        preflight_runtime_dirs(settings, env={"SUBSHIM_PLUGINS_DIR": str(plugins)})

    message = str(excinfo.value)
    assert str(plugins) in message
    assert "not a directory" in message


def test_preflight_plugins_mkdir_failure_names_path_and_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path)
    plugins = tmp_path / "missing" / "plugins"
    real_mkdir = Path.mkdir

    def deny_plugins(
        self: Path, mode: int = 0o777, parents: bool = False, exist_ok: bool = False
    ) -> None:
        if self == plugins:
            raise PermissionError(13, "Permission denied")
        real_mkdir(self, mode=mode, parents=parents, exist_ok=exist_ok)

    monkeypatch.setattr(Path, "mkdir", deny_plugins)

    with pytest.raises(PreflightError) as excinfo:
        preflight_runtime_dirs(settings, env={"SUBSHIM_PLUGINS_DIR": str(plugins)})

    message = str(excinfo.value)
    assert str(plugins) in message
    assert "cannot create plugins directory" in message
    assert "uid 1000" in message


def test_preflight_plugins_created_as_file_is_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path)
    plugins = tmp_path / "plugins"
    real_mkdir = Path.mkdir

    def create_file_instead(
        self: Path, mode: int = 0o777, parents: bool = False, exist_ok: bool = False
    ) -> None:
        if self == plugins:
            self.write_text("not a directory", encoding="utf-8")
            return
        real_mkdir(self, mode=mode, parents=parents, exist_ok=exist_ok)

    monkeypatch.setattr(Path, "mkdir", create_file_instead)

    with pytest.raises(PreflightError) as excinfo:
        preflight_runtime_dirs(settings, env={"SUBSHIM_PLUGINS_DIR": str(plugins)})

    message = str(excinfo.value)
    assert str(plugins) in message
    assert "not a directory" in message


def test_runtime_dirs_skips_empty_sqlite_and_cover_paths(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    settings.storage.sqlite_path = ""
    settings.storage.cover_cache_dir = ""
    names = [path.name for path in runtime_dirs(settings, env={})]
    assert names == ["downloads", "persisted"]


def test_preflight_existing_dir_accepted_and_file_kept(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    downloads = Path(settings.download.downloads_dir)
    downloads.mkdir(parents=True)
    marker = downloads / "keep.txt"
    marker.write_text("keep", encoding="utf-8")

    preflight_runtime_dirs(settings, env={})

    assert marker.read_text(encoding="utf-8") == "keep"
    for directory in runtime_dirs(settings, env={}):
        leftovers = [
            entry
            for entry in directory.iterdir()
            if entry.name.startswith(".subshim-preflight-")
        ]
        assert leftovers == []


def test_preflight_existing_file_is_failure(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    blocked = Path(settings.download.downloads_dir)
    blocked.parent.mkdir(parents=True)
    blocked.write_text("not a directory", encoding="utf-8")

    with pytest.raises(PreflightError) as excinfo:
        preflight_runtime_dirs(settings, env={})

    message = str(excinfo.value)
    assert str(blocked) in message
    assert "not a directory" in message
    assert "uid 1000" in message
    assert blocked.exists()


def test_preflight_unwritable_dir_names_path_and_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path)
    downloads = Path(settings.download.downloads_dir)
    real_mkstemp = tempfile.mkstemp

    def deny_downloads(
        suffix: str | None = None,
        prefix: str | None = None,
        dir: str | Path | None = None,
        text: bool = False,
    ) -> tuple[int, str]:
        if dir is not None and Path(str(dir)) == downloads:
            raise PermissionError(13, "Permission denied")
        return real_mkstemp(suffix=suffix, prefix=prefix, dir=dir, text=text)

    monkeypatch.setattr("subshim.core.preflight.tempfile.mkstemp", deny_downloads)

    with pytest.raises(PreflightError) as excinfo:
        preflight_runtime_dirs(settings, env={})

    message = str(excinfo.value)
    assert str(downloads) in message
    assert "uid 1000" in message
    assert "not writable" in message
    sqlite_parent = Path(settings.storage.sqlite_path).parent
    assert list(sqlite_parent.iterdir()) == []


def test_preflight_mkdir_failure_names_path_and_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path)
    target = tmp_path / "blocked" / "downloads"
    settings.download.downloads_dir = str(target)
    real_mkdir = Path.mkdir

    def deny_mkdir(
        self: Path,
        mode: int = 0o777,
        parents: bool = False,
        exist_ok: bool = False,
    ) -> None:
        if self == target:
            raise PermissionError(13, "Permission denied")
        real_mkdir(self, mode=mode, parents=parents, exist_ok=exist_ok)

    monkeypatch.setattr(Path, "mkdir", deny_mkdir)

    with pytest.raises(PreflightError) as excinfo:
        preflight_runtime_dirs(settings, env={})

    message = str(excinfo.value)
    assert str(target) in message
    assert "cannot create runtime directory" in message
    assert "uid 1000" in message


def test_preflight_makes_no_network_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_socket(*args: object, **kwargs: object) -> object:
        raise AssertionError("preflight must not open network sockets")

    settings = _settings(tmp_path)
    with monkeypatch.context() as context:
        context.setattr(socket, "socket", no_socket)
        preflight_runtime_dirs(settings, env={})
    assert Path(settings.download.persisted_dir).is_dir()


def test_preflight_min_free_bytes_checks_each_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each checked directory's filesystem must meet download.min_free_bytes."""
    settings = _settings(tmp_path)
    settings.download.min_free_bytes = 100
    persisted = Path(settings.download.persisted_dir)
    checked: list[Path] = []

    def fake_disk_usage(path: object) -> SimpleNamespace:
        resolved = Path(str(path))
        checked.append(resolved)
        return SimpleNamespace(free=50 if resolved == persisted else 1000)

    monkeypatch.setattr("subshim.core.preflight.shutil.disk_usage", fake_disk_usage)

    with pytest.raises(PreflightError) as excinfo:
        preflight_runtime_dirs(settings, env={})

    message = str(excinfo.value)
    assert str(persisted) in message
    assert "download.min_free_bytes" in message
    assert "uid 1000" in message
    assert "errno" in message
    assert persisted in checked
    assert Path(settings.storage.sqlite_path).parent in checked


def test_preflight_min_free_bytes_sufficient_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path)
    settings.download.min_free_bytes = 100

    monkeypatch.setattr(
        "subshim.core.preflight.shutil.disk_usage",
        lambda _path: SimpleNamespace(free=100),
    )

    preflight_runtime_dirs(settings, env={})
    assert Path(settings.download.downloads_dir).is_dir()


def test_preflight_min_free_bytes_reports_disk_usage_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path)
    settings.download.min_free_bytes = 100

    def fail_disk_usage(_path: object) -> SimpleNamespace:
        raise OSError(13, "Permission denied")

    monkeypatch.setattr("subshim.core.preflight.shutil.disk_usage", fail_disk_usage)

    with pytest.raises(PreflightError) as excinfo:
        preflight_runtime_dirs(settings, env={})

    message = str(excinfo.value)
    assert "cannot check free space" in message
    assert "errno=13" in message
    assert "uid 1000" in message


def test_preflight_skips_min_free_check_for_read_only_plugins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path)
    settings.download.min_free_bytes = 100
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    checked: list[Path] = []

    def fake_disk_usage(path: object) -> SimpleNamespace:
        checked.append(Path(str(path)))
        return SimpleNamespace(free=1000)

    monkeypatch.setattr("subshim.core.preflight.shutil.disk_usage", fake_disk_usage)
    preflight_runtime_dirs(settings, env={"SUBSHIM_PLUGINS_DIR": str(plugins)})
    assert plugins not in checked


def test_preflight_mkdir_failure_includes_errno(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path)
    target = Path(settings.download.downloads_dir)
    real_mkdir = Path.mkdir

    def deny_mkdir(
        self: Path,
        mode: int = 0o777,
        parents: bool = False,
        exist_ok: bool = False,
    ) -> None:
        if self == target:
            raise PermissionError(13, "Permission denied")
        real_mkdir(self, mode=mode, parents=parents, exist_ok=exist_ok)

    monkeypatch.setattr(Path, "mkdir", deny_mkdir)

    with pytest.raises(PreflightError) as excinfo:
        preflight_runtime_dirs(settings, env={})

    message = str(excinfo.value)
    assert str(target) in message
    assert "errno=13" in message


def test_cli_serve_preflight_creates_dirs_before_server(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    os_env = {
        "SUBSHIM_SERVER__HOST": None,
        "SUBSHIM_SERVER__PORT": None,
        "SUBSHIM_CONFIG_FILE": None,
        "SUBSHIM_PLUGINS_DIR": None,
        "SUBSHIM_CACHE_DIR": None,
    }
    for key, value in os_env.items():
        if value is None:
            monkeypatch.delenv(key, raising=False)
    data_dir = tmp_path / "data"
    monkeypatch.setenv("SUBSHIM_DATA_DIR", str(data_dir))
    config = _serve_config(tmp_path)

    import uvicorn

    import subshim.api.main as api_main

    monkeypatch.setattr(api_main, "get_app", lambda **kwargs: object())
    seen: dict[str, list[bool]] = {}

    def fake_run(
        app_obj: object,
        host: str,
        port: int,
        log_config: object = None,
        access_log: object = True,
    ) -> None:
        seen["dirs"] = [
            (data_dir / "library.db").parent.is_dir(),
            (data_dir / "covers").is_dir(),
            (data_dir / "downloads").is_dir(),
            (data_dir / "persisted").is_dir(),
        ]

    monkeypatch.setattr(uvicorn, "run", fake_run)
    result = runner.invoke(app, ["serve", "--config", str(config)])

    assert result.exit_code == 0, result.output
    assert seen["dirs"] == [True, True, True, True]


def test_cli_serve_preflight_failure_exits_cleanly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for key in (
        "SUBSHIM_SERVER__HOST",
        "SUBSHIM_SERVER__PORT",
        "SUBSHIM_CONFIG_FILE",
        "SUBSHIM_PLUGINS_DIR",
    ):
        monkeypatch.delenv(key, raising=False)
    data_dir = tmp_path / "data"
    monkeypatch.setenv("SUBSHIM_DATA_DIR", str(data_dir))
    config = _serve_config(tmp_path)

    def deny(*args: object, **kwargs: object) -> object:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr("subshim.core.preflight.tempfile.mkstemp", deny)
    import uvicorn

    calls: list[int] = []
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: calls.append(1))
    result = runner.invoke(app, ["serve", "--config", str(config)])

    text = result.output + (result.stderr or "")
    assert result.exit_code != 0
    assert str(data_dir) in text
    assert "uid 1000" in text
    assert "Traceback" not in text
    assert calls == []


def test_cli_serve_preflight_existing_file_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SUBSHIM_DATA_DIR", str(tmp_path / "data"))
    blocked = tmp_path / "data"
    blocked.write_text("not a directory", encoding="utf-8")
    config = _serve_config(tmp_path)

    import uvicorn

    calls: list[int] = []
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: calls.append(1))
    result = runner.invoke(app, ["serve", "--config", str(config)])

    text = result.output + (result.stderr or "")
    assert result.exit_code != 0
    assert str(blocked) in text
    assert "is not a directory" in text
    assert "uid 1000" in text
    assert calls == []
