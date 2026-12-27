"""Local-first streaming: shared download task, tagging race, background lyrics.

Covers A1 (core 1.4.1): a downloaded file is never visible at its final path
before tagging completes; the first stream of an undownloaded track waits for
the shared download and then serves the local file; download failure/timeout
falls back to proxying; lyrics are written off the critical path.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncGenerator, AsyncIterator
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from structlog.testing import capture_logs

import subshim.core.config as config_module
import subshim.services.stream as stream_module
from subshim.core.models import Quality, StreamHandle, Track
from subshim.core.provider import MusicProvider, ProviderRegistry
from subshim.services.lyrics import LyricsService
from subshim.services.stream import StreamService
from subshim.storage.sqlite import SQLiteTrackIndex

AUDIO = b"audio-bytes" * 32


def _audio(data: bytes = AUDIO) -> StreamHandle:
    """A fresh StreamHandle yielding ``data`` once."""

    async def gen() -> AsyncIterator[bytes]:
        yield data

    return StreamHandle(gen(), "audio/mpeg", len(data))


def _track() -> Track:
    return Track(
        id="mock:1",
        provider="mock",
        title="Title",
        artist="Artist",
        album="Album",
        cover_url="cov123",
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
        tagging={"enabled": True, "embed_cover": True, "cover_max_size": 1048576},  # type: ignore[arg-type]
        storage_mode="cache",
    )


async def _wait_background(service: StreamService) -> None:
    """Wait for all background download/lyrics tasks to finish."""
    for _ in range(6000):
        if not service._background_tasks:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("background tasks did not finish")


@pytest.fixture
async def env_local(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[
    tuple[config_module.Settings, SQLiteTrackIndex, MagicMock, StreamService], None
]:
    """Isolated settings/storage/provider/StreamService with downloads enabled."""
    for key in [k for k in os.environ if k.startswith("SUBSHIM_")]:
        monkeypatch.delenv(key, raising=False)
    settings = _settings(tmp_path)
    monkeypatch.setattr(config_module, "settings", settings)

    storage = SQLiteTrackIndex(settings.storage.sqlite_path)
    await storage.initialize()

    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"
    provider.get_track = AsyncMock(return_value=_track())
    provider.open_stream = AsyncMock(side_effect=lambda *args, **kwargs: _audio())
    provider.get_cover = AsyncMock(return_value=b"COVER")
    provider.close = AsyncMock()
    registry = ProviderRegistry()
    registry.register(provider)

    service = StreamService(registry, storage)
    yield settings, storage, provider, service

    await service.aclose()
    await storage.close()


def _final_path(settings: config_module.Settings) -> Path:
    return Path(settings.download.downloads_dir) / "Artist" / "Title.mp3"


def _tag_path(settings: config_module.Settings) -> Path:
    final = _final_path(settings)
    return final.with_name(final.stem + ".tagging" + final.suffix)


@pytest.mark.asyncio
async def test_first_stream_of_undownloaded_track_serves_local_file(
    env_local: tuple[
        config_module.Settings, SQLiteTrackIndex, MagicMock, StreamService
    ],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """First stream waits for the shared download and serves the tagged local file.

    The served content length equals the final file size; no untagged or short
    file is ever visible at the final path; the .tagging temp is never served.
    """
    settings, _storage, provider, service = env_local
    spy = MagicMock()
    monkeypatch.setattr(stream_module, "apply_tags", spy)

    handle = await service.open_stream("mock:1")
    await _wait_background(service)

    content = b"".join([chunk async for chunk in handle])
    assert content == AUDIO
    assert handle.content_length == len(AUDIO)

    final = _final_path(settings)
    assert final.exists()
    assert final.stat().st_size == len(AUDIO)
    assert handle.content_length == final.stat().st_size

    # Tagging ran at the .tagging temp path, then the file moved into place.
    spy.assert_called_once()
    assert spy.call_args.args[0] == _tag_path(settings)
    assert not _tag_path(settings).exists()

    # Provider was streamed once (into the download), not proxied per response.
    assert provider.open_stream.await_count == 1


@pytest.mark.asyncio
async def test_open_stream_serves_local_with_byte_ranges(
    env_local: tuple[
        config_module.Settings, SQLiteTrackIndex, MagicMock, StreamService
    ],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Shared download then local slicing respects byte ranges (206 / 416)."""
    _settings, _storage, _provider, service = env_local
    monkeypatch.setattr(stream_module, "apply_tags", MagicMock())

    handle = await service.open_stream("mock:1", range_header="bytes=0-3")
    await _wait_background(service)

    content = b"".join([chunk async for chunk in handle])
    assert content == AUDIO[:4]
    assert handle.content_length == 4

    with pytest.raises(stream_module.RangeNotSatisfiableError) as exc:
        await service.open_stream("mock:1", range_header="bytes=1000-2000")
    assert exc.value.total == len(AUDIO)


