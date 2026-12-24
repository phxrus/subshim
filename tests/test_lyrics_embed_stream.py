"""Lyrics .lrc sidecar written off the critical path after download.

Download-time lyrics embedding in the audio tag was removed (P2#17): the
.lrc sidecar is produced by a tracked background task after the file is
published and indexed, so a lyrics failure never blocks upsert or streaming.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncGenerator, AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from structlog.testing import capture_logs

import subshim.core.config as config_module
import subshim.services.stream as stream_module
from subshim.core.models import Track
from subshim.core.provider import MusicProvider, ProviderRegistry
from subshim.core.storage import TrackMapping
from subshim.services.lyrics import LyricsService
from subshim.services.stream import StreamService
from subshim.storage.sqlite import SQLiteTrackIndex

LYRICS = {"syncedLyrics": "[00:01.50] Hello\n[00:03.00] World\n"}
EMPTY = {"syncedLyrics": None, "plainLyrics": None}


def _audio(data: bytes = b"audio-bytes" * 32) -> object:
    """A fresh StreamHandle-like async iterator over one chunk."""

    class _Handle:
        def __init__(self, data: bytes) -> None:
            self.data = data

        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield self.data

        async def close(self) -> None:
            return None

    return _Handle(data)


def _track() -> Track:
    return Track(
        id="mock:1", provider="mock", title="Title", artist="Artist", album="Album"
    )


def _settings(tmp_path: Path) -> config_module.Settings:
    return config_module.Settings(
        upstreams=[{"name": "test", "type": "local", "default": True}],  # type: ignore[list-item]
        clients=[{"username": "u", "password": "p"}],  # type: ignore[list-item]
        storage={"sqlite_path": str(tmp_path / "library.db")},  # type: ignore[arg-type]
        download={
            "enabled": True,
            "downloads_dir": str(tmp_path / "downloads"),
            "persisted_dir": str(tmp_path / "persisted"),
        },  # type: ignore[arg-type]
        path_template="{artist}/{title}",
        tagging={"enabled": True, "embed_cover": False, "cover_max_size": 1048576},  # type: ignore[arg-type]
        storage_mode="cache",
    )


async def _wait_background(service: StreamService) -> None:
    for _ in range(200):
        if not service._background_tasks:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("background tasks did not finish")


@pytest.fixture
async def env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[tuple[Any, ...], None]:
    for key in [k for k in os.environ if k.startswith("SUBSHIM_")]:
        monkeypatch.delenv(key, raising=False)
    settings = _settings(tmp_path)
    monkeypatch.setattr(config_module, "settings", settings)

    storage = SQLiteTrackIndex(settings.storage.sqlite_path)
    await storage.initialize()

    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"
    provider.get_track = AsyncMock(return_value=_track())
    provider.open_stream = AsyncMock(return_value=_audio())
    provider.get_cover = AsyncMock(return_value=b"COVER")
    provider.close = AsyncMock()
    registry = ProviderRegistry()
    registry.register(provider)

    yield settings, storage, provider


def _make_service(
    settings: Any, storage: SQLiteTrackIndex, fetcher: Any
) -> StreamService:
    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"
    provider.get_track = AsyncMock(return_value=_track())
    provider.open_stream = AsyncMock(return_value=_audio())
    provider.get_cover = AsyncMock(return_value=b"COVER")
    provider.close = AsyncMock()
    registry = ProviderRegistry()
    registry.register(provider)
    return StreamService(registry, storage, lyrics_service=LyricsService(fetcher))


class _FailingFetcher:
    async def fetch(self, track: Track) -> None:
        raise TimeoutError("lrclib down")

    async def aclose(self) -> None:
        return None


class _EmptyFetcher:
    async def fetch(self, track: Track) -> dict[str, Any] | None:
        return EMPTY

    async def aclose(self) -> None:
        return None


@pytest.mark.asyncio
async def test_sidecar_written_in_background_after_upsert(
    env: tuple[Any, ...],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Upsert happens before lyrics resolve; the sidecar appears in the background."""
    settings, storage, provider = env
    monkeypatch.setattr(stream_module, "apply_tags", MagicMock())

    fetcher_calls = 0

    class _Fetcher:
        async def fetch(self, track: Track) -> dict[str, Any]:
            nonlocal fetcher_calls
            fetcher_calls += 1
            return LYRICS

        async def aclose(self) -> None:
            return None

    service = _make_service(settings, storage, _Fetcher())
    final = Path(settings.download.downloads_dir) / "Artist" / "Title.mp3"
    sidecar = final.with_suffix(".lrc")

    mapping = await service.download_track("mock:1")

    # Upsert completed before lyrics resolved (off the critical path).
    assert mapping.local_path == "Artist/Title.mp3"
    assert await storage.get("mock", "1") is not None
    assert not sidecar.exists()
    assert service._background_tasks  # the lyrics task is tracked

    await _wait_background(service)
    assert service._background_tasks == set()  # cleaned up when done
    assert sidecar.exists()
    assert sidecar.read_text(encoding="utf-8") == "[00:01.50] Hello\n[00:03.00] World\n"
    assert fetcher_calls == 1


