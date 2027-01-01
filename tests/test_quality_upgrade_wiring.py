"""Wiring tests for playback-triggered quality upgrade (ADR-0038 item 369)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import FastAPI
from structlog.testing import capture_logs

import subshim.api.main as main_module
import subshim.api.routes as routes_module
from subshim.api.auth import get_current_client
from subshim.api.routers import media
from subshim.core.models import StreamHandle
from subshim.core.provider import ProviderRegistry
from subshim.core.storage import TrackMapping
from subshim.services.stream import StreamService
from subshim.storage.sqlite import SQLiteTrackIndex


def _handle(data: bytes = b"audio") -> StreamHandle:
    async def chunks() -> AsyncIterator[bytes]:
        yield data

    return StreamHandle(chunks(), "audio/mpeg", len(data))


@pytest.mark.asyncio
async def test_quality_after_stream_triggers_and_logs_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trigger = AsyncMock()
    monkeypatch.setattr(
        main_module,
        "get_quality_upgrade_service",
        lambda: SimpleNamespace(trigger_after_playback=trigger),
    )

    await media._quality_after_stream("yandex:1")

    trigger.assert_awaited_once_with("yandex:1")

    async def failing_trigger(track_id: str) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(
        main_module,
        "get_quality_upgrade_service",
        lambda: SimpleNamespace(trigger_after_playback=failing_trigger),
    )
    with capture_logs() as logs:
        await media._quality_after_stream("yandex:2")

    assert any(
        entry.get("event") == "quality_upgrade_after_stream_failed"
        and entry.get("track_id") == "yandex:2"
        for entry in logs
    )


@pytest.mark.parametrize("path", ["/rest/stream", "/rest/download"])
@pytest.mark.asyncio
async def test_media_routes_trigger_quality_upgrade_off_request_path(
    path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    finished = asyncio.Event()
    seen: list[str] = []

    class FakeQualityService:
        async def trigger_after_playback(self, track_id: str) -> None:
            seen.append(track_id)
            started.set()
            await release.wait()
            finished.set()

    class FakeStreamService:
        async def open_stream(self, track_id: str, **kwargs: object) -> StreamHandle:
            return _handle()

    monkeypatch.setattr(media, "_enrich_after_stream", AsyncMock())
    monkeypatch.setattr(routes_module, "get_stream", lambda: FakeStreamService())
    monkeypatch.setattr(
        main_module,
        "get_quality_upgrade_service",
        lambda: FakeQualityService(),
    )
    app = FastAPI()
    app.include_router(media.router, prefix="/rest")
    app.dependency_overrides[get_current_client] = lambda: "testuser"

    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            response = await asyncio.wait_for(
                client.get(path, params={"id": "yandex:1"}), timeout=2.0
            )
            assert response.status_code == 200
            assert response.content == b"audio"
            await asyncio.wait_for(started.wait(), timeout=2.0)
            assert seen == ["yandex:1"]
            assert not finished.is_set()
            release.set()
            await asyncio.wait_for(finished.wait(), timeout=2.0)
    finally:
        release.set()


@pytest.mark.asyncio
async def test_background_download_notifies_quality_upgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mapping = TrackMapping(
        provider="yandex",
        external_id="1",
        local_path="Artist/Track.mp3",
    )
    quality_service = MagicMock()
    quality_service.notify_download_completed = AsyncMock()
    service = StreamService(
        ProviderRegistry(),
        SQLiteTrackIndex(str(tmp_path / "state.db")),
        quality_upgrade_service=quality_service,
    )
    monkeypatch.setattr(service, "download_track", AsyncMock(return_value=mapping))

    result = await service._run_background_download("yandex:1", quality=None)

    assert result is mapping
    quality_service.notify_download_completed.assert_awaited_once_with("yandex", "1")


@pytest.mark.asyncio
async def test_background_download_skips_notification_without_mapping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    quality_service = MagicMock()
    quality_service.notify_download_completed = AsyncMock()
    service = StreamService(
        ProviderRegistry(),
        SQLiteTrackIndex(str(tmp_path / "state.db")),
        quality_upgrade_service=quality_service,
    )
    monkeypatch.setattr(service, "download_track", AsyncMock(return_value=None))

    assert await service._run_background_download("yandex:1", quality=None) is None

    quality_service.notify_download_completed.assert_not_awaited()


@pytest.mark.asyncio
async def test_background_download_swallows_notification_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mapping = TrackMapping(
        provider="yandex",
        external_id="1",
        local_path="Artist/Track.mp3",
    )
    quality_service = MagicMock()
    quality_service.notify_download_completed = AsyncMock(
        side_effect=RuntimeError("boom")
    )
    service = StreamService(
        ProviderRegistry(),
        SQLiteTrackIndex(str(tmp_path / "state.db")),
        quality_upgrade_service=quality_service,
    )
    monkeypatch.setattr(service, "download_track", AsyncMock(return_value=mapping))

    with capture_logs() as logs:
        result = await service._run_background_download("yandex:1", quality=None)

    assert result is mapping
    assert any(entry.get("event") == "quality_upgrade_notify_failed" for entry in logs)


@pytest.mark.asyncio
async def test_background_download_propagates_notification_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mapping = TrackMapping(
        provider="yandex",
        external_id="1",
        local_path="Artist/Track.mp3",
    )
    quality_service = MagicMock()
    quality_service.notify_download_completed = AsyncMock(
        side_effect=asyncio.CancelledError
    )
    service = StreamService(
        ProviderRegistry(),
        SQLiteTrackIndex(str(tmp_path / "state.db")),
        quality_upgrade_service=quality_service,
    )
    monkeypatch.setattr(service, "download_track", AsyncMock(return_value=mapping))

    with pytest.raises(asyncio.CancelledError):
        await service._run_background_download("yandex:1", quality=None)


@pytest.mark.asyncio
async def test_fetch_cover_for_quality_delegates_to_stream_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    get_cover = AsyncMock(return_value=b"cover")
    monkeypatch.setattr(
        main_module,
        "get_stream_service",
        lambda: SimpleNamespace(get_cover=get_cover),
    )

    assert await main_module._fetch_cover_for_quality("yandex:cover-1") == b"cover"
    get_cover.assert_awaited_once_with("yandex:cover-1")