@pytest.mark.asyncio
async def test_concurrent_streams_share_one_download(
    env_local: tuple[
        config_module.Settings, SQLiteTrackIndex, MagicMock, StreamService
    ],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two concurrent open_stream/download calls share a single download task."""
    settings, _storage, provider, service = env_local
    monkeypatch.setattr(stream_module, "apply_tags", MagicMock())
    calls: list[str] = []
    original = service.download_track

    async def counting(track_id: str, *, quality: Quality | None = None) -> Any:
        calls.append(track_id)
        return await original(track_id, quality=quality)

    monkeypatch.setattr(service, "download_track", counting)

    handles = await asyncio.gather(
        service.open_stream("mock:1"), service.open_stream("mock:1")
    )
    await _wait_background(service)

    assert calls == ["mock:1"]  # one download, not two
    assert provider.open_stream.await_count == 1
    for handle in handles:
        content = b"".join([chunk async for chunk in handle])
        assert content == AUDIO


@pytest.mark.asyncio
async def test_download_failure_falls_back_to_proxy(
    env_local: tuple[
        config_module.Settings, SQLiteTrackIndex, MagicMock, StreamService
    ],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failing download never blocks the stream: fall back to proxying."""
    _settings, storage, provider, service = env_local
    monkeypatch.setattr(stream_module, "apply_tags", MagicMock())

    async def failing(track_id: str, *, quality: Quality | None = None) -> Any:
        raise RuntimeError("down")

    monkeypatch.setattr(service, "download_track", failing)

    with capture_logs() as events:
        handle = await service.open_stream("mock:1")
    await _wait_background(service)

    content = b"".join([chunk async for chunk in handle])
    assert content == AUDIO  # proxy served the full audio
    names = [event["event"] for event in events]
    assert "background_download_failed" in names

    # A failed download is not indexed, so nothing is served from disk later.
    assert await storage.get("mock", "1") is None


@pytest.mark.asyncio
async def test_lyrics_failure_does_not_block_upsert_or_streaming(
    env_local: tuple[
        config_module.Settings, SQLiteTrackIndex, MagicMock, StreamService
    ],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A lyrics failure (TimeoutError) does not block upsert or streaming.

    The background lyrics task is tracked and cleaned up; upsert happens
    before lyrics resolve.
    """
    settings, storage, provider, service = env_local
    monkeypatch.setattr(stream_module, "apply_tags", MagicMock())

    class _FailingFetcher:
        async def fetch(self, track: Track) -> None:
            raise TimeoutError("lrclib down")

        async def aclose(self) -> None:
            return None

    service = StreamService(
        service._registry,
        service._storage,
        lyrics_service=LyricsService(_FailingFetcher()),
    )

    mapping = await service.download_track("mock:1")

    # Upsert completed before lyrics resolved (and despite the failure).
    stored = await storage.get("mock", "1")
    assert stored is not None
    assert stored.local_path == "Artist/Title.mp3"
    assert mapping.local_path == "Artist/Title.mp3"

    # The background lyrics task is tracked, then cleaned up.
    assert service._background_tasks
    await _wait_background(service)
    assert service._background_tasks == set()

    # Streaming still works (serves the local file, no proxy needed).
    handle = await service.open_stream("mock:1")
    content = b"".join([chunk async for chunk in handle])
    assert content == AUDIO


@pytest.mark.asyncio
async def test_lyrics_sidecar_written_in_background(
    env_local: tuple[
        config_module.Settings, SQLiteTrackIndex, MagicMock, StreamService
    ],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The .lrc sidecar is written by the tracked background task."""
    _settings, _storage, provider, service = env_local

    class _LyricsFetcher:
        def __init__(self) -> None:
            self.calls = 0

        async def fetch(self, track: Track) -> dict[str, Any]:
            self.calls += 1
            return {"syncedLyrics": "[00:01.50] Hello\n"}

        async def aclose(self) -> None:
            return None

    service = StreamService(
        service._registry,
        service._storage,
        lyrics_service=LyricsService(_LyricsFetcher()),
    )

    final = Path(_settings.download.downloads_dir) / "Artist" / "Title.mp3"
    sidecar = final.with_suffix(".lrc")

    # Immediately after download_track returns, upserted but sidecar may not
    # exist yet (lyrics is off the critical path).
    mapping = await service.download_track("mock:1")
    assert mapping.local_path == "Artist/Title.mp3"
    assert not sidecar.exists()  # not yet: lyrics is off the critical path
    assert service._background_tasks  # the lyrics task is tracked

    await _wait_background(service)
    assert service._background_tasks == set()  # cleaned up when done
    assert sidecar.exists()
    assert sidecar.read_text(encoding="utf-8") == "[00:01.50] Hello\n"


@pytest.mark.asyncio
async def test_local_file_vanished_falls_back_to_proxy(
    env_local: tuple[
        config_module.Settings, SQLiteTrackIndex, MagicMock, StreamService
    ],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Download completes but the file is gone from disk: proxy fallback."""
    settings, storage, provider, service = env_local
    monkeypatch.setattr(stream_module, "apply_tags", MagicMock())

    async def failing_open_local_file(local_path: str) -> Any:
        raise FileNotFoundError(local_path)

    monkeypatch.setattr(service, "_open_local_file", failing_open_local_file)

    handle = await service.open_stream("mock:1")
    await _wait_background(service)

    content = b"".join([chunk async for chunk in handle])
    assert content == AUDIO  # proxy served it, not the missing local file


@pytest.mark.asyncio
async def test_missing_local_file_raises_and_redownloads_in_background(
    env_local: tuple[
        config_module.Settings, SQLiteTrackIndex, MagicMock, StreamService
    ],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cached mapping with a deleted file: 404 location error, then re-download."""
    settings, storage, provider, service = env_local
    monkeypatch.setattr(stream_module, "apply_tags", MagicMock())

    await service.download_track("mock:1")
    stored = await storage.get("mock", "1")
    assert stored is not None
    assert stored.local_path == "Artist/Title.mp3"
    final = _final_path(settings)
    assert final.exists()
    final.unlink()
    provider.open_stream.reset_mock()

    with pytest.raises(FileNotFoundError):
        await service.open_stream("mock:1")
    assert service._download_tasks
    await _wait_background(service)
    assert final.exists()
    assert provider.open_stream.await_count == 1

    handle = await service.open_stream("mock:1")
    content = b"".join([chunk async for chunk in handle])
    assert content == AUDIO
    assert provider.open_stream.await_count == 1
    stored_after = await storage.get("mock", "1")
    assert stored_after is not None
    assert stored_after.local_path == "Artist/Title.mp3"
    assert stored_after.file_size == final.stat().st_size


@pytest.mark.asyncio
async def test_missing_local_file_with_downloads_disabled_does_not_schedule(
    env_local: tuple[
        config_module.Settings, SQLiteTrackIndex, MagicMock, StreamService
    ],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, _storage, _provider, service = env_local
    monkeypatch.setattr(stream_module, "apply_tags", MagicMock())
    await service.download_track("mock:1")
    _final_path(settings).unlink()
    settings.download.enabled = False

    with pytest.raises(FileNotFoundError):
        await service.open_stream("mock:1")
    assert service._download_tasks == {}


def test_tagging_temp_name_is_platform_neutral() -> None:
    """The .tagging temp name is correct on POSIX and Windows path semantics."""
    for path_class in (PurePosixPath, PureWindowsPath):
        final = path_class("/downloads/Artist/Title.mp3")
        tag = final.with_name(final.stem + ".tagging" + final.suffix)
        assert tag.name == "Title.tagging.mp3"
        assert tag.suffix == ".mp3"
        assert tag.parent == final.parent


@pytest.mark.asyncio
async def test_disabled_download_path_unchanged_proxies(
    env_local: tuple[
        config_module.Settings, SQLiteTrackIndex, MagicMock, StreamService
    ],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With downloads disabled, open_stream proxies and schedules nothing."""
    settings, _storage, provider, service = env_local
    settings.download.enabled = False

    handle = await service.open_stream("mock:1")
    content = b"".join([chunk async for chunk in handle])
    assert content == AUDIO
    assert service._download_tasks == {}
    assert service._downloads_in_flight == set()


@pytest.mark.asyncio
async def test_download_timeout_falls_back_to_proxy(
    env_local: tuple[
        config_module.Settings, SQLiteTrackIndex, MagicMock, StreamService
    ],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A slow download (> 8 s) is awaited, then the stream falls back to proxy."""
    settings, storage, provider, service = env_local
    monkeypatch.setattr(stream_module, "apply_tags", MagicMock())

    original_download = service.download_track

    async def hanging(track_id: str, *, quality: Quality | None = None) -> Any:
        await asyncio.sleep(12)  # exceed the 8 s wait bound
        return await original_download(track_id, quality=quality)

    monkeypatch.setattr(service, "download_track", hanging)

    handle = await service.open_stream("mock:1")
    await _wait_background(service)

    content = b"".join([chunk async for chunk in handle])
    assert content == AUDIO  # proxy served it while the download was slow