@pytest.mark.asyncio
async def test_lyrics_fetch_failure_does_not_block_download(
    env: tuple[Any, ...],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lyrics fetch failure: download completes; upsert happens, sidecar absent."""
    settings, storage, provider = env
    monkeypatch.setattr(stream_module, "apply_tags", MagicMock())

    service = _make_service(settings, storage, _FailingFetcher())
    final = Path(settings.download.downloads_dir) / "Artist" / "Title.mp3"
    sidecar = final.with_suffix(".lrc")

    mapping = await service.download_track("mock:1")
    assert service._background_tasks

    # Background task fails inside capture_logs so the event is recorded.
    with capture_logs() as events:
        await _wait_background(service)

    assert mapping.local_path == "Artist/Title.mp3"
    assert await storage.get("mock", "1") is not None
    assert not sidecar.exists()
    assert service._background_tasks == set()
    assert any(e["event"] == "lyrics_sidecar_write_failed" for e in events)


@pytest.mark.asyncio
async def test_lrclib_miss_no_sidecar(env: tuple[Any, ...]) -> None:
    """LRCLIB miss (no lines): download completes, no sidecar, no background work."""
    settings, storage, provider = env
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(stream_module, "apply_tags", MagicMock())

    service = _make_service(settings, storage, _EmptyFetcher())
    sidecar = Path(settings.download.downloads_dir) / "Artist" / "Title.lrc"

    await service.download_track("mock:1")
    await _wait_background(service)

    assert not sidecar.exists()
    assert service._background_tasks == set()
    monkeypatch.undo()


@pytest.mark.asyncio
async def test_tagging_disabled_still_writes_sidecar(
    env: tuple[Any, ...],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lyrics sidecar is independent of tagging: written even when tagging off."""
    settings, storage, provider = env
    settings.tagging.enabled = False
    monkeypatch.setattr(stream_module, "apply_tags", MagicMock())

    class _Fetcher:
        async def fetch(self, track: Track) -> dict[str, Any]:
            return LYRICS

        async def aclose(self) -> None:
            return None

    service = _make_service(settings, storage, _Fetcher())
    sidecar = Path(settings.download.downloads_dir) / "Artist" / "Title.lrc"

    await service.download_track("mock:1")
    await _wait_background(service)

    assert sidecar.exists()
    assert service._background_tasks == set()


@pytest.mark.asyncio
async def test_already_local_skips_lyrics_fetch_and_sidecar(
    env: tuple[Any, ...],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Already-local: download_track returns early, no fetch, no upsert, no task."""
    settings, storage, provider = env
    monkeypatch.setattr(stream_module, "apply_tags", MagicMock())

    final = Path(settings.download.downloads_dir) / "Artist" / "Title.mp3"
    final.parent.mkdir(parents=True, exist_ok=True)
    final.write_bytes(b"pre-existing")
    await storage.upsert(
        TrackMapping(
            provider="mock",
            external_id="1",
            local_path="Artist/Title.mp3",
            downloaded_at="2024-01-01T00:00:00Z",
        )
    )

    calls = 0

    class _Fetcher:
        async def fetch(self, track: Track) -> dict[str, Any]:
            nonlocal calls
            calls += 1
            return LYRICS

        async def aclose(self) -> None:
            return None

    service = _make_service(settings, storage, _Fetcher())

    mapping = await service.download_track("mock:1")

    assert mapping.local_path == "Artist/Title.mp3"
    assert calls == 0  # no lyrics fetch for an already-local track
    assert service._background_tasks == set()
    assert not final.with_suffix(".lrc").exists()


@pytest.mark.asyncio
async def test_sidecar_write_failure_download_completes(
    env: tuple[Any, ...],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sidecar write failure is logged; the download and upsert still complete."""
    settings, storage, provider = env
    monkeypatch.setattr(stream_module, "apply_tags", MagicMock())

    class _Fetcher:
        async def fetch(self, track: Track) -> dict[str, Any]:
            return LYRICS

        async def aclose(self) -> None:
            return None

    service = _make_service(settings, storage, _Fetcher())
    final = Path(settings.download.downloads_dir) / "Artist" / "Title.mp3"
    # Make the sidecar path an unwritable directory.
    sidecar = final.with_suffix(".lrc")
    sidecar.mkdir(parents=True)

    with capture_logs() as events:
        mapping = await service.download_track("mock:1")
        assert service._background_tasks  # the failing lyrics task is tracked
        await _wait_background(service)

    assert mapping.local_path == "Artist/Title.mp3"
    assert await storage.get("mock", "1") is not None
    assert service._background_tasks == set()
    assert any(e["event"] == "lyrics_sidecar_write_failed" for e in events)
