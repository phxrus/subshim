"""Tests for the 1.6.0 B5 download size quota."""

from __future__ import annotations

import asyncio
import errno
import os
import shutil
import stat
import time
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
from subshim.core.models import StreamHandle, Track
from subshim.core.provider import MusicProvider, ProviderRegistry
from subshim.core.storage import TrackMapping
from subshim.services.cache import CacheSweeper, DownloadQuotaSweeper
from subshim.services.stream import InsufficientSpaceError, StreamService
from subshim.storage.sqlite import SQLiteTrackIndex

AUDIO = b"audio-bytes" * 32
N = len(AUDIO)


def _audio() -> StreamHandle:
    async def gen() -> AsyncIterator[bytes]:
        yield AUDIO

    return StreamHandle(gen(), "audio/mpeg", len(AUDIO))


def _open_stream(*args: Any, **kwargs: Any) -> StreamHandle:
    return _audio()


def _track() -> Track:
    return Track(id="mock:1", provider="mock", title="T", artist="A")


def _write(path: Path, data: bytes, mtime: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, (mtime, mtime))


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
async def stream_env(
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
            "max_total_bytes": 0,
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


# --- configuration ---------------------------------------------------------


def test_max_total_bytes_defaults_to_zero() -> None:
    assert DownloadConfig().max_total_bytes == 0


def test_max_total_bytes_from_yaml_and_env(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(
        upstreams=[{"name": "test", "type": "local", "default": True}],  # type: ignore[list-item]
        clients=[{"username": "u", "password": "p"}],  # type: ignore[list-item]
        download={"max_total_bytes": 4096},  # type: ignore[arg-type]
        _env_file=None,  # type: ignore[call-arg]
    )
    assert settings.download.max_total_bytes == 4096

    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setenv("SUBSHIM_DOWNLOAD__MAX_TOTAL_BYTES", "2048")
    from_env = Settings(_env_file=None)  # type: ignore[call-arg]
    assert from_env.download.max_total_bytes == 2048

    overridden = Settings(
        upstreams=[{"name": "test", "type": "local", "default": True}],  # type: ignore[list-item]
        clients=[{"username": "u", "password": "p"}],  # type: ignore[list-item]
        download={"max_total_bytes": 4096},  # type: ignore[arg-type]
        _env_file=None,  # type: ignore[call-arg]
    )
    assert overridden.download.max_total_bytes == 2048


@pytest.mark.parametrize("bad", [-1, -99, 1.0, 1.5, True, False, "1.5", "true", "abc"])
def test_max_total_bytes_rejects_invalid_values(bad: Any) -> None:
    with pytest.raises(ValidationError, match="download.max_total_bytes"):
        DownloadConfig(max_total_bytes=bad)


@pytest.mark.parametrize("bad", ["-1", "1.5", "true"])
def test_max_total_bytes_env_invalid_rejected(
    bad: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setenv("SUBSHIM_DOWNLOAD__MAX_TOTAL_BYTES", bad)

    with pytest.raises(ValidationError, match="download.max_total_bytes"):
        Settings(_env_file=None)  # type: ignore[call-arg]


# --- DownloadQuotaSweeper unit tests ---------------------------------------


def test_disabled_zero_does_not_scan_or_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    old = downloads / "old.flac"
    _write(old, b"x" * 20, time.time() - 1000)

    def unexpected_iterdir(self: Path) -> Any:
        raise AssertionError("iterdir must not be called when quota is disabled")

    monkeypatch.setattr(Path, "iterdir", unexpected_iterdir)

    result = DownloadQuotaSweeper(downloads, 0).enforce()

    assert result.freed_bytes == 0
    assert result.removed_files == []
    assert result.total_bytes_before == 0
    assert old.exists()


def test_over_quota_deletes_oldest_until_within_limit(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    now = time.time()
    oldest = downloads / "oldest.flac"
    middle = downloads / "middle.flac"
    newest = downloads / "newest.flac"
    _write(oldest, b"a" * 10, now - 3000)
    _write(middle, b"b" * 10, now - 2000)
    _write(newest, b"c" * 10, now - 1000)

    with capture_logs() as logs:
        result = DownloadQuotaSweeper(downloads, 20).enforce()

    assert result.total_bytes_before == 30
    assert result.total_bytes_after == 20
    assert result.freed_bytes == 10
    assert result.removed_files == [str(oldest)]
    assert not oldest.exists()
    assert middle.exists()
    assert newest.exists()
    removed_logs = [e for e in logs if e.get("event") == "download_quota_file_removed"]
    assert len(removed_logs) == 1
    assert removed_logs[0]["path"] == str(oldest)
    assert removed_logs[0]["size_bytes"] == 10
    summary = [e for e in logs if e.get("event") == "download_quota_enforced"]
    assert len(summary) == 1
    assert summary[0]["freed_bytes"] == 10
    assert summary[0]["removed_files"] == 1
    assert summary[0]["removed_dirs"] == 0
    assert summary[0]["total_bytes_before"] == 30
    assert summary[0]["total_bytes_after"] == 20
    assert summary[0]["max_total_bytes"] == 20


@pytest.mark.parametrize("limit", [30, 31, 100])
def test_under_or_equal_quota_deletes_nothing(tmp_path: Path, limit: int) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    now = time.time()
    _write(downloads / "a.flac", b"a" * 10, now - 1000)
    _write(downloads / "b.flac", b"b" * 20, now - 500)

    with capture_logs() as logs:
        result = DownloadQuotaSweeper(downloads, limit).enforce()

    assert result.freed_bytes == 0
    assert result.removed_files == []
    assert result.total_bytes_before == 30
    assert result.total_bytes_after == 30
    assert (downloads / "a.flac").exists()
    assert (downloads / "b.flac").exists()
    assert [e for e in logs if e.get("event") == "download_quota_enforced"] == []


def test_quota_removes_empty_directories_and_logs_them(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    old = downloads / "old-artist" / "old-album" / "old.flac"
    new = downloads / "new-artist" / "new-album" / "new.flac"
    now = time.time()
    _write(old, b"a" * 40, now - 2000)
    _write(new, b"b" * 10, now - 1000)

    with capture_logs() as logs:
        result = DownloadQuotaSweeper(downloads, 10).enforce()

    assert not old.exists()
    assert new.exists()
    assert not old.parent.exists()
    assert not old.parent.parent.exists()
    assert new.parent.exists()
    assert result.freed_bytes == 40
    assert result.removed_files == [str(old)]
    dir_removal_logs = [e for e in logs if e.get("event") == "download_dir_removed"]
    assert {e["path"] for e in dir_removal_logs} == {
        str(old.parent),
        str(old.parent.parent),
    }
    summary = [e for e in logs if e.get("event") == "download_quota_enforced"]
    assert summary[0]["removed_dirs"] == 2


def test_persisted_and_outside_are_never_touched(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    persisted = tmp_path / "persisted"
    outside = tmp_path / "outside"
    now = time.time()
    old = downloads / "old.flac"
    _write(old, b"a" * 40, now - 3000)
    persisted_file = persisted / "old.flac"
    _write(persisted_file, b"p" * 40, now - 4000)
    outside_file = outside / "old.flac"
    _write(outside_file, b"o" * 40, now - 5000)

    result = DownloadQuotaSweeper(downloads, 10).enforce()

    assert result.removed_files == [str(old)]
    assert not old.exists()
    assert persisted_file.exists()
    assert outside_file.exists()


def test_nested_persisted_dir_excluded(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    persisted = downloads / "persisted"
    now = time.time()
    download_file = downloads / "old.flac"
    persisted_file = persisted / "old.flac"
    _write(download_file, b"a" * 20, now - 1000)
    _write(persisted_file, b"p" * 40, now - 3000)

    result = DownloadQuotaSweeper(downloads, 10, exclude_dir=persisted).enforce()

    assert result.total_bytes_before == 20
    assert result.freed_bytes == 20
    assert result.removed_files == [str(download_file)]
    assert not download_file.exists()
    assert persisted_file.exists()


def test_exclude_root_skips_entire_scan(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    old = downloads / "old.flac"
    _write(old, b"a" * 20, time.time() - 1000)

    result = DownloadQuotaSweeper(downloads, 10, exclude_dir=downloads).enforce()

    assert result.total_bytes_before == 0
    assert old.exists()


def test_protected_files_count_but_are_not_deleted(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    now = time.time()
    active = downloads / "active.flac"
    other = downloads / "other.flac"
    _write(active, b"a" * 20, now - 3000)
    _write(other, b"b" * 20, now - 1000)

    result = DownloadQuotaSweeper(
        downloads, 20, is_protected=lambda path: path == active
    ).enforce()

    assert result.total_bytes_before == 40
    assert result.freed_bytes == 20
    assert result.removed_files == [str(other)]
    assert active.exists()
    assert not other.exists()


def test_all_protected_logs_summary_without_removal(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    now = time.time()
    first = downloads / "first.flac"
    second = downloads / "second.flac"
    _write(first, b"a" * 20, now - 2000)
    _write(second, b"b" * 20, now - 1000)

    with capture_logs() as logs:
        result = DownloadQuotaSweeper(
            downloads, 10, is_protected=lambda path: True
        ).enforce()

    assert result.freed_bytes == 0
    assert result.removed_files == []
    assert result.total_bytes_after == 40
    assert first.exists()
    assert second.exists()
    summary = [e for e in logs if e.get("event") == "download_quota_enforced"]
    assert len(summary) == 1
    assert summary[0]["freed_bytes"] == 0
    assert summary[0]["removed_files"] == 0


def test_symlinks_are_skipped_and_outside_targets_untouched(
    tmp_path: Path,
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_file = outside / "target.flac"
    _write(outside_file, b"o" * 100, time.time() - 5000)
    file_link = downloads / "link.flac"
    os.symlink(outside_file, file_link)
    dir_link = downloads / "linkdir"
    os.symlink(outside, dir_link, target_is_directory=True)
    old = downloads / "old.flac"
    _write(old, b"a" * 20, time.time() - 1000)

    result = DownloadQuotaSweeper(downloads, 10).enforce()

    assert result.total_bytes_before == 20
    assert result.removed_files == [str(old)]
    assert not old.exists()
    assert file_link.is_symlink()
    assert dir_link.is_symlink()
    assert outside_file.exists()


def test_unlink_permission_error_logged_and_continues(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    now = time.time()
    locked = downloads / "locked.flac"
    other = downloads / "other.flac"
    newest = downloads / "newest.flac"
    _write(locked, b"a" * 20, now - 3000)
    _write(other, b"b" * 20, now - 2000)
    _write(newest, b"c" * 20, now - 1000)

    real_unlink = Path.unlink

    def failing_unlink(self: Path, missing_ok: bool = False) -> None:
        if self == locked:
            raise PermissionError(errno.EACCES, "locked", str(self))
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", failing_unlink)

    with capture_logs() as logs:
        result = DownloadQuotaSweeper(downloads, 40).enforce()

    assert result.freed_bytes == 20
    assert result.removed_files == [str(other)]
    assert locked.exists()
    assert not other.exists()
    assert newest.exists()
    warnings = [e for e in logs if e.get("event") == "download_quota_remove_failed"]
    assert len(warnings) == 1
    assert warnings[0]["log_level"] == "warning"
    assert warnings[0]["path"] == str(locked)
    assert warnings[0]["error"]


def test_missing_file_race_handled_without_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    now = time.time()
    vanished = downloads / "vanished.flac"
    newer = downloads / "newer.flac"
    _write(vanished, b"a" * 20, now - 3000)
    _write(newer, b"b" * 20, now - 1000)

    real_unlink = Path.unlink

    def failing_unlink(self: Path, missing_ok: bool = False) -> None:
        if self == vanished:
            raise FileNotFoundError(errno.ENOENT, "gone", str(self))
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", failing_unlink)

    with capture_logs() as logs:
        result = DownloadQuotaSweeper(downloads, 20).enforce()

    assert result.freed_bytes == 0
    assert result.removed_files == []
    assert result.total_bytes_after == 20
    assert newer.exists()
    assert [e for e in logs if e.get("event") == "download_quota_remove_failed"] == []


def test_dir_remove_permission_error_logged_and_continues(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = tmp_path / "downloads"
    old = downloads / "Artist" / "Album" / "old.flac"
    _write(old, b"a" * 30, time.time() - 1000)
    album = old.parent

    real_rmdir = Path.rmdir

    def failing_rmdir(self: Path) -> None:
        if self == album:
            raise PermissionError(errno.EACCES, "denied", str(self))
        real_rmdir(self)

    monkeypatch.setattr(Path, "rmdir", failing_rmdir)

    with capture_logs() as logs:
        result = DownloadQuotaSweeper(downloads, 10).enforce()

    assert result.removed_files == [str(old)]
    assert album.is_dir()
    warnings = [e for e in logs if e.get("event") == "download_dir_remove_failed"]
    assert len(warnings) == 1
    assert warnings[0]["path"] == str(album)


def test_scan_permission_error_logged_and_continues(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    blocked = downloads / "Blocked"
    blocked.mkdir()
    old = downloads / "old.flac"
    _write(old, b"a" * 20, time.time() - 1000)
    real_iterdir = Path.iterdir

    def failing_iterdir(self: Path) -> Any:
        if self == blocked:
            raise PermissionError(errno.EACCES, "denied", str(self))
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", failing_iterdir)

    with capture_logs() as logs:
        result = DownloadQuotaSweeper(downloads, 10).enforce()

    assert result.removed_files == [str(old)]
    warnings = [e for e in logs if e.get("event") == "download_quota_scan_failed"]
    assert len(warnings) == 1
    assert warnings[0]["path"] == str(blocked)


def test_lstat_errors_skipped_and_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    vanished = downloads / "vanished.flac"
    denied = downloads / "denied.flac"
    old = downloads / "old.flac"
    _write(vanished, b"v" * 20, time.time() - 2000)
    _write(denied, b"d" * 20, time.time() - 2000)
    _write(old, b"a" * 20, time.time() - 1000)
    real_lstat = Path.lstat
    seen: set[Path] = set()

    def fake_lstat(self: Path) -> os.stat_result:
        if self == vanished and self not in seen:
            seen.add(self)
            raise FileNotFoundError(errno.ENOENT, "gone", str(self))
        if self == denied and self not in seen:
            seen.add(self)
            raise PermissionError(errno.EACCES, "denied", str(self))
        return real_lstat(self)

    monkeypatch.setattr(Path, "lstat", fake_lstat)

    with capture_logs() as logs:
        result = DownloadQuotaSweeper(downloads, 10).enforce()

    assert result.total_bytes_before == 20
    assert result.removed_files == [str(old)]
    warnings = [e for e in logs if e.get("event") == "download_quota_scan_failed"]
    assert len(warnings) == 1
    assert warnings[0]["path"] == str(denied)


def test_non_regular_entry_is_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    special = downloads / "special"
    _write(special, b"s" * 20, time.time() - 1000)
    real_lstat = Path.lstat

    def fake_lstat(self: Path) -> os.stat_result:
        if self == special:
            return os.stat_result((stat.S_IFIFO | 0o600, 0, 0, 0, 0, 0, 0, 0, 0, 0))
        return real_lstat(self)

    monkeypatch.setattr(Path, "lstat", fake_lstat)

    result = DownloadQuotaSweeper(downloads, 10).enforce()

    assert result.total_bytes_before == 0
    assert result.removed_files == []
    assert special.exists()


# --- StreamService wiring and integration ----------------------------------


async def test_download_enforces_quota_and_deletes_oldest(
    stream_env: tuple[Any, Any, Any, Any, httpx.AsyncClient],
) -> None:
    settings, storage, _provider, service, _client = stream_env
    _set_download(settings, max_total_bytes=N * 2)
    downloads = Path(settings.download.downloads_dir)
    now = time.time()
    oldest = downloads / "oldest.flac"
    middle = downloads / "middle.flac"
    _write(oldest, b"a" * N, now - 3000)
    _write(middle, b"b" * N, now - 2000)

    with capture_logs() as logs:
        mapping = await service.download_track("mock:1")

    saved = downloads / mapping.local_path
    assert saved.read_bytes() == AUDIO
    assert await storage.get("mock", "1") is not None
    assert not oldest.exists()
    assert middle.exists()
    summary = [e for e in logs if e.get("event") == "download_quota_enforced"]
    assert len(summary) == 1
    assert summary[0]["freed_bytes"] == N
    assert summary[0]["removed_files"] == 1
    assert summary[0]["total_bytes_before"] == N * 3
    assert summary[0]["total_bytes_after"] == N * 2
    assert summary[0]["max_total_bytes"] == N * 2


async def test_quota_equal_boundary_allows_download_without_deletion(
    stream_env: tuple[Any, Any, Any, Any, httpx.AsyncClient],
) -> None:
    settings, _storage, _provider, service, _client = stream_env
    _set_download(settings, max_total_bytes=N * 2)
    downloads = Path(settings.download.downloads_dir)
    old = downloads / "old.flac"
    _write(old, b"a" * N, time.time() - 1000)

    mapping = await service.download_track("mock:1")

    assert (downloads / mapping.local_path).exists()
    assert old.exists()


async def test_zero_quota_skips_sweeper_entirely(
    stream_env: tuple[Any, Any, Any, Any, httpx.AsyncClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, _storage, _provider, service, _client = stream_env
    _set_download(settings, max_total_bytes=0)
    downloads = Path(settings.download.downloads_dir)
    old = downloads / "old.flac"
    _write(old, b"a" * (N * 5), time.time() - 1000)

    def unexpected(self: DownloadQuotaSweeper) -> Any:
        raise AssertionError("quota sweeper must not run when max_total_bytes is 0")

    monkeypatch.setattr(DownloadQuotaSweeper, "enforce", unexpected)

    mapping = await service.download_track("mock:1")

    assert (downloads / mapping.local_path).exists()
    assert old.exists()


async def test_just_written_download_is_protected_even_if_oldest(
    stream_env: tuple[Any, Any, Any, Any, httpx.AsyncClient],
) -> None:
    settings, storage, _provider, service, _client = stream_env
    _set_download(settings, max_total_bytes=N)
    downloads = Path(settings.download.downloads_dir)
    future = time.time() + 3600
    existing = downloads / "existing.flac"
    # The newly written file has the current mtime and is therefore the oldest
    # candidate; protection must keep it and remove the other file instead.
    _write(existing, b"e" * N, future)

    mapping = await service.download_track("mock:1")

    saved = downloads / mapping.local_path
    assert saved.read_bytes() == AUDIO
    assert await storage.get("mock", "1") is not None
    assert not existing.exists()


async def test_in_flight_downloads_are_protected(
    stream_env: tuple[Any, Any, Any, Any, httpx.AsyncClient],
) -> None:
    settings, _storage, _provider, service, _client = stream_env
    _set_download(settings, max_total_bytes=N * 3)
    downloads = Path(settings.download.downloads_dir)
    now = time.time()
    active_final = downloads / "active-final.flac"
    active_temp = downloads / "active-temp.flac.part"
    removable = downloads / "removable.flac"
    _write(active_final, b"f" * N, now - 3000)
    _write(active_temp, b"t" * N, now - 2500)
    _write(removable, b"r" * N, now - 2000)
    service._active_download_paths.add(active_final)
    service._active_temp_paths.add(active_temp)

    mapping = await service.download_track("mock:1")

    assert (downloads / mapping.local_path).exists()
    assert active_final.exists()
    assert active_temp.exists()
    assert not removable.exists()


async def test_persisted_dir_and_outside_untouched_by_download_quota(
    stream_env: tuple[Any, Any, Any, Any, httpx.AsyncClient],
) -> None:
    settings, _storage, _provider, service, _client = stream_env
    _set_download(settings, max_total_bytes=N)
    downloads = Path(settings.download.downloads_dir)
    persisted = Path(settings.download.persisted_dir)
    outside = downloads.parent / "outside"
    now = time.time()
    old = downloads / "old.flac"
    _write(old, b"a" * (N * 2), now - 3000)
    persisted_file = persisted / "old.flac"
    _write(persisted_file, b"p" * N, now - 4000)
    outside_file = outside / "old.flac"
    _write(outside_file, b"o" * N, now - 5000)

    mapping = await service.download_track("mock:1")

    assert (downloads / mapping.local_path).exists()
    assert not old.exists()
    assert persisted_file.exists()
    assert outside_file.exists()


async def test_quota_cleanup_exception_never_fails_download(
    stream_env: tuple[Any, Any, Any, Any, httpx.AsyncClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, storage, _provider, service, _client = stream_env
    _set_download(settings, max_total_bytes=N)

    def exploding(self: DownloadQuotaSweeper) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(DownloadQuotaSweeper, "enforce", exploding)

    with capture_logs() as logs:
        mapping = await service.download_track("mock:1")

    path = Path(settings.download.downloads_dir) / mapping.local_path
    assert path.read_bytes() == AUDIO
    assert await storage.get("mock", "1") is not None
    failures = [e for e in logs if e.get("event") == "download_quota_failed"]
    assert len(failures) == 1
    assert failures[0]["log_level"] == "warning"
    assert failures[0]["error"] == "boom"
    assert failures[0]["path"] == settings.download.downloads_dir


async def test_quota_unlink_error_logs_and_download_succeeds(
    stream_env: tuple[Any, Any, Any, Any, httpx.AsyncClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, storage, _provider, service, _client = stream_env
    _set_download(settings, max_total_bytes=N * 2)
    downloads = Path(settings.download.downloads_dir)
    now = time.time()
    locked = downloads / "locked.flac"
    other = downloads / "other.flac"
    _write(locked, b"l" * N, now - 2000)
    _write(other, b"o" * N, now - 1000)
    real_unlink = Path.unlink

    def failing_unlink(self: Path, missing_ok: bool = False) -> None:
        if self == locked:
            raise PermissionError(errno.EACCES, "locked", str(self))
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", failing_unlink)

    with capture_logs() as logs:
        mapping = await service.download_track("mock:1")

    saved = downloads / mapping.local_path
    assert saved.read_bytes() == AUDIO
    assert await storage.get("mock", "1") is not None
    assert locked.exists()
    assert not other.exists()
    failed = [e for e in logs if e.get("event") == "download_quota_remove_failed"]
    assert len(failed) == 1
    assert failed[0]["path"] == str(locked)


async def test_quota_symlinks_and_outside_targets_untouched_in_download(
    stream_env: tuple[Any, Any, Any, Any, httpx.AsyncClient],
) -> None:
    settings, _storage, _provider, service, _client = stream_env
    _set_download(settings, max_total_bytes=N)
    downloads = Path(settings.download.downloads_dir)
    outside = downloads.parent / "outside"
    outside.mkdir()
    outside_file = outside / "target.flac"
    now = time.time()
    _write(outside_file, b"o" * (N * 5), now - 5000)
    file_link = downloads / "link.flac"
    downloads.mkdir(parents=True, exist_ok=True)
    os.symlink(outside_file, file_link)
    dir_link = downloads / "linkdir"
    os.symlink(outside, dir_link, target_is_directory=True)
    old = downloads / "old.flac"
    _write(old, b"a" * (N * 2), now - 3000)

    mapping = await service.download_track("mock:1")

    assert (downloads / mapping.local_path).exists()
    assert not old.exists()
    assert file_link.is_symlink()
    assert dir_link.is_symlink()
    assert outside_file.exists()


async def test_min_free_guard_still_refuses_when_quota_configured(
    stream_env: tuple[Any, Any, Any, Any, httpx.AsyncClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, _storage, _provider, service, _client = stream_env
    _set_download(settings, max_total_bytes=N, min_free_bytes=1000)
    downloads = Path(settings.download.downloads_dir)
    old = downloads / "old.flac"
    _write(old, b"a" * (N * 2), time.time() - 1000)
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda _path: SimpleNamespace(total=10**12, used=0, free=999),
    )

    with pytest.raises(InsufficientSpaceError):
        await service.download_track("mock:1")

    assert old.exists()
    assert not (downloads / "A" / "T.mp3").exists()


async def test_ttl_sweep_unchanged_when_quota_configured(
    stream_env: tuple[Any, Any, Any, Any, httpx.AsyncClient],
) -> None:
    settings, storage, _provider, _service, _client = stream_env
    _set_download(settings, max_total_bytes=1)
    downloads = Path(settings.download.downloads_dir)
    downloads.mkdir(parents=True, exist_ok=True)
    expired = downloads / "old.flac"
    expired.write_bytes(b"a" * 20)
    mapping = TrackMapping(
        provider="mock",
        external_id="old",
        local_path="old.flac",
        title="Old",
        artist="Artist",
        downloaded_quality="lossless",
        downloaded_at="2020-01-01T00:00:00+00:00",
        state="tmp",
    )
    await storage.upsert(mapping)

    removed = await CacheSweeper(storage).purge_expired(ttl_minutes=10)

    assert removed == ["old.flac"]
    assert not expired.exists()
    assert await storage.get("mock", "old") is None


async def test_stream_request_succeeds_while_quota_cleanup_runs(
    stream_env: tuple[Any, Any, Any, Any, httpx.AsyncClient],
) -> None:
    settings, storage, provider, service, client = stream_env
    _set_download(settings, max_total_bytes=N)
    downloads = Path(settings.download.downloads_dir)
    old = downloads / "old.flac"
    _write(old, b"a" * (N * 2), time.time() - 1000)

    with capture_logs() as logs:
        response = await client.get("/stream", params={"id": "mock:1"})
        await _wait_downloads(service)

    assert response.status_code == 200
    assert response.content == AUDIO
    assert provider.open_stream.call_count == 1
    assert service._background_tasks == set()
    assert await storage.get("mock", "1") is not None
    assert (downloads / "A" / "T.mp3").exists()
    assert not old.exists()
    assert [e for e in logs if e.get("event") == "background_download_failed"] == []
