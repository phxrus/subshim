"""Tests for download content validation and temp cleanup (1.5.0 B2a)."""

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
from structlog.testing import capture_logs

import subshim.api.routes as routes_module
import subshim.core.config as config_module
import subshim.services.stream as stream_module
from subshim.api.auth import get_current_client
from subshim.api.routers import media
from subshim.core.config import Settings
from subshim.core.models import StreamHandle, Track
from subshim.core.provider import MusicProvider, ProviderRegistry
from subshim.services.stream import DownloadValidationError, StreamService
from subshim.storage.sqlite import SQLiteTrackIndex

AUDIO = b"audio-bytes" * 32


def _handle(data: bytes, content_length: int | None) -> StreamHandle:
    async def gen() -> AsyncIterator[bytes]:
        yield data

    return StreamHandle(gen(), "audio/flac", content_length)


def _track() -> Track:
    return Track(id="mock:1", provider="mock", title="T", artist="A")


def _final_path(settings: Settings) -> Path:
    return Path(settings.download.downloads_dir) / "A" / "T.mp3"


def _tag_path(final: Path) -> Path:
    return final.with_name(final.stem + ".tagging" + final.suffix)


def _files(root: Path) -> list[Path]:
    if not root.exists():
        return []
    return [path for path in root.rglob("*") if path.is_file()]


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
    for key in [key for key in os.environ if key.startswith("SUBSHIM_")]:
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
    provider.open_stream = AsyncMock()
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


async def test_exact_content_length_promotes_normally(
    env: tuple[Any, Any, Any, Any, httpx.AsyncClient],
) -> None:
    settings, storage, provider, service, _client = env
    provider.open_stream.return_value = _handle(AUDIO, len(AUDIO))

    mapping = await service.download_track("mock:1")

    final = _final_path(settings)
    assert mapping.local_path == "A/T.mp3"
    assert mapping.file_size == len(AUDIO)
    assert final.read_bytes() == AUDIO
    assert not _tag_path(final).exists()
    assert not final.with_suffix(final.suffix + ".part").exists()
    stored = await storage.get("mock", "1")
    assert stored is not None
    assert stored.local_path == "A/T.mp3"


async def test_missing_content_length_with_non_empty_content_succeeds(
    env: tuple[Any, Any, Any, Any, httpx.AsyncClient],
) -> None:
    settings, storage, provider, service, _client = env
    provider.open_stream.return_value = _handle(AUDIO, None)

    mapping = await service.download_track("mock:1")

    final = _final_path(settings)
    assert mapping.local_path == "A/T.mp3"
    assert final.read_bytes() == AUDIO
    assert await storage.get("mock", "1") is not None


@pytest.mark.parametrize(
    "content_length",
    [len(AUDIO) + 50, len(AUDIO) - 10],
    ids=["downloaded_shorter_than_declared", "downloaded_longer_than_declared"],
)
async def test_content_length_mismatch_fails_and_cleans(
    env: tuple[Any, Any, Any, Any, httpx.AsyncClient],
    content_length: int,
) -> None:
    settings, storage, provider, service, _client = env
    final = _final_path(settings)
    final.parent.mkdir(parents=True, exist_ok=True)
    tag_path = _tag_path(final)
    tag_path.write_bytes(b"stale-tagging")
    provider.open_stream.return_value = _handle(AUDIO, content_length)

    with capture_logs() as logs:
        with pytest.raises(DownloadValidationError) as exc:
            await service.download_track("mock:1")

    assert exc.value.reason == "content_length_mismatch"
    assert exc.value.expected_bytes == content_length
    assert exc.value.actual_bytes == len(AUDIO)
    assert not final.exists()
    assert not final.with_suffix(final.suffix + ".part").exists()
    assert not tag_path.exists()
    assert _files(Path(settings.download.downloads_dir)) == []
    assert _files(Path(settings.download.persisted_dir)) == []
    assert await storage.get("mock", "1") is None

    events = [
        event for event in logs if event.get("event") == "download_validation_failed"
    ]
    assert len(events) == 1
    event = events[0]
    assert event["log_level"] == "warning"
    assert event["provider"] == "mock"
    assert event["external_id"] == "1"
    assert event["target"] == str(final)
    assert event["reason"] == "content_length_mismatch"
    assert event["expected_bytes"] == content_length
    assert event["actual_bytes"] == len(AUDIO)
    assert all(event.get("event") != "download_cleanup_failed" for event in logs)


