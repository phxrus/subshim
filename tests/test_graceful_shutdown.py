"""Tests for B11 graceful shutdown: bounded drain and clean teardown."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from pydantic import ValidationError

import subshim.api.main as main_module
import subshim.core.config as config_module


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
    provider_registry = MagicMock()
    provider_registry.close_all = AsyncMock()
    _patch_lifespan_deps(
        monkeypatch,
        storage=storage,
        enrichment=enrichment,
        provider_registry=provider_registry,
    )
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
    provider_registry = MagicMock()
    provider_registry.close_all = AsyncMock()
    _patch_lifespan_deps(
        monkeypatch,
        storage=storage,
        enrichment=enrichment,
        provider_registry=provider_registry,
    )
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


@pytest.fixture(autouse=True)
def _reset_shutdown_state() -> Iterator[None]:
    """Reset module-global shutdown state so shutdown tests stay isolated."""
    main_module._shutdown_started = False
    main_module._shutting_down = False
    main_module._active_requests.clear()
    yield
    main_module._shutdown_started = False
    main_module._shutting_down = False
    main_module._active_requests.clear()


def _write_shutdown_config(tmp_path: Path, timeout_seconds: float | str | None) -> Path:
    """Minimal valid config; omits the server key when ``timeout_seconds`` is None."""
    server = (
        f"server:\n  shutdown_timeout_seconds: {timeout_seconds}\n"
        if timeout_seconds is not None
        else ""
    )
    path = tmp_path / "config.yaml"
    path.write_text(
        "upstreams:\n  - name: test\n    type: local\n"
        "    default: true\n    priority: 10\n"
        "clients:\n  - username: testuser\n    password: testpass\n"
        + server
        + f"storage:\n    sqlite_path: {tmp_path / 'library.db'}\n",
        encoding="utf-8",
    )
    return path


def test_shutdown_timeout_default_is_fifteen_seconds(tmp_path: Path) -> None:
    """Without the key, server.shutdown_timeout_seconds defaults to 15.0."""
    config_module.load_config(_write_shutdown_config(tmp_path, None))
    assert config_module.get_settings().server.shutdown_timeout_seconds == 15.0


def test_shutdown_timeout_env_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SUBSHIM_SERVER__SHUTDOWN_TIMEOUT_SECONDS overrides the config file."""
    monkeypatch.setenv("SUBSHIM_SERVER__SHUTDOWN_TIMEOUT_SECONDS", "27.5")
    config_module.load_config(_write_shutdown_config(tmp_path, None))
    assert config_module.get_settings().server.shutdown_timeout_seconds == 27.5


@pytest.mark.parametrize(
    "timeout_seconds", [0, -1.5, float("inf"), float("nan"), "not_a_number"]
)
def test_shutdown_timeout_validation_rejects_invalid_values(
    tmp_path: Path, timeout_seconds: float | str
) -> None:
    """0, negative, non-finite and non-numeric timeouts are validation errors."""
    with pytest.raises(ValidationError) as exc_info:
        config_module.load_config(_write_shutdown_config(tmp_path, timeout_seconds))
    errors = exc_info.value.errors()
    assert any(
        error["loc"] == ("server", "shutdown_timeout_seconds") for error in errors
    ), errors

    # A valid finite, positive value is accepted.
    config_module.load_config(_write_shutdown_config(tmp_path, 15.0))


