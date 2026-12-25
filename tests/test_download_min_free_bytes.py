"""Tests for the download.min_free_bytes free-space guard (1.5.0 B1b)."""

from __future__ import annotations

import asyncio
import os
import shutil
from collections.abc import AsyncGenerator, AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError
from structlog.testing import capture_logs

import subshim.api.routes as routes_module
import subshim.core.config as config_module
from subshim.api.auth import get_current_client
from subshim.api.routers import media
from subshim.core.config import DownloadConfig, Settings
from subshim.core.models import Quality, StreamHandle, Track
from subshim.core.provider import MusicProvider, ProviderRegistry
from subshim.services.stream import InsufficientSpaceError, StreamService
from subshim.storage.sqlite import SQLiteTrackIndex

AUDIO = b"audio-bytes" * 32


def _audio() -> StreamHandle:
    async def gen() -> AsyncIterator[bytes]:
        yield AUDIO

    return StreamHandle(gen(), "audio/flac", len(AUDIO))


def _open_stream(*args: Any, **kwargs: Any) -> StreamHandle:
    return _audio()


def _track() -> Track:
    return Track(id="mock:1", provider="mock", title="T", artist="A")


def _usage(free: int) -> SimpleNamespace:
    return SimpleNamespace(total=10**12, used=0, free=free)


def _set_download(settings: Settings, **updates: Any) -> None:
    object.__setattr__(
        settings, "download", settings.download.model_copy(update=updates)
    )


async def _wait_downloads(service: StreamService) -> None:
    for _ in range(200):
        if not service._background_tasks:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("background download did not finish")


@pytest.fixture
async def env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[tuple[Any, Any, Any, Any, httpx.AsyncClient], None]:
    """Isolated settings/storage/provider/service and an HTTP client."""
    for key in [k for k in os.environ if k.startswith("SUBSHIM_")]:
        monkeypatch.delenv(key, raising=False)

    settings = config_module.Settings(
        upstreams=[{"name": "test", "type": "local", "default": True}],  # type: ignore[list-item]
        clients=[{"username": "u", "password": "p"}],  # type: ignore[list-item]
        storage={"sqlite_path": str(tmp_path / "library.db")},  # type: ignore[arg-type]
        download={
            "enabled": True,
            "downloads_dir": str(tmp_path / "downloads"),
            "persisted_dir": str(tmp_path / "persisted"),
        },  # type: ignore[arg-type]
        path_template="{artist}/{title}",
        tagging={"enabled": False},  # type: ignore[arg-type]
    )
    monkeypatch.setattr(config_module, "settings", settings)

    storage = SQLiteTrackIndex(settings.storage.sqlite_path)
    await storage.initialize()

    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"
    provider.get_track = AsyncMock(return_value=_track())
    provider.open_stream = AsyncMock(side_effect=_open_stream)
    provider.close = AsyncMock()
    registry = ProviderRegistry()
    registry.register(provider)

    service = StreamService(registry, storage)

    app = FastAPI()
    app.include_router(media.router)
    app.dependency_overrides[get_current_client] = lambda: "testuser"
    monkeypatch.setattr(routes_module, "get_stream", lambda: service)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield settings, storage, provider, service, client

    await service.aclose()
    await storage.close()


def test_min_free_bytes_defaults_to_zero() -> None:
    assert DownloadConfig().min_free_bytes == 0


def test_negative_min_free_bytes_rejected_with_key_path() -> None:
    with pytest.raises(ValidationError, match="download.min_free_bytes"):
        DownloadConfig(min_free_bytes=-1)
    with pytest.raises(ValidationError, match="download.min_free_bytes"):
        Settings(
            upstreams=[{"name": "test", "type": "local", "default": True}],  # type: ignore[list-item]
            clients=[{"username": "u", "password": "p"}],  # type: ignore[list-item]
            download={"min_free_bytes": -5},  # type: ignore[arg-type]
            _env_file=None,  # type: ignore[call-arg]
        )


def test_min_free_bytes_from_yaml_and_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(
        upstreams=[{"name": "test", "type": "local", "default": True}],  # type: ignore[list-item]
        clients=[{"username": "u", "password": "p"}],  # type: ignore[list-item]
        download={"min_free_bytes": 4096},  # type: ignore[arg-type]
        _env_file=None,  # type: ignore[call-arg]
    )
    assert settings.download.min_free_bytes == 4096

    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setenv("SUBSHIM_DOWNLOAD__MIN_FREE_BYTES", "2048")
    from_env = Settings(_env_file=None)  # type: ignore[call-arg]
    assert from_env.download.min_free_bytes == 2048

    overridden = Settings(
        upstreams=[{"name": "test", "type": "local", "default": True}],  # type: ignore[list-item]
        clients=[{"username": "u", "password": "p"}],  # type: ignore[list-item]
        download={"min_free_bytes": 4096},  # type: ignore[arg-type]
        _env_file=None,  # type: ignore[call-arg]
    )
    assert overridden.download.min_free_bytes == 2048


