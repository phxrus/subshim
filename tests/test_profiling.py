"""Tests for debug profiling diagnostics (item 368)."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

import subshim.core.config as config_module
import subshim.services.stream as stream_module
from subshim.core.config import LoggingConfig
from subshim.core.models import Album, Artist, Quality, StreamHandle, Track
from subshim.core.provider import (
    MusicProvider,
    ProviderRegistry,
    SearchResult,
)
from subshim.logging_setup import configure_logging
from subshim.services.library import LibraryService, ProviderUnavailableError
from subshim.services.stream import StreamService
from subshim.storage.sqlite import SQLiteTrackIndex


def _json_events(output: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in output.splitlines() if line.startswith("{")]


def _track(provider_id: str, n: int = 1) -> Track:
    return Track(
        id=f"{provider_id}:{n}",
        provider=provider_id,
        title=f"{provider_id} track {n}",
        artist=f"{provider_id} artist",
    )


class _SearchProvider(MusicProvider):
    name = "Profiling"

    def __init__(
        self,
        provider_id: str,
        *,
        tracks: list[Track] | None = None,
        artists: list[Artist] | None = None,
        albums: list[Album] | None = None,
        delay: float = 0.0,
        error: Exception | None = None,
    ) -> None:
        self.id = provider_id  # type: ignore[misc]
        self._tracks = tracks or []
        self._artists = artists or []
        self._albums = albums or []
        self._delay = delay
        self._error = error

    async def _respond(self) -> None:
        if self._delay:
            await asyncio.sleep(self._delay)
        if self._error is not None:
            raise self._error

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        await self._respond()
        return list(self._tracks)

    async def search_all(
        self,
        query: str,
        *,
        limit: int = 20,
        artist_count: int = 10,
        album_count: int = 10,
    ) -> SearchResult:
        await self._respond()
        return SearchResult(
            tracks=list(self._tracks),
            artists=list(self._artists),
            albums=list(self._albums),
        )

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Album | None:
        return None

    async def get_artist(self, artist_id: str) -> Artist | None:
        return None

    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        raise NotImplementedError


async def test_search_all_debug_logs_provider_breakdown_and_failures(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(LoggingConfig(level="debug", format="json", suppress=[]))
    fast = _SearchProvider(
        "fast",
        tracks=[_track("fast", 1), _track("fast", 2)],
        artists=[Artist(id="fast:artist", provider="fast", name="A")],
        albums=[
            Album(id="fast:album-1", provider="fast", title="One"),
            Album(id="fast:album-2", provider="fast", title="Two"),
            Album(id="fast:album-3", provider="fast", title="Three"),
        ],
    )
    slow = _SearchProvider("slow", tracks=[_track("slow", 1)], delay=0.05)
    broken = _SearchProvider(
        "broken", tracks=[_track("broken", 1)], delay=0.01, error=RuntimeError("down")
    )
    registry = ProviderRegistry()
    registry.register(fast)
    registry.register(slow)
    registry.register(broken)
    storage = MagicMock()
    storage.get = AsyncMock(return_value=None)

    result = await LibraryService(registry, storage).search_all("q")

    assert {track.id for track in result.tracks} == {
        "fast:1",
        "fast:2",
        "slow:1",
    }
    events = _json_events(capsys.readouterr().out)
    completed = next(
        event for event in events if event["event"] == "search_all_completed"
    )
    assert completed["duration_ms"] >= 0
    providers = completed["providers"]
    assert set(providers) == {"fast", "slow", "broken"}
    assert providers["fast"]["results"] == 6
    assert providers["slow"]["results"] == 1
    assert providers["broken"]["results"] == 0
    assert providers["fast"]["duration_ms"] >= 0
    assert providers["slow"]["duration_ms"] >= 30
    assert providers["broken"]["duration_ms"] >= 0
    assert any(
        event["event"] == "search_provider_failed" and event["provider"] == "broken"
        for event in events
    )


async def test_search_all_debug_logs_timings_when_all_providers_fail(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(LoggingConfig(level="debug", format="json", suppress=[]))
    registry = ProviderRegistry()
    registry.register(_SearchProvider("one", delay=0.01, error=RuntimeError("one")))
    registry.register(_SearchProvider("two", delay=0.02, error=RuntimeError("two")))
    storage = MagicMock()
    storage.get = AsyncMock(return_value=None)

    with pytest.raises(ProviderUnavailableError):
        await LibraryService(registry, storage).search_all("q")

    events = _json_events(capsys.readouterr().out)
    completed = next(
        event for event in events if event["event"] == "search_all_completed"
    )
    assert set(completed["providers"]) == {"one", "two"}
    assert all(
        entry["results"] == 0 and entry["duration_ms"] >= 0
        for entry in completed["providers"].values()
    )


async def test_get_track_debug_logs_per_provider_duration_on_probe(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(LoggingConfig(level="debug", format="json", suppress=[]))
    primary = MagicMock(spec=MusicProvider)
    primary.id = "primary"
    primary.get_track = AsyncMock(side_effect=RuntimeError("down"))
    backup = MagicMock(spec=MusicProvider)
    backup.id = "backup"

    async def slow_get_track(external_id: str) -> Track:
        await asyncio.sleep(0.05)
        return _track("backup")

    backup.get_track = AsyncMock(side_effect=slow_get_track)
    registry = ProviderRegistry()
    registry.register(primary, default=True)
    registry.register(backup)
    storage = MagicMock()
    storage.get = AsyncMock(return_value=None)

    track = await LibraryService(registry, storage).get_track("bare")

    assert track is not None and track.provider == "backup"
    events = [
        event
        for event in _json_events(capsys.readouterr().out)
        if event["event"] == "get_track_completed"
    ]
    assert [event["provider"] for event in events] == ["primary", "backup"]
    assert [event["external_id"] for event in events] == ["bare", "bare"]
    assert [event["found"] for event in events] == [False, True]
    assert all(event["duration_ms"] >= 0 for event in events)
    assert events[1]["duration_ms"] >= 30


async def test_get_track_debug_logs_provider_miss_on_probe(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(LoggingConfig(level="debug", format="json", suppress=[]))
    primary = MagicMock(spec=MusicProvider)
    primary.id = "primary"
    primary.get_track = AsyncMock(return_value=None)
    backup = MagicMock(spec=MusicProvider)
    backup.id = "backup"
    backup.get_track = AsyncMock(return_value=_track("backup"))
    registry = ProviderRegistry()
    registry.register(primary, default=True)
    registry.register(backup)
    storage = MagicMock()
    storage.get = AsyncMock(return_value=None)

    track = await LibraryService(registry, storage).get_track("bare")

    assert track is not None and track.provider == "backup"
    events = [
        event
        for event in _json_events(capsys.readouterr().out)
        if event["event"] == "get_track_completed"
    ]
    assert [event["provider"] for event in events] == ["primary", "backup"]
    assert [event["external_id"] for event in events] == ["bare", "bare"]
    assert [event["found"] for event in events] == [False, True]
    assert all(event["duration_ms"] >= 0 for event in events)


async def test_stream_open_debug_logs_provider_duration(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(LoggingConfig(level="debug", format="json", suppress=[]))
    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"

    async def slow_open_stream(
        track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        await asyncio.sleep(0.05)

        async def chunks() -> AsyncIterator[bytes]:
            yield b"audio"

        return StreamHandle(chunks(), "audio/mpeg", 5)

    provider.open_stream = AsyncMock(side_effect=slow_open_stream)
    registry = ProviderRegistry()
    registry.register(provider, default=True)
    storage = MagicMock()
    storage.get = AsyncMock(return_value=None)

    handle = await StreamService(registry, storage).open_stream("mock:1", cache=False)
    await handle.close()

    events = [
        event
        for event in _json_events(capsys.readouterr().out)
        if event["event"] == "stream_open_completed"
    ]
    assert len(events) == 1
    assert events[0]["provider"] == "mock"
    assert events[0]["external_id"] == "1"
    assert events[0]["duration_ms"] >= 30


async def test_stream_open_debug_logs_duration_on_failure(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(LoggingConfig(level="debug", format="json", suppress=[]))
    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"

    async def failing_open(track_id: str, *, quality: Quality | None = None) -> Any:
        await asyncio.sleep(0.03)
        raise RuntimeError("upstream down")

    provider.open_stream = AsyncMock(side_effect=failing_open)
    registry = ProviderRegistry()
    registry.register(provider, default=True)
    storage = MagicMock()
    storage.get = AsyncMock(return_value=None)

    with pytest.raises(RuntimeError):
        await StreamService(registry, storage).open_stream("mock:1", cache=False)

    event = next(
        event
        for event in _json_events(capsys.readouterr().out)
        if event["event"] == "stream_open_completed"
    )
    assert event["provider"] == "mock"
    assert event["external_id"] == "1"
    assert event["duration_ms"] >= 15


async def test_download_debug_logs_path_template_tagger_storage_breakdown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(LoggingConfig(level="debug", format="json", suppress=[]))
    settings = config_module.Settings(
        upstreams=[{"name": "mock", "type": "local", "default": True}],  # type: ignore[list-item]
        clients=[{"username": "testuser", "password": "testpass"}],  # type: ignore[list-item]
        storage={"sqlite_path": str(tmp_path / "library.db")},  # type: ignore[arg-type]
        download={
            "enabled": True,
            "downloads_dir": str(tmp_path / "downloads"),
            "persisted_dir": str(tmp_path / "persisted"),
        },  # type: ignore[arg-type]
        path_template="{artist}/{title}",
        tagging={"enabled": True, "embed_cover": False},  # type: ignore[arg-type]
        storage_mode="cache",
    )
    monkeypatch.setattr(config_module, "settings", settings)
    audio = b"audio-bytes" * 4
    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"
    provider.get_track = AsyncMock(
        return_value=Track(
            id="mock:1",
            provider="mock",
            title="Title",
            artist="Artist",
            album="Album",
        )
    )

    async def open_audio(
        track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        async def chunks() -> AsyncIterator[bytes]:
            yield audio

        return StreamHandle(chunks(), "audio/mpeg", len(audio))

    provider.open_stream = AsyncMock(side_effect=open_audio)
    provider.close = AsyncMock()
    registry = ProviderRegistry()
    registry.register(provider, default=True)
    storage = SQLiteTrackIndex(str(tmp_path / "library.db"))
    await storage.initialize()
    original_upsert = storage.upsert

    async def slow_upsert(mapping: Any) -> None:
        await asyncio.sleep(0.05)
        await original_upsert(mapping)

    monkeypatch.setattr(storage, "upsert", slow_upsert)
    tag_spy = MagicMock(side_effect=lambda *args, **kwargs: time.sleep(0.05))
    monkeypatch.setattr(stream_module, "apply_tags", tag_spy)
    service = StreamService(registry, storage)

    try:
        mapping = await service.download_track("mock:1")
    finally:
        await service.aclose()
        await storage.close()

    assert mapping.provider == "mock"
    event = next(
        event
        for event in _json_events(capsys.readouterr().out)
        if event["event"] == "download_profile"
    )
    assert event["provider"] == "mock"
    assert event["external_id"] == "1"
    assert event["duration_ms"] >= 80
    breakdown = event["breakdown"]
    assert set(breakdown) == {"path_template", "tagger", "storage"}
    assert all(entry["duration_ms"] >= 0 for entry in breakdown.values())
    assert breakdown["tagger"]["duration_ms"] >= 30
    assert breakdown["storage"]["duration_ms"] >= 30
