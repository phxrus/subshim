"""Tests for Prometheus application metrics (1.5.0 B9a, ADR-0030)."""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import AsyncGenerator, AsyncIterator, Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

import subshim.core.config as config_module
import subshim.core.metrics as metrics_module
import subshim.services.orphan_sweep as orphan_sweep_module
import subshim.services.stream as stream_module
from subshim.core.circuit_breaker import (
    CircuitBreakerRegistry,
    CircuitOpenError,
    call_provider,
)
from subshim.core.config import Settings
from subshim.core.metrics import (
    Metrics,
    configure_metrics,
    get_metrics,
    reset_metrics,
    use_metrics,
)
from subshim.core.models import StreamHandle, Track
from subshim.core.provider import MusicProvider, ProviderRegistry
from subshim.services.orphan_sweep import OrphanSweeper
from subshim.services.stream import (
    DownloadValidationError,
    InsufficientSpaceError,
    StreamService,
)
from subshim.storage.sqlite import SQLiteTrackIndex

AUDIO = b"audio-bytes" * 32


@pytest.fixture(autouse=True)
def _fresh_metrics() -> Generator[None, None, None]:
    reset_metrics()
    yield
    reset_metrics()


def _settings(tmp_path: Path, observability: dict[str, Any] | None = None) -> Settings:
    data: dict[str, Any] = {
        "upstreams": [{"name": "test", "type": "local", "default": True}],
        "clients": [{"username": "u", "password": "p"}],
        "storage": {"sqlite_path": str(tmp_path / "library.db")},
    }
    if observability is not None:
        data["observability"] = observability
    return Settings.model_validate(data)


def _client(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    observability: dict[str, Any] | None = None,
) -> tuple[TestClient, Metrics, Any]:
    settings = _settings(tmp_path, observability)
    monkeypatch.setattr(config_module, "settings", settings)
    from subshim.api.main import create_app

    app = create_app()
    return TestClient(app), app.state.metrics, app


def test_metrics_facade_normalizes_labels_and_records_families() -> None:
    metrics = Metrics(enabled=True)

    metrics.observe_http_request(
        method="BREW", route="", status=999, duration_seconds=-1
    )
    metrics.observe_provider_request(
        provider="",
        operation="secret/op?url=https://example.test",
        outcome="unknown",
        duration_seconds=0.0,
    )
    metrics.download_started()
    metrics.download_finished(
        result="unknown", bytes_downloaded=5, failure_reason="raw-reason"
    )
    metrics.download_swept("weird")

    registry = metrics.registry
    assert registry is not None
    assert (
        registry.get_sample_value(
            "subshim_http_requests_total",
            {"method": "OTHER", "route": "unmatched", "status": "other"},
        )
        == 1.0
    )
    assert (
        registry.get_sample_value(
            "subshim_provider_requests_total",
            {"provider": "unknown", "operation": "other", "outcome": "error"},
        )
        == 1.0
    )
    assert (
        registry.get_sample_value("subshim_downloads_total", {"result": "failed"})
        == 1.0
    )
    assert (
        registry.get_sample_value(
            "subshim_download_failures_total", {"reason": "other"}
        )
        == 1.0
    )
    assert (
        registry.get_sample_value(
            "subshim_downloaded_bytes_total", {"result": "failed"}
        )
        == 5.0
    )
    assert (
        registry.get_sample_value("subshim_downloads_swept_total", {"kind": ".part"})
        == 1.0
    )
    assert registry.get_sample_value("subshim_downloads_active", {}) == 0.0


def test_metrics_view_disabled_is_noop() -> None:
    metrics = Metrics(enabled=False)

    metrics.observe_http_request(
        method="GET", route="/health", status=200, duration_seconds=0.1
    )
    metrics.observe_provider_request(
        provider="p", operation="search", outcome="success", duration_seconds=0.1
    )
    metrics.download_started()
    metrics.download_finished(result="promoted", bytes_downloaded=10)
    metrics.download_swept(".part")

    assert metrics.registry is None
    assert metrics.render() == b""


def test_metrics_facade_swallows_update_and_render_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    metrics = Metrics(enabled=True)

    class _Boom:
        def labels(self, **kwargs: Any) -> Any:
            raise RuntimeError("collector exploded")

    monkeypatch.setattr(metrics, "http_requests", _Boom())
    metrics.observe_http_request(
        method="GET", route="/health", status=200, duration_seconds=0.1
    )

    def _render_boom(registry: Any) -> bytes:
        raise RuntimeError("render exploded")

    monkeypatch.setattr(metrics_module, "generate_latest", _render_boom)
    assert metrics.render() == b""


