"""Tests for CacheSweeper wiring into the FastAPI lifespan (item 43)."""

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
import subshim.services.cache as cache_module
from subshim.storage.sqlite import SQLiteTrackIndex


def _write_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **top_level: Any
) -> None:
    """Isolated config: tmp paths, unaffected by SUBSHIM_* from the environment."""
    for key in [k for k in os.environ if k.startswith("SUBSHIM_")]:
        monkeypatch.delenv(key, raising=False)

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
    """A fast cleanup tick, no real providers, its own SQLite index."""
    monkeypatch.setattr(main_module, "_CACHE_SWEEP_INTERVAL_SECONDS", 0.001)
    monkeypatch.setattr(main_module, "_load_providers", _noop)
    monkeypatch.setattr(main_module, "_check_upstreams", _noop)
    monkeypatch.setattr(main_module, "_storage", None)

    storage = SQLiteTrackIndex(str(tmp_path / "wiring.db"))
    monkeypatch.setattr(main_module, "get_storage", lambda: storage)


async def _noop() -> None:
    """Stub for startup steps unrelated to the test."""


async def _run_until(app: FastAPI, event: asyncio.Event) -> None:
    """Run the lifespan up to the first event, then exit cleanly."""
    async with main_module.lifespan(app):
        await asyncio.wait_for(event.wait(), timeout=5)


async def test_purge_expired_called_with_cache_ttl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_config(tmp_path, monkeypatch, storage_mode="cache", cache_ttl=42)
    ttl_calls: list[int] = []
    swept = asyncio.Event()

    class FakeSweeper:
        def __init__(self, storage: Any) -> None:
            self.storage = storage

        async def purge_expired(self, ttl_minutes: int) -> list[str]:
            ttl_calls.append(ttl_minutes)
            swept.set()
            return ["old.flac"]

    monkeypatch.setattr(cache_module, "CacheSweeper", FakeSweeper)

    await _run_until(FastAPI(), swept)

    assert ttl_calls
    assert ttl_calls[0] == 42


@pytest.mark.parametrize(
    ("storage_mode", "cache_ttl"),
    [("persist", 60), ("cache", 0)],
)
async def test_no_sweeper_when_disabled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    storage_mode: str,
    cache_ttl: int,
) -> None:
    _write_config(tmp_path, monkeypatch, storage_mode=storage_mode, cache_ttl=cache_ttl)
    created: list[Any] = []

    class TrackingSweeper:
        def __init__(self, storage: Any) -> None:
            created.append(storage)

    monkeypatch.setattr(cache_module, "CacheSweeper", TrackingSweeper)

    async with main_module.lifespan(FastAPI()):
        await asyncio.sleep(0.05)

    assert created == []


async def test_purge_error_does_not_break_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_config(tmp_path, monkeypatch, storage_mode="cache", cache_ttl=10)
    calls = 0
    failed = asyncio.Event()

    class FailingSweeper:
        def __init__(self, storage: Any) -> None:
            self.storage = storage

        async def purge_expired(self, ttl_minutes: int) -> list[str]:
            nonlocal calls
            calls += 1
            failed.set()
            raise RuntimeError("boom")

    monkeypatch.setattr(cache_module, "CacheSweeper", FailingSweeper)

    # An exception inside purge_expired must not escape
    # (the lifespan closes normally).
    await _run_until(FastAPI(), failed)

    assert calls >= 1


async def test_shutdown_cancels_sweeper_without_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_config(tmp_path, monkeypatch, storage_mode="cache", cache_ttl=10)
    started = asyncio.Event()
    cancelled: list[bool] = []

    class SlowSweeper:
        def __init__(self, storage: Any) -> None:
            self.storage = storage

        async def purge_expired(self, ttl_minutes: int) -> list[str]:
            started.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.append(True)
                raise
            return []

    monkeypatch.setattr(cache_module, "CacheSweeper", SlowSweeper)

    loop = asyncio.get_running_loop()
    begin = loop.time()
    await _run_until(FastAPI(), started)
    elapsed = loop.time() - begin

    # Give unhandled exceptions from the cancelled task a chance to surface.
    await asyncio.sleep(0)

    assert elapsed < 5
    assert cancelled == [True]