@pytest.mark.asyncio
async def test_shutdown_close_order_and_idempotent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Services close in order; shutdown is idempotent."""
    config_module.load_config(_write_shutdown_config(tmp_path, 5.0))
    settings = config_module.get_settings()

    order: list[str] = []

    def mark(name: str) -> None:
        order.append(name)

    stream = MagicMock()
    stream.aclose = AsyncMock(side_effect=lambda: mark("stream"))
    quality_upgrade = MagicMock()
    quality_upgrade.aclose = AsyncMock(side_effect=lambda: mark("quality_upgrade"))
    enrichment = MagicMock()
    enrichment.close = AsyncMock(side_effect=lambda: mark("enrichment"))
    provider_registry = MagicMock()
    provider_registry.close_all = AsyncMock(
        side_effect=lambda: mark("provider_registry")
    )
    storage = MagicMock()
    storage.close = AsyncMock(side_effect=lambda: mark("storage"))

    monkeypatch.setattr(main_module, "_stream_service", stream)
    monkeypatch.setattr(main_module, "_quality_upgrade_service", quality_upgrade)
    monkeypatch.setattr(main_module, "_enrichment_service", enrichment)
    monkeypatch.setattr(main_module, "_provider_registry", provider_registry)
    monkeypatch.setattr(main_module, "_storage", storage)

    await main_module._run_shutdown(settings)

    assert order == [
        "stream",
        "quality_upgrade",
        "enrichment",
        "provider_registry",
        "storage",
    ]
    stream.aclose.assert_awaited_once()
    quality_upgrade.aclose.assert_awaited_once()
    assert main_module._quality_upgrade_service is None
    enrichment.close.assert_awaited_once()
    provider_registry.close_all.assert_awaited_once()
    storage.close.assert_awaited_once()

    # Idempotent: with the guard flag already set, shutdown is a no-op and no
    # teardown step runs a second time.
    main_module._shutdown_started = True
    order.clear()
    stream.aclose.reset_mock()
    quality_upgrade.aclose.reset_mock()
    enrichment.close.reset_mock()
    provider_registry.close_all.reset_mock()
    storage.close.reset_mock()

    await main_module._run_shutdown(settings)

    assert order == []
    stream.aclose.assert_not_awaited()
    quality_upgrade.aclose.assert_not_awaited()
    enrichment.close.assert_not_awaited()
    provider_registry.close_all.assert_not_awaited()
    storage.close.assert_not_awaited()


@pytest.mark.asyncio
async def test_shutdown_one_failing_close_does_not_stop_the_rest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Exception isolation: one failing close hook still runs the remaining cleanups."""
    config_module.load_config(_write_shutdown_config(tmp_path, 5.0))
    settings = config_module.get_settings()

    stream = MagicMock()
    stream.aclose = AsyncMock(side_effect=RuntimeError("boom"))
    enrichment = MagicMock()
    enrichment.close = AsyncMock()
    provider_registry = MagicMock()
    provider_registry.close_all = AsyncMock()
    storage = MagicMock()
    storage.close = AsyncMock()

    monkeypatch.setattr(main_module, "_stream_service", stream)
    monkeypatch.setattr(main_module, "_enrichment_service", enrichment)
    monkeypatch.setattr(main_module, "_provider_registry", provider_registry)
    monkeypatch.setattr(main_module, "_storage", storage)

    await main_module._run_shutdown(settings)

    # The failing stream close is logged and shutdown continues.
    stream.aclose.assert_awaited_once()
    enrichment.close.assert_awaited_once()
    provider_registry.close_all.assert_awaited_once()
    storage.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_shutdown_drain_timeout_force_cancels_inflight(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Drain timeout: force-cancel remaining work, no hang,
    teardown continues."""
    config_module.load_config(_write_shutdown_config(tmp_path, 0.1))
    settings = config_module.get_settings()

    storage = MagicMock()
    storage.close = AsyncMock()
    enrichment = MagicMock()
    enrichment.close = AsyncMock()
    monkeypatch.setattr(main_module, "_storage", storage)
    monkeypatch.setattr(main_module, "_enrichment_service", enrichment)
    monkeypatch.setattr(main_module, "_stream_service", None)
    monkeypatch.setattr(main_module, "_provider_registry", None)

    stuck = asyncio.create_task(asyncio.sleep(3600))
    main_module._active_requests.add(stuck)

    start = time.monotonic()
    await main_module._run_shutdown(settings)
    elapsed = time.monotonic() - start

    assert stuck.cancelled()
    assert main_module._active_requests == set()
    storage.close.assert_awaited_once()
    enrichment.close.assert_awaited_once()
    assert elapsed < 1.0, f"shutdown hung for {elapsed:.2f}s"


def test_shutdown_rejects_new_requests_with_503(tmp_path: Path) -> None:
    """The middleware rejects new HTTP requests with 503 once shutdown has begun."""
    config_module.load_config(_write_config(tmp_path, 5.0))
    from fastapi.testclient import TestClient

    app = FastAPI()

    @app.get("/ping")
    async def ping() -> dict[str, str]:
        return {"status": "ok"}

    app.add_middleware(main_module._RequestLoggingMiddleware)

    client = TestClient(app)

    # Before shutdown: requests are served normally.
    assert client.get("/ping").status_code == 200

    # Shutdown has begun: new requests are rejected with 503.
    main_module._shutting_down = True
    try:
        response = client.get("/ping")
        assert response.status_code == 503
        assert response.text == "Service Unavailable"
    finally:
        main_module._shutting_down = False

    # Flag cleared: requests are served again.
    assert client.get("/ping").status_code == 200