@pytest.mark.parametrize("content_length", [None, 0])
async def test_zero_byte_download_fails_and_cleans(
    env: tuple[Any, Any, Any, Any, httpx.AsyncClient],
    content_length: int | None,
) -> None:
    settings, storage, provider, service, _client = env
    provider.open_stream.return_value = _handle(b"", content_length)

    with capture_logs() as logs:
        with pytest.raises(DownloadValidationError) as exc:
            await service.download_track("mock:1")

    assert exc.value.reason == "empty"
    assert exc.value.expected_bytes == content_length
    assert exc.value.actual_bytes == 0
    assert _files(Path(settings.download.downloads_dir)) == []
    assert _files(Path(settings.download.persisted_dir)) == []
    assert await storage.get("mock", "1") is None

    events = [
        event for event in logs if event.get("event") == "download_validation_failed"
    ]
    assert len(events) == 1
    assert events[0]["reason"] == "empty"
    assert events[0]["expected_bytes"] == content_length
    assert events[0]["actual_bytes"] == 0


async def test_cleanup_failure_logs_and_does_not_crash(
    env: tuple[Any, Any, Any, Any, httpx.AsyncClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, storage, provider, service, _client = env
    final = _final_path(settings)
    final.parent.mkdir(parents=True, exist_ok=True)
    part_path = final.with_suffix(final.suffix + ".part")
    tag_path = _tag_path(final)
    tag_path.write_bytes(b"stale-tagging")
    provider.open_stream.return_value = _handle(AUDIO, len(AUDIO) + 1)
    original_unlink = Path.unlink

    def failing_unlink(self: Path, *args: Any, **kwargs: Any) -> None:
        if self.name == part_path.name:
            raise PermissionError("cannot remove part file")
        original_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", failing_unlink)
    with capture_logs() as logs:
        with pytest.raises(DownloadValidationError):
            await service.download_track("mock:1")
    monkeypatch.setattr(Path, "unlink", original_unlink)

    assert part_path.exists()
    assert not tag_path.exists()
    assert await storage.get("mock", "1") is None
    events = [
        event for event in logs if event.get("event") == "download_cleanup_failed"
    ]
    assert len(events) == 1
    assert events[0]["log_level"] == "warning"
    assert events[0]["provider"] == "mock"
    assert events[0]["external_id"] == "1"
    assert events[0]["path"] == str(part_path)
    assert events[0]["error"] == "cannot remove part file"
    original_unlink(part_path)


async def test_validation_runs_before_tagging(
    env: tuple[Any, Any, Any, Any, httpx.AsyncClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, storage, provider, service, _client = env
    settings.tagging.enabled = True
    settings.tagging.embed_cover = False

    def add_tags(path: Path, *args: Any, **kwargs: Any) -> None:
        path.write_bytes(path.read_bytes() + b"TAGS")

    monkeypatch.setattr(stream_module, "apply_tags", add_tags)
    provider.open_stream.return_value = _handle(AUDIO, len(AUDIO))

    mapping = await service.download_track("mock:1")

    final = _final_path(settings)
    assert final.read_bytes() == AUDIO + b"TAGS"
    assert mapping.file_size == len(AUDIO) + len(b"TAGS")
    assert not _tag_path(final).exists()
    assert not final.with_suffix(final.suffix + ".part").exists()
    assert await storage.get("mock", "1") is not None


async def test_stream_request_not_500_on_validation_failure(
    env: tuple[Any, Any, Any, Any, httpx.AsyncClient],
) -> None:
    settings, storage, provider, service, client = env
    provider.open_stream.side_effect = [
        _handle(AUDIO, len(AUDIO) + 10),
        _handle(AUDIO, len(AUDIO)),
    ]

    with capture_logs() as logs:
        response = await client.get("/stream", params={"id": "mock:1"})
        await _wait_downloads(service)

    assert response.status_code == 200
    assert response.content == AUDIO
    assert provider.open_stream.call_count == 2
    assert service._background_tasks == set()
    assert service._downloads_in_flight == set()
    assert await storage.get("mock", "1") is None
    assert _files(Path(settings.download.downloads_dir)) == []
    assert _files(Path(settings.download.persisted_dir)) == []
    events = [
        event for event in logs if event.get("event") == "download_validation_failed"
    ]
    assert len(events) == 1
    assert events[0]["reason"] == "content_length_mismatch"
    assert all(event.get("event") != "background_download_failed" for event in logs)
