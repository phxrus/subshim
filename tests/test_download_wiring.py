"""Tests for wiring background download into the stream path (item 44)."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncGenerator, AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import FastAPI

import subshim.api.routes as routes_module
import subshim.core.config as config_module
import subshim.services.stream as stream_module
from subshim.api.auth import get_current_client
from subshim.api.routers import media
from subshim.core.models import Quality, StreamHandle, Track
from subshim.core.provider import MusicProvider, ProviderRegistry
from subshim.services.stream import StreamService
from subshim.storage.sqlite import SQLiteTrackIndex

AUDIO = b"audio-bytes" * 32


def _audio() -> StreamHandle:
    """Свежий StreamHandle с одним чанком на каждый вызов провайдера."""

    async def gen() -> AsyncIterator[bytes]:
        yield AUDIO

    return StreamHandle(gen(), "audio/flac", len(AUDIO))


def _open_stream(*args: Any, **kwargs: Any) -> StreamHandle:
    """Провайдерный open_stream: игнорирует quality и отдаёт свежий handle."""
    return _audio()


def _track() -> Track:
    return Track(id="mock:1", provider="mock", title="T", artist="A")


async def _wait_downloads(service: StreamService) -> None:
    """Дождаться завершения всех фоновых загрузок (не отменяя их)."""
    for _ in range(200):
        if not service._background_tasks:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("background download did not finish")


@pytest.fixture
async def env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[tuple[Any, Any, Any, Any, httpx.AsyncClient], None]:
    """Изолированные settings/storage/provider/service + HTTP-клиент на media.router."""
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


async def test_stream_miss_proxies_and_caches_in_background(
    env: tuple[Any, Any, Any, Any, httpx.AsyncClient],
) -> None:
    """Первый stream отдаёт байты провайдера и кладёт трек в кэш в фоне."""
    settings, storage, _provider, service, client = env

    response = await client.get("/stream", params={"id": "mock:1"})

    assert response.status_code == 200
    assert response.content == AUDIO

    await _wait_downloads(service)

    mapping = await storage.get("mock", "1")
    assert mapping is not None
    assert mapping.state == "tmp"
    assert mapping.local_path
    assert (Path(settings.download.downloads_dir) / mapping.local_path).is_file()


async def test_second_stream_served_from_local_file(
    env: tuple[Any, Any, Any, Any, httpx.AsyncClient],
) -> None:
    """Повторный stream того же трека не зовёт провайдера — файл уже локально."""
    _settings, _storage, provider, service, client = env

    first = await client.get("/stream", params={"id": "mock:1"})
    assert first.status_code == 200
    await _wait_downloads(service)

    provider.open_stream.reset_mock()
    second = await client.get("/stream", params={"id": "mock:1"})

    assert second.status_code == 200
    assert second.content == AUDIO
    provider.open_stream.assert_not_called()


async def test_disabled_download_does_not_cache(
    env: tuple[Any, Any, Any, Any, httpx.AsyncClient],
) -> None:
    """download.enabled=false — фоновой загрузки нет, storage пуст."""
    settings, storage, _provider, service, client = env
    object.__setattr__(
        settings, "download", settings.download.model_copy(update={"enabled": False})
    )

    response = await client.get("/stream", params={"id": "mock:1"})

    assert response.status_code == 200
    await asyncio.sleep(0.05)
    assert service._background_tasks == set()
    assert await storage.get("mock", "1") is None


async def test_concurrent_streams_schedule_one_download(
    env: tuple[Any, Any, Any, Any, httpx.AsyncClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Два параллельных stream одного трека запускают download_track один раз."""
    _settings, _storage, _provider, service, _client = env

    calls: list[str] = []
    original = service.download_track

    async def counting(track_id: str, *, quality: Quality | None = None) -> Any:
        calls.append(track_id)
        return await original(track_id, quality=quality)

    monkeypatch.setattr(service, "download_track", counting)

    await asyncio.gather(
        service.open_stream("mock:1"),
        service.open_stream("mock:1"),
    )
    await _wait_downloads(service)

    assert calls == ["mock:1"]


async def test_download_error_does_not_break_stream(
    env: tuple[Any, Any, Any, Any, httpx.AsyncClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ошибка download_track не ломает ответ и логируется."""
    _settings, _storage, _provider, service, client = env
    fake_logger = MagicMock()
    monkeypatch.setattr(stream_module, "logger", fake_logger)

    async def failing(track_id: str, *, quality: Quality | None = None) -> Any:
        raise RuntimeError("download boom")

    monkeypatch.setattr(service, "download_track", failing)

    response = await client.get("/stream", params={"id": "mock:1"})

    assert response.status_code == 200
    assert response.content == AUDIO
    await asyncio.sleep(0.05)
    fake_logger.warning.assert_called_once()
    assert fake_logger.warning.call_args.args == ("background_download_failed",)


async def test_aclose_cancels_pending_downloads(
    env: tuple[Any, Any, Any, Any, httpx.AsyncClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """aclose отменяет незавершённые задачи и не оставляет unhandled-исключений."""
    _settings, _storage, _provider, service, _client = env
    started = asyncio.Event()
    cancelled: list[bool] = []

    async def hanging(track_id: str, *, quality: Quality | None = None) -> Any:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    monkeypatch.setattr(service, "download_track", hanging)

    handle = await service.open_stream("mock:1")
    assert handle is not None
    await started.wait()
    assert len(service._background_tasks) == 1

    await service.aclose()
    await asyncio.sleep(0)

    assert cancelled == [True]
    assert service._background_tasks == set()
    assert service._downloads_in_flight == set()