async def test_default_zero_skips_disk_usage_check(
    env: tuple[Any, Any, Any, Any, httpx.AsyncClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, _storage, _provider, service, _client = env
    assert settings.download.min_free_bytes == 0

    def unexpected(_path: Path) -> SimpleNamespace:
        raise AssertionError("disk_usage must not be called when min_free_bytes is 0")

    monkeypatch.setattr(shutil, "disk_usage", unexpected)

    mapping = await service.download_track("mock:1")
    path = Path(settings.download.downloads_dir) / mapping.local_path
    assert path.read_bytes() == AUDIO


async def test_refuses_download_below_min_free_bytes(
    env: tuple[Any, Any, Any, Any, httpx.AsyncClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, storage, provider, service, _client = env
    _set_download(settings, min_free_bytes=1000)
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: _usage(999))

    expected_target = Path(settings.download.downloads_dir) / "A" / "T.mp3"
    with capture_logs() as logs:
        with pytest.raises(InsufficientSpaceError):
            await service.download_track("mock:1")

    provider.open_stream.assert_not_called()
    assert not (Path(settings.download.downloads_dir)).exists()
    assert not expected_target.exists()
    assert await storage.get("mock", "1") is None
    refusal = [e for e in logs if e.get("event") == "download_insufficient_space"]
    assert len(refusal) == 1
    assert refusal[0]["log_level"] == "warning"
    assert refusal[0]["target"] == str(expected_target)
    assert refusal[0]["available_bytes"] == 999
    assert refusal[0]["required_bytes"] == 1000


@pytest.mark.parametrize("free", [1000, 1001])
async def test_download_proceeds_when_free_at_or_above_threshold(
    env: tuple[Any, Any, Any, Any, httpx.AsyncClient],
    monkeypatch: pytest.MonkeyPatch,
    free: int,
) -> None:
    settings, storage, _provider, service, _client = env
    _set_download(settings, min_free_bytes=1000)
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: _usage(free))

    mapping = await service.download_track("mock:1", quality=Quality.LOSSLESS)
    path = Path(settings.download.downloads_dir) / mapping.local_path
    assert path.read_bytes() == AUDIO
    assert not path.with_suffix(path.suffix + ".part").exists()
    assert await storage.get("mock", "1") is not None


async def test_disk_usage_error_fails_open_and_logs(
    env: tuple[Any, Any, Any, Any, httpx.AsyncClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, _storage, _provider, service, _client = env
    _set_download(settings, min_free_bytes=1000)

    def failing(_path: Path) -> SimpleNamespace:
        raise OSError("stat failed")

    monkeypatch.setattr(shutil, "disk_usage", failing)

    with capture_logs() as logs:
        mapping = await service.download_track("mock:1")

    path = Path(settings.download.downloads_dir) / mapping.local_path
    assert path.read_bytes() == AUDIO
    events = {e["event"] for e in logs}
    assert "download_disk_usage_failed" in events
    assert "download_insufficient_space" not in events
    failure = [e for e in logs if e.get("event") == "download_disk_usage_failed"]
    assert failure[0]["target"] == str(path)
    assert failure[0]["error"] == "stat failed"


async def test_stream_miss_refusal_still_proxies_without_500(
    env: tuple[Any, Any, Any, Any, httpx.AsyncClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, storage, provider, service, client = env
    _set_download(settings, min_free_bytes=10**12)
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: _usage(123))

    with capture_logs() as logs:
        response = await client.get("/stream", params={"id": "mock:1"})
        await _wait_downloads(service)

    assert response.status_code == 200
    assert response.content == AUDIO
    assert provider.open_stream.call_count == 1
    assert service._background_tasks == set()
    assert service._downloads_in_flight == set()
    assert await storage.get("mock", "1") is None
    downloads_dir = Path(settings.download.downloads_dir)
    assert not downloads_dir.exists()
    assert list(downloads_dir.rglob("*.part")) == []
    assert list(downloads_dir.rglob("*.tagging*")) == []

    events = [e for e in logs if e.get("event") == "download_insufficient_space"]
    assert len(events) == 1
    assert events[0]["available_bytes"] == 123
    assert events[0]["required_bytes"] == 10**12
    assert events[0]["target"] == str(downloads_dir / "A" / "T.mp3")
    assert all(e.get("event") != "background_download_failed" for e in logs)
