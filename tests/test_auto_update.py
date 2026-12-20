"""Tests for the playlist auto-update loop in the FastAPI lifespan."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, ClassVar

import pytest
import yaml
from fastapi import FastAPI
from structlog.contextvars import bound_contextvars
from structlog.testing import capture_logs

import subshim.api.main as main_module
from subshim.adapters.m3u8 import parse_m3u8
from subshim.core.config import Settings, load_config
from subshim.core.models import Album, Artist, Playlist, Quality, StreamHandle, Track
from subshim.core.provider import MusicProvider, ProviderFeature, ProviderRegistry
from subshim.core.storage import TrackIndex, TrackMapping
from subshim.services.playlist_sync import run_auto_update_pass
from subshim.storage.sqlite import SQLiteTrackIndex


class FakePlaylistProvider(MusicProvider):
    """Fake provider serving configured playlists with optional failures."""

    id = "fake"
    name = "Fake Playlist Provider"
    capabilities: ClassVar[frozenset[ProviderFeature]] = frozenset(
        {ProviderFeature.PLAYLISTS}
    )

    def __init__(
        self,
        playlists: dict[str, Playlist],
        *,
        failing: set[str] | None = None,
    ) -> None:
        self.playlists = playlists
        self.failing: set[str] = set(failing or ())
        self.requested_ids: list[str] = []

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Album | None:
        return None

    async def get_artist(self, artist_id: str) -> Artist | None:
        return None

    async def get_playlists(self) -> list[Playlist]:
        return list(self.playlists.values())

    async def get_playlist(self, playlist_id: str) -> Playlist | None:
        self.requested_ids.append(playlist_id)
        if playlist_id in self.failing:
            raise RuntimeError(f"provider failure for {playlist_id}")
        return self.playlists.get(playlist_id)

    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        raise NotImplementedError


def _playlist(playlist_id: str, *external_ids: str) -> Playlist:
    return Playlist(
        id=f"fake:{playlist_id}",
        provider="fake",
        name=f"Playlist {playlist_id}",
        song_count=len(external_ids),
        entries=[
            Track(
                id=f"fake:{external_id}",
                provider="fake",
                title=f"Track {external_id}",
                artist="Artist",
                duration_seconds=120,
            )
            for external_id in external_ids
        ],
    )


def _playlist_entry(name: str, playlist_id: str, output: Path) -> dict[str, str]:
    return {
        "name": name,
        "provider": "fake",
        "playlist_id": playlist_id,
        "output": str(output),
    }


def _load_settings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    auto_update: bool,
    interval_seconds: int,
    playlists: list[dict[str, str]],
) -> Settings:
    for key in [key for key in os.environ if key.startswith("SUBSHIM_")]:
        monkeypatch.delenv(key, raising=False)
    config_data: dict[str, Any] = {
        "upstreams": [{"name": "test", "type": "local", "default": True}],
        "clients": [{"username": "u", "password": "p"}],
        "storage": {"sqlite_path": str(tmp_path / "library.db")},
        "download": {
            "downloads_dir": str(tmp_path / "downloads"),
            "persisted_dir": str(tmp_path / "persisted"),
        },
        "playlist_sync": {
            "auto_update": auto_update,
            "interval_seconds": interval_seconds,
            "playlists": playlists,
        },
    }
    config_path = tmp_path / "config.yaml"
    config_path.write_text(yaml.safe_dump(config_data), encoding="utf-8")
    return load_config(config_path)


@pytest.fixture(autouse=True)
def _stub_lifespan_side_effects(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _noop() -> None:
        return None

    monkeypatch.setattr(main_module, "_load_providers", _noop)
    monkeypatch.setattr(main_module, "_check_upstreams", _noop)
    monkeypatch.setattr(main_module, "_stream_service", None)
    monkeypatch.setattr(main_module, "_library_service", None)


@pytest.fixture
async def auto_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[SQLiteTrackIndex]:
    storage = SQLiteTrackIndex(str(tmp_path / "auto-update.db"))
    await storage.initialize()

    async def _already_initialized() -> None:
        return None

    monkeypatch.setattr(storage, "initialize", _already_initialized)
    yield storage
    await storage.close()


async def _seed_track(storage: TrackIndex, tmp_path: Path, external_id: str) -> None:
    relative = f"Artist/{external_id}.flac"
    target = tmp_path / "downloads" / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(external_id.encode("utf-8"))
    await storage.upsert(
        TrackMapping(
            provider="fake",
            external_id=external_id,
            local_path=relative,
            title=f"Track {external_id}",
            artist="Artist",
            downloaded_quality="lossless",
            downloaded_at="2026-01-01T00:00:00Z",
        )
    )


def _wire_registry_and_storage(
    monkeypatch: pytest.MonkeyPatch,
    provider: FakePlaylistProvider,
    storage: TrackIndex,
) -> ProviderRegistry:
    registry = ProviderRegistry()
    registry.register(provider)
    monkeypatch.setattr(main_module, "_provider_registry", registry)
    monkeypatch.setattr(main_module, "_storage", None)
    monkeypatch.setattr(main_module, "get_storage", lambda: storage)
    return registry


async def _wait_until(predicate: Callable[[], bool], *, timeout: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition was not met in time")
        await asyncio.sleep(0.01)


@pytest.mark.parametrize("mode", ["disabled", "no-playlists"])
async def test_auto_update_disabled_does_not_run_a_pass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    auto_storage: SQLiteTrackIndex,
    mode: str,
) -> None:
    output = tmp_path / "playlists" / "mix.m3u8"
    provider = FakePlaylistProvider({"pl-1": _playlist("pl-1", "a")})
    _wire_registry_and_storage(monkeypatch, provider, auto_storage)
    if mode == "disabled":
        auto_update = False
        playlists = [_playlist_entry("mix", "pl-1", output)]
    else:
        auto_update = True
        playlists = []
    _load_settings(
        tmp_path,
        monkeypatch,
        auto_update=auto_update,
        interval_seconds=3600,
        playlists=playlists,
    )

    async with main_module.lifespan(FastAPI()):
        await asyncio.sleep(0.05)

    assert provider.requested_ids == []
    assert not output.exists()
    assert not output.parent.exists()
    assert not (tmp_path / "downloads").exists()


async def test_first_pass_writes_and_updates_configured_playlists(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    auto_storage: SQLiteTrackIndex,
) -> None:
    await _seed_track(auto_storage, tmp_path, "a")
    await _seed_track(auto_storage, tmp_path, "b")
    await _seed_track(auto_storage, tmp_path, "c")
    provider = FakePlaylistProvider(
        {
            "pl-mix": _playlist("pl-mix", "a", "b"),
            "pl-run": _playlist("pl-run", "c"),
        }
    )
    _wire_registry_and_storage(monkeypatch, provider, auto_storage)
    mix_output = tmp_path / "playlists" / "mix.m3u8"
    run_output = tmp_path / "playlists" / "running.m3u8"
    run_output.parent.mkdir(parents=True)
    stale = "#EXTM3U\n#EXTINF:120,Old - Track\n../downloads/Artist/old.flac\n"
    run_output.write_text(stale, encoding="utf-8")
    _load_settings(
        tmp_path,
        monkeypatch,
        auto_update=True,
        interval_seconds=3600,
        playlists=[
            _playlist_entry("mix", "pl-mix", mix_output),
            _playlist_entry("running", "pl-run", run_output),
        ],
    )

    async with main_module.lifespan(FastAPI()):
        await _wait_until(
            lambda: (
                mix_output.exists()
                and parse_m3u8(run_output.read_text(encoding="utf-8"))
                == ["../downloads/Artist/c.flac"]
            )
        )

    assert parse_m3u8(mix_output.read_text(encoding="utf-8")) == [
        "../downloads/Artist/a.flac",
        "../downloads/Artist/b.flac",
    ]
    assert parse_m3u8(run_output.read_text(encoding="utf-8")) == [
        "../downloads/Artist/c.flac",
    ]
    assert provider.requested_ids == ["pl-mix", "pl-run"]


async def test_failing_playlist_does_not_stop_next_and_loop_survives(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    auto_storage: SQLiteTrackIndex,
) -> None:
    await _seed_track(auto_storage, tmp_path, "good")
    provider = FakePlaylistProvider(
        {"good": _playlist("good", "good")},
        failing={"bad"},
    )
    _wire_registry_and_storage(monkeypatch, provider, auto_storage)
    bad_output = tmp_path / "playlists" / "bad.m3u8"
    good_output = tmp_path / "playlists" / "good.m3u8"
    _load_settings(
        tmp_path,
        monkeypatch,
        auto_update=True,
        interval_seconds=45,
        playlists=[
            _playlist_entry("bad", "bad", bad_output),
            _playlist_entry("good", "good", good_output),
        ],
    )
    waits: list[float] = []

    async def fake_wait(stop_event: asyncio.Event, interval_seconds: float) -> None:
        waits.append(interval_seconds)
        if len(waits) == 1:
            return
        await stop_event.wait()

    monkeypatch.setattr(main_module, "_wait_for_next_auto_update", fake_wait)

    with capture_logs() as logs:
        async with main_module.lifespan(FastAPI()):
            await _wait_until(
                lambda: (
                    sum(
                        1
                        for log in logs
                        if log.get("event") == "playlist_sync_auto_update_summary"
                    )
                    >= 2
                )
            )

    assert provider.requested_ids == ["bad", "good", "bad", "good"]
    assert not bad_output.exists()
    assert good_output.exists()
    assert waits
    assert set(waits) == {45}
    failed_logs = [
        log for log in logs if log.get("event") == "playlist_sync_auto_update_failed"
    ]
    assert len(failed_logs) == 2
    for log in failed_logs:
        assert log["playlist"] == "bad"
        assert log["provider"] == "fake"
        assert log["error_type"] == "PlaylistSyncError"
        assert "provider failure for bad" in log["error"]
        assert log["duration_ms"] >= 0
        assert log["trace_id"]
    summaries = [
        log for log in logs if log.get("event") == "playlist_sync_auto_update_summary"
    ]
    assert summaries[0]["attempted"] == 2
    assert summaries[0]["failed"] == 1
    assert summaries[0]["changed"] == 1
    assert summaries[1]["attempted"] == 2
    assert summaries[1]["failed"] == 1
    assert summaries[1]["changed"] == 0
    assert summaries[0]["trace_id"] != summaries[1]["trace_id"]


async def test_interval_seconds_is_passed_to_wait_between_passes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    auto_storage: SQLiteTrackIndex,
) -> None:
    await _seed_track(auto_storage, tmp_path, "a")
    provider = FakePlaylistProvider({"pl-1": _playlist("pl-1", "a")})
    _wire_registry_and_storage(monkeypatch, provider, auto_storage)
    output = tmp_path / "playlists" / "mix.m3u8"
    _load_settings(
        tmp_path,
        monkeypatch,
        auto_update=True,
        interval_seconds=37,
        playlists=[_playlist_entry("mix", "pl-1", output)],
    )
    waits: list[float] = []
    entered_wait = asyncio.Event()

    async def record_wait(stop_event: asyncio.Event, interval_seconds: float) -> None:
        waits.append(interval_seconds)
        entered_wait.set()
        await stop_event.wait()

    monkeypatch.setattr(main_module, "_wait_for_next_auto_update", record_wait)

    async with main_module.lifespan(FastAPI()):
        await _wait_until(entered_wait.is_set)
        assert provider.requested_ids == ["pl-1"]

    assert waits == [37]


async def test_shutdown_cancels_auto_update_task_without_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    auto_storage: SQLiteTrackIndex,
) -> None:
    await _seed_track(auto_storage, tmp_path, "a")
    provider = FakePlaylistProvider({"pl-1": _playlist("pl-1", "a")})
    _wire_registry_and_storage(monkeypatch, provider, auto_storage)
    output = tmp_path / "playlists" / "mix.m3u8"
    _load_settings(
        tmp_path,
        monkeypatch,
        auto_update=True,
        interval_seconds=3600,
        playlists=[_playlist_entry("mix", "pl-1", output)],
    )
    loop = asyncio.get_running_loop()
    unhandled: list[dict[str, Any]] = []
    previous_handler = loop.get_exception_handler()

    def handler(_loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
        unhandled.append(context)

    loop.set_exception_handler(handler)
    try:
        async with main_module.lifespan(FastAPI()):
            await _wait_until(output.exists)
            await asyncio.sleep(0.02)
            started = loop.time()
        elapsed = loop.time() - started
    finally:
        loop.set_exception_handler(previous_handler)

    assert elapsed < 2.0
    assert unhandled == []
    assert [
        task
        for task in asyncio.all_tasks()
        if task.get_name() == "playlist-sync-auto-update"
    ] == []
    assert output.exists()


async def test_auto_update_pass_logs_fields_and_trace_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    auto_storage: SQLiteTrackIndex,
) -> None:
    await _seed_track(auto_storage, tmp_path, "a")
    provider = FakePlaylistProvider({"pl-1": _playlist("pl-1", "a")})
    registry = ProviderRegistry()
    registry.register(provider)
    output = tmp_path / "playlists" / "mix.m3u8"
    settings = _load_settings(
        tmp_path,
        monkeypatch,
        auto_update=True,
        interval_seconds=3600,
        playlists=[_playlist_entry("mix", "pl-1", output)],
    )

    with capture_logs() as logs:
        summary = await run_auto_update_pass(settings, registry, auto_storage)

    assert summary.attempted == 1
    assert summary.failed == 0
    assert summary.changed == 1
    assert summary.trace_id
    started = [
        log for log in logs if log.get("event") == "playlist_sync_auto_update_started"
    ]
    completed = [
        log for log in logs if log.get("event") == "playlist_sync_auto_update_completed"
    ]
    totals = [
        log for log in logs if log.get("event") == "playlist_sync_auto_update_summary"
    ]
    assert len(started) == 1
    assert len(completed) == 1
    assert len(totals) == 1
    assert started[0]["playlist"] == "mix"
    assert started[0]["provider"] == "fake"
    assert started[0]["trace_id"] == summary.trace_id
    result_log = completed[0]
    assert result_log["playlist"] == "mix"
    assert result_log["provider"] == "fake"
    assert result_log["duration_ms"] >= 0
    assert result_log["changed"] is True
    assert result_log["added"] == 1
    assert result_log["removed"] == 0
    assert result_log["missing"] == 0
    assert result_log["missing_local"] == 0
    assert result_log["trace_id"] == summary.trace_id
    summary_log = totals[0]
    assert summary_log["attempted"] == 1
    assert summary_log["failed"] == 0
    assert summary_log["changed"] == 1
    assert summary_log["trace_id"] == summary.trace_id

    with capture_logs() as second_logs:
        second = await run_auto_update_pass(settings, registry, auto_storage)

    assert second.trace_id != summary.trace_id
    assert second.changed == 0
    second_completed = [
        log
        for log in second_logs
        if log.get("event") == "playlist_sync_auto_update_completed"
    ]
    assert len(second_completed) == 1
    assert second_completed[0]["changed"] is False
    assert second_completed[0]["trace_id"] == second.trace_id


async def test_auto_update_pass_uses_trace_id_from_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    auto_storage: SQLiteTrackIndex,
) -> None:
    await _seed_track(auto_storage, tmp_path, "a")
    provider = FakePlaylistProvider({"pl-1": _playlist("pl-1", "a")})
    registry = ProviderRegistry()
    registry.register(provider)
    output = tmp_path / "playlists" / "mix.m3u8"
    settings = _load_settings(
        tmp_path,
        monkeypatch,
        auto_update=True,
        interval_seconds=3600,
        playlists=[_playlist_entry("mix", "pl-1", output)],
    )

    with bound_contextvars(trace_id="req-trace-42"):
        with capture_logs() as logs:
            summary = await run_auto_update_pass(settings, registry, auto_storage)

    assert summary.trace_id == "req-trace-42"
    auto_update_logs = [
        log
        for log in logs
        if str(log.get("event", "")).startswith("playlist_sync_auto_update_")
    ]
    assert auto_update_logs
    assert all(log["trace_id"] == "req-trace-42" for log in auto_update_logs)
