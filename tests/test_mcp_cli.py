"""CLI tests for `subshim mcp serve` and the lazy MCP SDK import."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from subshim.cli.main import app

runner = CliRunner()


def test_help_lists_mcp_group_and_serve() -> None:
    root_help = runner.invoke(app, ["--help"])
    assert root_help.exit_code == 0
    assert "mcp" in root_help.output

    mcp_help = runner.invoke(app, ["mcp", "--help"])
    assert mcp_help.exit_code == 0
    assert "serve" in mcp_help.output


def test_mcp_serve_missing_extra_prints_install_hint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    def fake_import(name: str) -> Any:
        if name == "mcp":
            raise ModuleNotFoundError("No module named 'mcp'", name="mcp")
        raise AssertionError(f"unexpected import: {name}")

    monkeypatch.setattr("importlib.import_module", fake_import)

    result = runner.invoke(app, ["mcp", "serve"])

    assert result.exit_code == 1
    assert 'optional "mcp" extra' in result.output
    assert 'pip install "subshim[mcp]"' in result.output


def test_mcp_serve_reraises_unrelated_import_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    def fake_import(name: str) -> Any:
        raise ModuleNotFoundError("No module named 'other'", name="other")

    monkeypatch.setattr("importlib.import_module", fake_import)

    result = runner.invoke(app, ["mcp", "serve"])

    assert isinstance(result.exception, ModuleNotFoundError)
    assert result.exception.name == "other"


def test_mcp_serve_invokes_server_with_config(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import subshim.mcp.server as server_module

    calls: list[Path | None] = []
    monkeypatch.setattr("importlib.import_module", lambda name: object())
    monkeypatch.setattr(
        server_module,
        "serve_stdio",
        lambda config_path=None: calls.append(config_path),
    )
    config_path = tmp_path / "config.yaml"

    result = runner.invoke(app, ["mcp", "serve", "--config", str(config_path)])

    assert result.exit_code == 0
    assert calls == [config_path]


def test_imports_and_help_do_not_require_mcp_extra() -> None:
    script = """
import importlib.abc
import sys

blocked = []


class BlockMCP(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "mcp" or fullname.startswith("mcp."):
            blocked.append(fullname)
            raise ModuleNotFoundError(
                f"No module named '{fullname}'", name=fullname
            )
        return None


sys.meta_path.insert(0, BlockMCP())

import subshim
import subshim.cli.main
from typer.testing import CliRunner
from subshim.cli.main import app

runner = CliRunner()
help_result = runner.invoke(app, ["--help"])
assert help_result.exit_code == 0, help_result.output
assert "mcp" in help_result.output

serve_result = runner.invoke(app, ["mcp", "serve"])
assert serve_result.exit_code == 1, serve_result.output
assert "subshim[mcp]" in serve_result.output, serve_result.output

leaked = sorted(
    name for name in sys.modules if name == "mcp" or name.startswith("mcp.")
)
assert not leaked, leaked
print("lazy-import-ok")
"""
    env = dict(os.environ)
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
        timeout=60,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "lazy-import-ok" in result.stdout
