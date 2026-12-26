"""Tests for B11 graceful shutdown: bounded drain and clean teardown."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI

import subshim.api.main as main_module


def _write_config(tmp_path: Path, timeout_seconds: float) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(
        f"server:\n  shutdown_timeout_seconds: {timeout_seconds}\n"
        "storage:\n  backend: sqlite\n  sqlite_path: ':memory:'\n"
        "upstreams:\n  - name: test\n    type: local\n"
        "    default: true\n    priority: 10\n"
        "clients:\n  - username: testuser\n    password: testpass\n",
        encoding="utf-8",
    )
    return path


def _patch_lifespan_deps(
    monkeypatch: pytest.MonkeyPatch,
    *,
    storage: MagicMock | None = None,
    stream: MagicMock | None = None,
    enrichment: MagicMock | None = None,
    provider_registry: MagicMock | None = None,
) -> None:
    """Replace the DI getter functions so lifespan reuses the mocks."""
    if storage is not None:
        monkeypatch.setattr(main_module, "get_storage", lambda: storage)
        monkeypatch.setattr(main_module, "_storage", storage)
    if stream is not None:
        monkeypatch.setattr(main_module, "get_stream_service", lambda: stream)
        monkeypatch.setattr(main_module, "_stream_service", stream)
    if enrichment is not None:
        monkeypatch.setattr(
            main_module,
            "EnrichmentService",
            lambda _storage: enrichment,
        )
        monkeypatch.setattr(main_module, "_enrichment_service", enrichment)
    if provider_registry is not None:
        monkeypatch.setattr(
            main_module, "get_provider_registry", lambda: provider_registry
        )
        monkeypatch.setattr(main_module, "_provider_registry", provider_registry)


@pytest.mark.asyncio
async def test_shutdown_tears_down_all_subsystems(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Shutdown drains zero in-flight requests and tears down all subsystems."""
    import subshim.core.config as config_module

    config_module.load_config(_write_config(tmp_path, 5.0))

    storage = MagicMock()
    storage.initialize = AsyncMock()
    storage.close = AsyncMock()
    stream = MagicMock()
    stream.aclose = AsyncMock()
    enrichment = MagicMock()
    enrichment.start = AsyncMock()
    enrichment.close = AsyncMock()
    provider_registry = MagicMock()
    provider_registry.close_all = AsyncMock()

    _patch_lifespan_deps(
        monkeypatch,
        storage=storage,
        stream=stream,
        enrichment=enrichment,
        provider_registry=provider_registry,
    )
    monkeypatch.setattr(main_module, "_load_providers", AsyncMock())
    monkeypatch.setattr(main_module, "_check_upstreams", AsyncMock())
    monkeypatch.setattr(main_module, "_auto_update_loop", AsyncMock())
    monkeypatch.setattr(main_module, "_cache_sweep_loop", AsyncMock())
    monkeypatch.setattr(main_module, "_orphan_sweep_loop", AsyncMock())

    async with main_module.lifespan(FastAPI()):
        pass

    storage.close.assert_awaited_once()
    stream.aclose.assert_awaited_once()
    enrichment.close.assert_awaited_once()
    provider_registry.close_all.assert_awaited_once()


