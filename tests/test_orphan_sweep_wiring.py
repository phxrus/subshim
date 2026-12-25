"""Tests for OrphanSweeper wiring into the FastAPI lifespan."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi import FastAPI

import subshim.api.main as main_module
import subshim.core.config as config_module
from subshim.services.orphan_sweep import OrphanSweeper
from subshim.storage.sqlite import SQLiteTrackIndex


def _write_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **top_level: Any
) -> None:
    """Isolated config: tmp paths, unaffected by SUBSHIM_* from the environment."""
    for env_key in [k for k in os.environ if k.startswith("SUBSHIM_")]:
        monkeypatch.delenv(env_key, raising=False)

    data: dict[str, Any] = {
        "upstreams": [{"name": "test", "type": "local", "default": True}],
        "clients": [{"username": "u", "password": "p"}],
        "storage": {"sqlite_path": str(tmp_path / "library.db")},
        "download": {"downloads_dir": str(tmp_path / "downloads")},
    }
    data.update(top_level)

    config_path = tmp_path / "config.yaml"
    config_path.write_text(yaml.safe_dump(data), encoding="utf-8")
    config_module.load_config(config_path)


@pytest.fixture(autouse=True)
def lifespan_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fast ticks, no real providers, its own SQLite index, clean stream service."""
    monkeypatch.setattr(main_module, "_CACHE_SWEEP_INTERVAL_SECONDS", 0.001)
    monkeypatch.setattr(main_module, "_ORPHAN_SWEEP_INTERVAL_SECONDS", 0.001)
    monkeypatch.setattr(main_module, "_load_providers", _noop)
    monkeypatch.setattr(main_module, "_check_upstreams", _noop)
    monkeypatch.setattr(main_module, "_storage", None)
    monkeypatch.setattr(main_module, "_stream_service", None)

    storage = SQLiteTrackIndex(str(tmp_path / "wiring.db"))
    monkeypatch.setattr(main_module, "get_storage", lambda: storage)


async def _noop() -> None:
    """Stub for startup steps unrelated to the test."""


async def _run_until(app: FastAPI, event: asyncio.Event) -> None:
    """Run the lifespan up to the first event, then exit cleanly."""
    async with main_module.lifespan(app):
        await asyncio.wait_for(event.wait(), timeout=5)


async def test_orphan_sweep_runs_and_removes_old_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The orphan sweeper task runs during lifespan and removes old temp files."""
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    old_part = downloads / "Old.flac.part"
    old_part.write_bytes(b"data")
    ts = asyncio.get_running_loop().time() - 200_000
    os.utime(old_part, (ts, ts))

    swept = asyncio.Event()

    real_sweep = OrphanSweeper.sweep

    async def counting_sweep(self: Any) -> dict[str, list[str]]:
        result = await real_sweep(self)
        if result["removed"]:
            swept.set()
        return result

    monkeypatch.setattr(OrphanSweeper, "sweep", counting_sweep)

    _write_config(tmp_path, monkeypatch, storage_mode="cache", cache_ttl=0)

    await _run_until(FastAPI(), swept)

    assert swept.is_set()
    assert not old_part.exists()


async def test_orphan_sweep_not_started_when_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """orphan_max_age_seconds of 0 starts no sweeper task."""
    created: list[Any] = []

    class TrackingSweeper:
        def __init__(
            self: Any,
            downloads_dir: Path,
            max_age_seconds: int,
            is_active_temp: Any = None,
        ) -> None:
            created.append((downloads_dir, max_age_seconds))

        async def sweep(self) -> dict[str, list[str]]:
            return {"removed": [], "failed": []}

    monkeypatch.setattr(OrphanSweeper, "__init__", TrackingSweeper.__init__)
    monkeypatch.setattr(OrphanSweeper, "sweep", TrackingSweeper.sweep)

    _write_config(
        tmp_path,
        monkeypatch,
        storage_mode="cache",
        cache_ttl=0,
        download={
            "downloads_dir": str(tmp_path / "downloads"),
            "orphan_max_age_seconds": 0,
        },
    )

    async with main_module.lifespan(FastAPI()):
        await asyncio.sleep(0.05)

    assert created == []


async def test_orphan_sweep_loop_swallows_sweep_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sweep error is logged and does not crash the loop/startup."""
    _write_config(tmp_path, monkeypatch, storage_mode="cache", cache_ttl=0)

    started = asyncio.Event()

    class ExplodingSweeper:
        def __init__(
            self: Any,
            downloads_dir: Path,
            max_age_seconds: int,
            is_active_temp: Any = None,
        ) -> None:
            pass

        async def sweep(self) -> dict[str, list[str]]:
            started.set()
            raise RuntimeError("boom")

    monkeypatch.setattr(OrphanSweeper, "__init__", ExplodingSweeper.__init__)
    monkeypatch.setattr(OrphanSweeper, "sweep", ExplodingSweeper.sweep)

    async with main_module.lifespan(FastAPI()):
        await asyncio.wait_for(started.wait(), timeout=5)
        await asyncio.sleep(0.05)