def test_get_metrics_lazy_configure_and_reset() -> None:
    first = get_metrics()
    assert first.enabled is True
    assert get_metrics() is first

    disabled = configure_metrics(enabled=False)
    assert disabled.enabled is False
    assert get_metrics() is disabled

    reset_metrics()
    fresh = get_metrics()
    assert fresh is not first
    assert fresh.enabled is True


def test_metrics_endpoint_enabled_has_defaults_and_excludes_scrape(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, app_metrics, app = _client(monkeypatch, tmp_path)

    @app.get("/items/{item_id}")  # type: ignore[untyped-decorator]
    async def _item(item_id: str) -> dict[str, str]:
        return {"item_id": item_id}

    assert client.get("/health").status_code == 200
    assert client.get("/items/secret-id?token=supersecret").status_code == 200
    assert client.get("/definitely-missing?token=raw-secret").status_code == 404
    response = client.get("/metrics")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    body = response.text
    expected_names = [
        "python_info",
        "python_gc_objects_collected_total",
        "subshim_http_requests_total",
        "subshim_http_request_duration_seconds",
        "subshim_provider_requests_total",
        "subshim_provider_request_duration_seconds",
        "subshim_downloads_total",
        "subshim_download_failures_total",
        "subshim_downloaded_bytes_total",
        "subshim_downloads_active",
        "subshim_downloads_swept_total",
    ]
    if sys.platform != "win32":
        expected_names.append("process_cpu_seconds_total")
    for name in expected_names:
        assert name in body
    assert "secret-id" not in body
    assert "supersecret" not in body
    assert "raw-secret" not in body
    assert 'route="/metrics"' not in body

    registry = app_metrics.registry
    assert registry is not None
    assert (
        registry.get_sample_value(
            "subshim_http_requests_total",
            {"method": "GET", "route": "/health", "status": "200"},
        )
        == 1.0
    )
    assert (
        registry.get_sample_value(
            "subshim_http_requests_total",
            {"method": "GET", "route": "/items/{item_id}", "status": "200"},
        )
        == 1.0
    )
    assert (
        registry.get_sample_value(
            "subshim_http_requests_total",
            {"method": "GET", "route": "unmatched", "status": "404"},
        )
        == 1.0
    )
    assert (
        registry.get_sample_value(
            "subshim_http_requests_total",
            {"method": "GET", "route": "/metrics", "status": "200"},
        )
        is None
    )
    assert (
        registry.get_sample_value(
            "subshim_http_request_duration_seconds_count",
            {"method": "GET", "route": "/health"},
        )
        == 1.0
    )


def test_metrics_endpoint_disabled_returns_404(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, app_metrics, _app = _client(
        monkeypatch, tmp_path, {"metrics_enabled": False}
    )

    assert app_metrics.enabled is False
    assert client.get("/metrics").status_code == 404
    assert client.get("/health").status_code == 200


def test_app_instances_have_isolated_registries_and_context_binding(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    settings = _settings(tmp_path)
    monkeypatch.setattr(config_module, "settings", settings)
    from subshim.api.main import create_app

    app1 = create_app()
    first = app1.state.metrics
    app2 = create_app()
    second = app2.state.metrics
    assert first is not second

    client1 = TestClient(app1)
    client2 = TestClient(app2)
    assert client1.get("/health").status_code == 200
    assert client1.get("/health").status_code == 200
    assert client2.get("/health").status_code == 200

    assert (
        first.registry.get_sample_value(
            "subshim_http_requests_total",
            {"method": "GET", "route": "/health", "status": "200"},
        )
        == 2.0
    )
    assert (
        second.registry.get_sample_value(
            "subshim_http_requests_total",
            {"method": "GET", "route": "/health", "status": "200"},
        )
        == 1.0
    )
    with use_metrics(first):
        assert get_metrics() is first
    assert get_metrics() is second


def test_custom_metrics_path_is_served_and_excluded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, app_metrics, _app = _client(
        monkeypatch, tmp_path, {"metrics_path": "/custom-metrics"}
    )

    assert client.get("/metrics").status_code == 404
    assert client.get("/health").status_code == 200
    response = client.get("/custom-metrics")
    assert response.status_code == 200
    assert 'route="/custom-metrics"' not in response.text
    registry = app_metrics.registry
    assert registry is not None
    assert (
        registry.get_sample_value(
            "subshim_http_requests_total",
            {"method": "GET", "route": "/custom-metrics", "status": "200"},
        )
        is None
    )


def test_http_metrics_failure_does_not_break_requests(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, app_metrics, _app = _client(monkeypatch, tmp_path)

    def _boom(**kwargs: Any) -> None:
        raise RuntimeError("metrics update exploded")

    monkeypatch.setattr(app_metrics, "observe_http_request", _boom)
    assert client.get("/health").status_code == 200


def test_http_exception_is_counted_once_as_500(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    settings = _settings(tmp_path)
    monkeypatch.setattr(config_module, "settings", settings)
    from subshim.api.main import create_app

    app = create_app()
    app_metrics = app.state.metrics

    @app.get("/boom/{secret}")
    async def _boom(secret: str) -> dict[str, str]:
        raise RuntimeError(f"failed for {secret}")

    client = TestClient(app, raise_server_exceptions=False)
    assert client.get("/boom/top-secret").status_code == 500

    registry = app_metrics.registry
    assert registry is not None
    assert (
        registry.get_sample_value(
            "subshim_http_requests_total",
            {"method": "GET", "route": "/boom/{secret}", "status": "500"},
        )
        == 1.0
    )
    assert (
        registry.get_sample_value(
            "subshim_http_request_duration_seconds_count",
            {"method": "GET", "route": "/boom/{secret}"},
        )
        == 1.0
    )
    assert "top-secret" not in app_metrics.render().decode()


def test_metrics_endpoint_failure_does_not_raise(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, app_metrics, _app = _client(monkeypatch, tmp_path)

    def _boom() -> bytes:
        raise RuntimeError("endpoint render exploded")

    monkeypatch.setattr(app_metrics, "render", _boom)
    response = client.get("/metrics")
    assert response.status_code == 200
    assert response.content == b""


class _Provider:
    id = "p"
    base_url = "http://p.example"

    def __init__(self, behavior: str) -> None:
        self.behavior = behavior

    async def get_track(self, track_id: str) -> Track | None:
        if self.behavior == "success":
            return Track(id=track_id, provider=self.id, title="T", artist="A")
        if self.behavior == "cancelled":
            raise asyncio.CancelledError
        if self.behavior == "timeout":
            raise TimeoutError("slow")
        if self.behavior == "error":
            raise ValueError("upstream failure")
        if self.behavior == "network":
            raise ConnectionError("upstream down")
        raise RuntimeError("unexpected behavior")

    async def custom_secret_operation(self, track_id: str) -> str:
        return f"ok:{track_id}"


class _NoIdProvider(_Provider):
    id = ""


def _breaker_registry() -> Any:
    return SimpleNamespace(
        breaker_registry=CircuitBreakerRegistry(
            enabled=True,
            failure_threshold=1,
            cooldown_seconds=60.0,
        )
    )


@pytest.mark.parametrize(
    ("behavior", "outcome"),
    [
        ("success", "success"),
        ("error", "error"),
        ("timeout", "timeout"),
        ("cancelled", "cancelled"),
    ],
)
async def test_provider_call_outcomes_are_counted(behavior: str, outcome: str) -> None:
    configure_metrics(enabled=True)
    provider = _Provider(behavior)
    registry = _breaker_registry()
    expected: type[BaseException] | None = {
        "error": ValueError,
        "timeout": TimeoutError,
        "cancelled": asyncio.CancelledError,
    }.get(behavior)

    if expected is None:
        result = await call_provider(registry, provider, "get_track", "p:1")
        assert isinstance(result, Track)
    else:
        with pytest.raises(expected):
            await call_provider(registry, provider, "get_track", "p:1")

    metrics = get_metrics()
    assert metrics.registry is not None
    assert (
        metrics.registry.get_sample_value(
            "subshim_provider_requests_total",
            {"provider": "p", "operation": "get_track", "outcome": outcome},
        )
        == 1.0
    )
    assert (
        metrics.registry.get_sample_value(
            "subshim_provider_request_duration_seconds_count",
            {"provider": "p", "operation": "get_track"},
        )
        == 1.0
    )


async def test_provider_circuit_open_outcome() -> None:
    configure_metrics(enabled=True)
    provider = _Provider("network")
    registry = _breaker_registry()

    with pytest.raises(ConnectionError):
        await call_provider(registry, provider, "get_track", "p:1")
    with pytest.raises(CircuitOpenError):
        await call_provider(registry, provider, "get_track", "p:1")

    metrics = get_metrics()
    assert metrics.registry is not None
    assert (
        metrics.registry.get_sample_value(
            "subshim_provider_requests_total",
            {"provider": "p", "operation": "get_track", "outcome": "error"},
        )
        == 1.0
    )
    assert (
        metrics.registry.get_sample_value(
            "subshim_provider_requests_total",
            {"provider": "p", "operation": "get_track", "outcome": "circuit_open"},
        )
        == 1.0
    )


async def test_provider_operation_allowlist_and_missing_id() -> None:
    configure_metrics(enabled=True)
    provider = _NoIdProvider("success")
    registry = _breaker_registry()

    await call_provider(registry, provider, "custom_secret_operation", "secret-id")

    metrics = get_metrics()
    assert metrics.registry is not None
    assert (
        metrics.registry.get_sample_value(
            "subshim_provider_requests_total",
            {"provider": "unknown", "operation": "other", "outcome": "success"},
        )
        == 1.0
    )
    exposition = metrics.render().decode()
    assert "secret-id" not in exposition
    assert "custom_secret_operation" not in exposition


def _handle(data: bytes, content_length: int | None) -> StreamHandle:
    async def gen() -> AsyncIterator[bytes]:
        yield data

    return StreamHandle(gen(), "audio/flac", content_length)


@pytest.fixture
async def download_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[tuple[Settings, SQLiteTrackIndex, MagicMock, StreamService], None]:
    settings = Settings.model_validate(
        {
            "upstreams": [{"name": "test", "type": "local", "default": True}],
            "clients": [{"username": "u", "password": "p"}],
            "storage": {"sqlite_path": str(tmp_path / "library.db")},
            "download": {
                "enabled": True,
                "downloads_dir": str(tmp_path / "downloads"),
                "persisted_dir": str(tmp_path / "persisted"),
            },
            "path_template": "{artist}/{title}",
            "tagging": {"enabled": False},
        }
    )
    monkeypatch.setattr(config_module, "settings", settings)
    storage = SQLiteTrackIndex(settings.storage.sqlite_path)
    await storage.initialize()
    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"
    provider.get_track = AsyncMock(
        return_value=Track(id="mock:1", provider="mock", title="T", artist="A")
    )
    provider.open_stream = AsyncMock()
    provider.close = AsyncMock()
    registry = ProviderRegistry()
    registry.register(provider)
    service = StreamService(registry, storage)
    configure_metrics(enabled=True)
    yield settings, storage, provider, service
    await service.aclose()
    await storage.close()


async def test_download_promoted_bytes_active_and_cache_hit(
    download_env: tuple[Settings, SQLiteTrackIndex, MagicMock, StreamService],
) -> None:
    _settings, _storage, provider, service = download_env
    provider.open_stream.return_value = _handle(AUDIO, len(AUDIO))

    mapping = await service.download_track("mock:1")
    assert mapping.local_path == "A/T.mp3"

    metrics = get_metrics()
    assert metrics.registry is not None
    assert (
        metrics.registry.get_sample_value(
            "subshim_downloads_total", {"result": "promoted"}
        )
        == 1.0
    )
    assert metrics.registry.get_sample_value(
        "subshim_downloaded_bytes_total", {"result": "promoted"}
    ) == float(len(AUDIO))
    assert metrics.registry.get_sample_value("subshim_downloads_active", {}) == 0.0
    assert (
        metrics.registry.get_sample_value(
            "subshim_provider_requests_total",
            {"provider": "mock", "operation": "get_track", "outcome": "success"},
        )
        == 1.0
    )
    assert (
        metrics.registry.get_sample_value(
            "subshim_provider_requests_total",
            {"provider": "mock", "operation": "open_stream", "outcome": "success"},
        )
        == 1.0
    )

    again = await service.download_track("mock:1")
    assert again.local_path == "A/T.mp3"
    assert (
        metrics.registry.get_sample_value(
            "subshim_downloads_total", {"result": "promoted"}
        )
        == 1.0
    )


async def test_download_validation_failure_metrics(
    download_env: tuple[Settings, SQLiteTrackIndex, MagicMock, StreamService],
) -> None:
    _settings, _storage, provider, service = download_env
    provider.open_stream.return_value = _handle(AUDIO, len(AUDIO) + 50)

    with pytest.raises(DownloadValidationError):
        await service.download_track("mock:1")

    metrics = get_metrics()
    assert metrics.registry is not None
    assert (
        metrics.registry.get_sample_value(
            "subshim_downloads_total", {"result": "validation_failed"}
        )
        == 1.0
    )
    assert (
        metrics.registry.get_sample_value(
            "subshim_download_failures_total",
            {"reason": "validation_content_length_mismatch"},
        )
        == 1.0
    )
    assert metrics.registry.get_sample_value(
        "subshim_downloaded_bytes_total", {"result": "validation_failed"}
    ) == float(len(AUDIO))
    assert metrics.registry.get_sample_value("subshim_downloads_active", {}) == 0.0


async def test_download_empty_validation_failure_metrics(
    download_env: tuple[Settings, SQLiteTrackIndex, MagicMock, StreamService],
) -> None:
    _settings, _storage, provider, service = download_env
    provider.open_stream.return_value = _handle(b"", 0)

    with pytest.raises(DownloadValidationError):
        await service.download_track("mock:1")

    metrics = get_metrics()
    assert metrics.registry is not None
    assert (
        metrics.registry.get_sample_value(
            "subshim_downloads_total", {"result": "validation_failed"}
        )
        == 1.0
    )
    assert (
        metrics.registry.get_sample_value(
            "subshim_download_failures_total", {"reason": "validation_empty"}
        )
        == 1.0
    )
    assert (
        metrics.registry.get_sample_value(
            "subshim_downloaded_bytes_total", {"result": "validation_failed"}
        )
        is None
    )
    assert metrics.registry.get_sample_value("subshim_downloads_active", {}) == 0.0


async def test_download_refused_space_metrics(
    monkeypatch: pytest.MonkeyPatch,
    download_env: tuple[Settings, SQLiteTrackIndex, MagicMock, StreamService],
) -> None:
    _settings, _storage, _provider, service = download_env
    monkeypatch.setattr(stream_module, "_has_min_free_space", lambda *a, **k: False)

    with pytest.raises(InsufficientSpaceError):
        await service.download_track("mock:1")

    metrics = get_metrics()
    assert metrics.registry is not None
    assert (
        metrics.registry.get_sample_value(
            "subshim_downloads_total", {"result": "refused_space"}
        )
        == 1.0
    )
    assert (
        metrics.registry.get_sample_value(
            "subshim_download_failures_total", {"reason": "insufficient_space"}
        )
        == 1.0
    )
    assert (
        metrics.registry.get_sample_value(
            "subshim_downloaded_bytes_total", {"result": "refused_space"}
        )
        is None
    )
    assert metrics.registry.get_sample_value("subshim_downloads_active", {}) == 0.0


@pytest.mark.parametrize(
    ("factory", "expected", "result", "reason"),
    [
        (lambda: CircuitOpenError("open"), CircuitOpenError, "failed", "circuit_open"),
        (lambda: TimeoutError("slow"), TimeoutError, "failed", "timeout"),
        (lambda: OSError("disk"), OSError, "failed", "io"),
        (
            lambda: RuntimeError("boom"),
            RuntimeError,
            "failed",
            "upstream_error",
        ),
        (
            lambda: asyncio.CancelledError(),
            asyncio.CancelledError,
            "cancelled",
            "cancelled",
        ),
    ],
)
async def test_download_failure_outcomes(
    monkeypatch: pytest.MonkeyPatch,
    download_env: tuple[Settings, SQLiteTrackIndex, MagicMock, StreamService],
    factory: Any,
    expected: type[BaseException],
    result: str,
    reason: str,
) -> None:
    _settings, _storage, _provider, service = download_env
    exc = factory()

    async def _boom(*args: Any, **kwargs: Any) -> Any:
        raise exc

    monkeypatch.setattr(stream_module, "call_provider", _boom)
    with pytest.raises(expected):
        await service.download_track("mock:1")

    metrics = get_metrics()
    assert metrics.registry is not None
    assert (
        metrics.registry.get_sample_value("subshim_downloads_total", {"result": result})
        == 1.0
    )
    assert (
        metrics.registry.get_sample_value(
            "subshim_download_failures_total", {"reason": reason}
        )
        == 1.0
    )
    assert metrics.registry.get_sample_value("subshim_downloads_active", {}) == 0.0


async def test_download_active_gauge_during_attempt(
    download_env: tuple[Settings, SQLiteTrackIndex, MagicMock, StreamService],
) -> None:
    _settings, _storage, provider, service = download_env
    entered = asyncio.Event()
    release = asyncio.Event()

    async def _slow_get_track(track_id: str) -> Track:
        entered.set()
        await release.wait()
        return Track(id=track_id, provider="mock", title="T", artist="A")

    provider.get_track = AsyncMock(side_effect=_slow_get_track)
    provider.open_stream.return_value = _handle(AUDIO, len(AUDIO))

    task = asyncio.create_task(service.download_track("mock:1"))
    await entered.wait()
    metrics = get_metrics()
    assert metrics.registry is not None
    assert metrics.registry.get_sample_value("subshim_downloads_active", {}) == 1.0
    release.set()
    await task
    assert metrics.registry.get_sample_value("subshim_downloads_active", {}) == 0.0


async def test_download_metrics_failure_does_not_break_download(
    monkeypatch: pytest.MonkeyPatch,
    download_env: tuple[Settings, SQLiteTrackIndex, MagicMock, StreamService],
) -> None:
    _settings, _storage, provider, service = download_env
    provider.open_stream.return_value = _handle(AUDIO, len(AUDIO))
    metrics = get_metrics()

    def _boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("metrics update exploded")

    monkeypatch.setattr(metrics, "download_started", _boom)
    monkeypatch.setattr(metrics, "download_finished", _boom)
    mapping = await service.download_track("mock:1")
    assert mapping.local_path == "A/T.mp3"


def _touch_old(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"data")
    ts = (datetime.now(UTC) - timedelta(seconds=200_000)).timestamp()
    os.utime(path, (ts, ts))


async def test_orphan_sweep_records_kinds(tmp_path: Path) -> None:
    configure_metrics(enabled=True)
    downloads = tmp_path / "downloads"
    part = downloads / "A" / "Title.flac.part"
    tagging = downloads / "A" / "Title.tagging.flac"
    _touch_old(part)
    _touch_old(tagging)

    result = await OrphanSweeper(downloads, max_age_seconds=60).sweep()

    assert result["removed"] == sorted([str(part), str(tagging)])
    metrics = get_metrics()
    assert metrics.registry is not None
    assert (
        metrics.registry.get_sample_value(
            "subshim_downloads_swept_total", {"kind": ".part"}
        )
        == 1.0
    )
    assert (
        metrics.registry.get_sample_value(
            "subshim_downloads_swept_total", {"kind": ".tagging"}
        )
        == 1.0
    )


async def test_orphan_sweep_metrics_failure_does_not_block(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    downloads = tmp_path / "downloads"
    part = downloads / "Old.flac.part"
    _touch_old(part)

    def _boom() -> Any:
        raise RuntimeError("metrics unavailable")

    monkeypatch.setattr(orphan_sweep_module, "get_metrics", _boom)
    result = await OrphanSweeper(downloads, max_age_seconds=60).sweep()
    assert result["removed"] == [str(part)]
    assert not part.exists()


# --- B9b families: normalizers ---


def test_normalize_cache_kind_unknown_maps_to_unknown() -> None:
    from subshim.core.metadata_allowlist import NEGATIVE_CACHE_OPERATIONS
    from subshim.core.metrics import (
        _normalize_cache_kind,
        _normalize_cache_operation,
    )

    valid_op = next(iter(NEGATIVE_CACHE_OPERATIONS))
    assert _normalize_cache_kind("negative") == "negative"
    assert _normalize_cache_kind("") == "unknown"
    assert _normalize_cache_kind(123) == "unknown"
    assert _normalize_cache_operation(valid_op) == valid_op
    assert _normalize_cache_operation("not-an-op") == "other"
    assert _normalize_cache_operation(42) == "other"


def test_normalize_circuit_state_unknown_maps_to_unknown() -> None:
    from subshim.core.metrics import _normalize_circuit_state

    assert _normalize_circuit_state("closed") == "closed"
    assert _normalize_circuit_state("open") == "open"
    assert _normalize_circuit_state("half_open") == "half_open"
    assert _normalize_circuit_state("") == "unknown"
    assert _normalize_circuit_state(99) == "unknown"


def test_normalize_plugin_group_and_state_unknown_maps_to_unknown() -> None:
    from subshim.core.metrics import _normalize_plugin_group, _normalize_plugin_state

    assert _normalize_plugin_group("provider") == "provider"
    assert _normalize_plugin_group("enricher") == "enricher"
    assert _normalize_plugin_group("") == "unknown"
    assert _normalize_plugin_state("loaded") == "loaded"
    assert _normalize_plugin_state("failed") == "failed"
    assert _normalize_plugin_state("skipped") == "skipped"
    assert _normalize_plugin_state("") == "unknown"


# --- B9b families: circuit breaker ---


def test_record_circuit_breaker_transition_counts_and_normalizes() -> None:
    metrics = Metrics(enabled=True)
    assert metrics.registry is not None

    metrics.record_circuit_breaker_transition(
        provider="p",
        upstream_host="example.test",
        from_state="closed",
        to_state="open",
    )
    assert (
        metrics.registry.get_sample_value(
            "subshim_circuit_breaker_transitions_total",
            {
                "provider": "p",
                "upstream_host": "example.test",
                "from": "closed",
                "to": "open",
            },
        )
        == 1.0
    )

    # Unknown circuit state normalizes to "unknown".
    metrics.record_circuit_breaker_transition(
        provider="p",
        upstream_host="example.test",
        from_state="bogus",
        to_state="bogus",
    )
    assert (
        metrics.registry.get_sample_value(
            "subshim_circuit_breaker_transitions_total",
            {
                "provider": "p",
                "upstream_host": "example.test",
                "from": "unknown",
                "to": "unknown",
            },
        )
        == 1.0
    )


def test_set_circuit_breaker_state_sets_gauge() -> None:
    metrics = Metrics(enabled=True)
    assert metrics.registry is not None

    metrics.set_circuit_breaker_state(provider="p", upstream_host="h", state="open")
    assert (
        metrics.registry.get_sample_value(
            "subshim_circuit_breaker_state",
            {"provider": "p", "upstream_host": "h"},
        )
        == 1.0
    )
    metrics.set_circuit_breaker_state(provider="p", upstream_host="h", state="closed")
    assert (
        metrics.registry.get_sample_value(
            "subshim_circuit_breaker_state",
            {"provider": "p", "upstream_host": "h"},
        )
        == 0.0
    )
    metrics.set_circuit_breaker_state(
        provider="p", upstream_host="h", state="half_open"
    )
    assert (
        metrics.registry.get_sample_value(
            "subshim_circuit_breaker_state",
            {"provider": "p", "upstream_host": "h"},
        )
        == 2.0
    )


def test_set_upstream_state_derives_from_breaker() -> None:
    metrics = Metrics(enabled=True)
    assert metrics.registry is not None

    metrics.set_upstream_state(provider="p", upstream_host="h", available=True)
    assert (
        metrics.registry.get_sample_value(
            "subshim_upstream_state", {"provider": "p", "upstream_host": "h"}
        )
        == 1.0
    )
    metrics.set_upstream_state(provider="p", upstream_host="h", available=False)
    assert (
        metrics.registry.get_sample_value(
            "subshim_upstream_state", {"provider": "p", "upstream_host": "h"}
        )
        == 0.0
    )


# --- B9b families: singleflight + negative cache ---


def test_record_singleflight_coalesced_counts_follower_only() -> None:
    metrics = Metrics(enabled=True)
    assert metrics.registry is not None

    metrics.record_singleflight_coalesced(operation="search")
    metrics.record_singleflight_coalesced(operation="search")
    assert (
        metrics.registry.get_sample_value(
            "subshim_singleflight_coalesced_total", {"operation": "search"}
        )
        == 2.0
    )


def test_record_cache_hit_and_miss_by_kind_and_operation() -> None:
    metrics = Metrics(enabled=True)
    assert metrics.registry is not None

    metrics.record_cache_hit(cache="negative", operation="search")
    metrics.record_cache_miss(cache="negative", operation="get_track")
    assert (
        metrics.registry.get_sample_value(
            "subshim_cache_hits_total", {"cache": "negative", "operation": "search"}
        )
        == 1.0
    )
    assert (
        metrics.registry.get_sample_value(
            "subshim_cache_misses_total",
            {"cache": "negative", "operation": "get_track"},
        )
        == 1.0
    )


def test_set_negative_cache_entries_gauge() -> None:
    metrics = Metrics(enabled=True)
    assert metrics.registry is not None

    metrics.set_negative_cache_entries(count=3)
    assert (
        metrics.registry.get_sample_value("subshim_negative_cache_entries", {}) == 3.0
    )
    metrics.set_negative_cache_entries(count=7)
    assert (
        metrics.registry.get_sample_value("subshim_negative_cache_entries", {}) == 7.0
    )


# --- B9b families: plugin load metrics ---


def test_record_plugin_load_counts_outcomes() -> None:
    metrics = Metrics(enabled=True)
    assert metrics.registry is not None

    metrics.record_plugin_load(group="provider", state="loaded")
    metrics.record_plugin_load(group="provider", state="failed")
    metrics.record_plugin_load(group="enricher", state="skipped")
    assert (
        metrics.registry.get_sample_value(
            "subshim_plugin_load_total", {"group": "provider", "state": "loaded"}
        )
        == 1.0
    )
    assert (
        metrics.registry.get_sample_value(
            "subshim_plugin_load_total", {"group": "provider", "state": "failed"}
        )
        == 1.0
    )
    assert (
        metrics.registry.get_sample_value(
            "subshim_plugin_load_total", {"group": "enricher", "state": "skipped"}
        )
        == 1.0
    )


def test_set_plugin_loaded_gauge_takes_count() -> None:
    metrics = Metrics(enabled=True)
    assert metrics.registry is not None

    metrics.set_plugin_loaded(group="provider", state="loaded", count=2)
    assert (
        metrics.registry.get_sample_value(
            "subshim_plugins_loaded", {"group": "provider", "state": "loaded"}
        )
        == 2.0
    )
    metrics.set_plugin_loaded(group="provider", state="loaded", count=5)
    assert (
        metrics.registry.get_sample_value(
            "subshim_plugins_loaded", {"group": "provider", "state": "loaded"}
        )
        == 5.0
    )


# --- B9b families: disabled metrics are no-op ---


def test_b9b_families_disabled_are_noop() -> None:
    metrics = Metrics(enabled=False)
    assert metrics.render() == b""

    # None of these should raise when disabled.
    metrics.record_circuit_breaker_transition(
        provider="p", upstream_host="h", from_state="closed", to_state="open"
    )
    metrics.set_circuit_breaker_state(provider="p", upstream_host="h", state="open")
    metrics.set_upstream_state(provider="p", upstream_host="h", available=True)
    metrics.record_singleflight_coalesced(operation="artist_search")
    metrics.record_cache_hit(cache="negative", operation="artist_search")
    metrics.record_cache_miss(cache="negative", operation="artist_search")
    metrics.set_negative_cache_entries(count=3)
    metrics.record_plugin_load(group="provider", state="loaded")
    metrics.set_plugin_loaded(group="provider", state="loaded", count=1)


# --- B9b families: metric failures never change behavior ---


def test_b9b_metric_failure_isolation_does_not_crash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    metrics = Metrics(enabled=True)

    class _Boom:
        def labels(self, *args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("collector exploded")

    monkeypatch.setattr(metrics, "circuit_breaker_transitions", _Boom())
    monkeypatch.setattr(metrics, "circuit_breaker_state", _Boom())
    monkeypatch.setattr(metrics, "upstream_state", _Boom())
    monkeypatch.setattr(metrics, "singleflight_coalesced", _Boom())
    monkeypatch.setattr(metrics, "cache_hits", _Boom())
    monkeypatch.setattr(metrics, "cache_misses", _Boom())
    monkeypatch.setattr(metrics, "negative_cache_entries", _Boom())
    monkeypatch.setattr(metrics, "plugins_loaded", _Boom())
    monkeypatch.setattr(metrics, "plugin_load_total", _Boom())

    # Every call must survive despite broken collectors.
    metrics.record_circuit_breaker_transition(
        provider="p", upstream_host="h", from_state="closed", to_state="open"
    )
    metrics.set_circuit_breaker_state(provider="p", upstream_host="h", state="open")
    metrics.set_upstream_state(provider="p", upstream_host="h", available=True)
    metrics.record_singleflight_coalesced(operation="artist_search")
    metrics.record_cache_hit(cache="negative", operation="artist_search")
    metrics.record_cache_miss(cache="negative", operation="artist_search")
    metrics.set_negative_cache_entries(count=3)
    metrics.record_plugin_load(group="provider", state="loaded")
    metrics.set_plugin_loaded(group="provider", state="loaded", count=1)

    # Render still works.
    metrics.render()