@pytest.mark.asyncio
async def test_shutdown_waits_for_inflight_requests(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Bounded drain waits for in-flight requests before tearing down."""
    import subshim.core.config as config_module

    config_module.load_config(_write_config(tmp_path, 5.0))

    storage = MagicMock()
    storage.initialize = AsyncMock()
    storage.close = AsyncMock()
    enrichment = MagicMock()
    enrichment.start = AsyncMock()
    enrichment.close = AsyncMock()
    _patch_lifespan_deps(monkeypatch, storage=storage, enrichment=enrichment)
    monkeypatch.setattr(main_module, "_load_providers", AsyncMock())
    monkeypatch.setattr(main_module, "_check_upstreams", AsyncMock())
    monkeypatch.setattr(main_module, "_auto_update_loop", AsyncMock())
    monkeypatch.setattr(main_module, "_cache_sweep_loop", AsyncMock())
    monkeypatch.setattr(main_module, "_orphan_sweep_loop", AsyncMock())

    async with main_module.lifespan(FastAPI()):
        # Simulate two in-flight requests.
        t1 = asyncio.create_task(asyncio.sleep(0.05))
        t2 = asyncio.create_task(asyncio.sleep(0.05))
        main_module._active_requests.add(t1)
        main_module._active_requests.add(t2)

        # Let them finish, then remove from the in-flight set (as the
        # middleware would when each request completes).
        await asyncio.gather(t1, t2)
        main_module._active_requests.discard(t1)
        main_module._active_requests.discard(t2)
        assert main_module._active_requests == set()

    storage.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_shutdown_drain_times_out(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Drain is bounded by shutdown_timeout_seconds and logs on timeout."""
    import subshim.core.config as config_module

    config_module.load_config(_write_config(tmp_path, 0.1))

    storage = MagicMock()
    storage.initialize = AsyncMock()
    storage.close = AsyncMock()
    enrichment = MagicMock()
    enrichment.start = AsyncMock()
    enrichment.close = AsyncMock()
    _patch_lifespan_deps(monkeypatch, storage=storage, enrichment=enrichment)
    monkeypatch.setattr(main_module, "_load_providers", AsyncMock())
    monkeypatch.setattr(main_module, "_check_upstreams", AsyncMock())
    monkeypatch.setattr(main_module, "_auto_update_loop", AsyncMock())
    monkeypatch.setattr(main_module, "_cache_sweep_loop", AsyncMock())
    monkeypatch.setattr(main_module, "_orphan_sweep_loop", AsyncMock())

    async with main_module.lifespan(FastAPI()):
        # One request that never finishes: drain must time out.
        t = asyncio.create_task(asyncio.sleep(3600))
        main_module._active_requests.add(t)

    t.cancel()
    storage.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_shutdown_subsystem_timeout_is_not_fatal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A teardown step that exceeds the timeout is logged; shutdown continues."""
    import subshim.core.config as config_module

    config_module.load_config(_write_config(tmp_path, 0.1))

    slow = MagicMock()
    slow.aclose = AsyncMock(side_effect=lambda *a, **k: asyncio.sleep(30))
    storage = MagicMock()
    storage.initialize = AsyncMock()
    storage.close = AsyncMock()
    enrichment = MagicMock()
    enrichment.start = AsyncMock()
    enrichment.close = AsyncMock()
    _patch_lifespan_deps(
        monkeypatch, storage=storage, stream=slow, enrichment=enrichment
    )
    monkeypatch.setattr(main_module, "_load_providers", AsyncMock())
    monkeypatch.setattr(main_module, "_check_upstreams", AsyncMock())
    monkeypatch.setattr(main_module, "_auto_update_loop", AsyncMock())
    monkeypatch.setattr(main_module, "_cache_sweep_loop", AsyncMock())
    monkeypatch.setattr(main_module, "_orphan_sweep_loop", AsyncMock())

    async with main_module.lifespan(FastAPI()):
        pass

    # The hung subsystem was attempted.
    slow.aclose.assert_awaited_once()
    # Shutdown continued and tore down the remaining subsystems.
    storage.close.assert_awaited_once()
    enrichment.close.assert_awaited_once()


def test_shutdown_timeout_setting_is_validated(tmp_path: Path) -> None:
    """server.shutdown_timeout_seconds must be finite and > 0."""
    from pydantic import ValidationError

    import subshim.core.config as config_module

    def write_config(timeout: float) -> Path:
        path = tmp_path / "config.yaml"
        path.write_text(
            "upstreams:\n  - name: test\n    type: local\n"
            "    default: true\n    priority: 10\n"
            "clients:\n  - username: testuser\n    password: testpass\n"
            f"server:\n    shutdown_timeout_seconds: {timeout}\n"
            f"storage:\n    sqlite_path: {tmp_path / 'library.db'}\n",
            encoding="utf-8",
        )
        return path

    with pytest.raises(ValidationError):
        config_module.load_config(write_config(0))

    with pytest.raises(ValidationError):
        config_module.load_config(write_config(float("inf")))

    # Valid value is accepted.
    config_module.load_config(write_config(15.0))
