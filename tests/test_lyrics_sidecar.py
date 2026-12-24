from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from structlog.testing import capture_logs

import subshim.core.config as config_module
from subshim.core.models import Quality, Track
from subshim.core.provider import MusicProvider, ProviderRegistry
from subshim.core.storage import TrackIndex
from subshim.services.lyrics import LyricsResult, LyricsService, ParsedLine, render_lrc
from subshim.services.stream import StreamService

_NO_ENV = (
    "SUBSHIM_DATA_DIR",
    "SUBSHIM_UPSTREAM_TYPE",
    "SUBSHIM_UPSTREAM_URL",
    "SUBSHIM_UPSTREAM_USER",
    "SUBSHIM_UPSTREAM_PASS",
    "SUBSHIM_CLIENT_USER",
    "SUBSHIM_CLIENT_PASS",
    "SUBSHIM_PATH_TEMPLATE",
    "SUBSHIM_STORAGE_MODE",
    "SUBSHIM_CACHE_TTL",
)


class _Fetcher:
    """LyricsFetcher stub returning a fixed payload or raising a fixed error."""

    def __init__(self, payload: dict[str, Any] | None, error: Exception | None) -> None:
        self._payload = payload
        self._error = error

    async def fetch(self, track: Track) -> dict[str, Any] | None:
        if self._error is not None:
            raise self._error
        return self._payload

    async def aclose(self) -> None:
        return None


def _audio(data: bytes) -> object:
    class _Handle:
        def __aiter__(self) -> AsyncIterator[bytes]:
            async def gen() -> AsyncIterator[bytes]:
                yield data

            return gen()

        async def close(self) -> None: ...

    return _Handle()


@pytest.fixture
def env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[config_module.Settings, MagicMock, Callable[..., StreamService]]:
    for name in _NO_ENV:
        monkeypatch.delenv(name, raising=False)
    settings = config_module.Settings(
        upstreams=[{"name": "test", "type": "local", "default": True}],  # type: ignore[list-item]
        clients=[{"username": "u", "password": "p"}],  # type: ignore[list-item]
        storage={"sqlite_path": str(tmp_path / "library.db")},  # type: ignore[arg-type]
        download={
            "downloads_dir": str(tmp_path / "downloads"),
            "enabled": False,
        },  # type: ignore[arg-type]
        path_template="{artist}/{title}",
        tagging={"enabled": False},  # type: ignore[arg-type]
    )
    monkeypatch.setattr(config_module, "settings", settings)
    storage = MagicMock(spec=TrackIndex)
    storage.get = AsyncMock(return_value=None)
    storage.upsert = AsyncMock()
    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"
    provider.get_track = AsyncMock(
        return_value=Track(id="mock:1", provider="mock", title="Title", artist="Artist")
    )
    provider.open_stream = AsyncMock(return_value=_audio(b"audio"))
    registry = ProviderRegistry()
    registry.register(provider)

    def make_service(
        payload: dict[str, Any] | None, error: Exception | None
    ) -> StreamService:
        return StreamService(registry, storage, LyricsService(_Fetcher(payload, error)))

    return settings, provider, make_service


async def _download(env: tuple[Any, ...], service: StreamService) -> Path:
    result = await service.download_track("mock:1", quality=Quality.LOSSLESS)
    return Path(env[0].download.downloads_dir) / (result.local_path or "")


async def _await_sidecar(service: StreamService) -> None:
    """Wait for the tracked background lyrics task to finish."""
    for _ in range(400):
        if not service._background_tasks:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("background lyrics task did not finish")


async def test_synced_lyrics_written_next_to_audio(env: tuple[Any, ...]) -> None:
    service = env[2]({"syncedLyrics": "[00:01.50] Hello\n[00:03.00] World"}, None)
    audio = await _download(env, service)
    await _await_sidecar(service)
    sidecar = audio.with_suffix(".lrc")
    assert sidecar.parent == audio.parent and sidecar.stem == audio.stem
    assert sidecar.read_text(encoding="utf-8") == (
        "[00:01.50] Hello\n[00:03.00] World\n"
    )


async def test_plain_lyrics_written_without_stamps(env: tuple[Any, ...]) -> None:
    service = env[2]({"plainLyrics": "First line\nSecond line"}, None)
    audio = await _download(env, service)
    await _await_sidecar(service)
    text = audio.with_suffix(".lrc").read_text("utf-8")
    assert text == "First line\nSecond line\n"
    assert "[" not in text


@pytest.mark.parametrize(
    ("payload", "error"),
    [(None, None), (None, RuntimeError("boom")), (None, TimeoutError("timeout"))],
)
async def test_no_lyrics_creates_no_sidecar(
    env: tuple[Any, ...], payload: dict[str, Any] | None, error: Exception | None
) -> None:
    service = env[2](payload, error)
    audio = await _download(env, service)
    await _await_sidecar(service)
    assert audio.is_file()
    assert not audio.with_suffix(".lrc").exists()


async def test_existing_sidecar_is_replaced(env: tuple[Any, ...]) -> None:
    sidecar = Path(env[0].download.downloads_dir) / "Artist" / "Title.lrc"
    sidecar.parent.mkdir(parents=True)
    sidecar.write_text("OLD", encoding="utf-8")
    service = env[2]({"plainLyrics": "New"}, None)
    await _download(env, service)
    await _await_sidecar(service)
    assert sidecar.read_text(encoding="utf-8") == "New\n"


async def test_stale_sidecar_is_kept_when_no_lyrics(env: tuple[Any, ...]) -> None:
    sidecar = Path(env[0].download.downloads_dir) / "Artist" / "Title.lrc"
    sidecar.parent.mkdir(parents=True)
    sidecar.write_text("OLD", encoding="utf-8")
    service = env[2](None, None)
    await _download(env, service)
    await _await_sidecar(service)
    assert sidecar.read_text(encoding="utf-8") == "OLD"


async def test_failed_sidecar_write_does_not_fail_download(
    env: tuple[Any, ...],
) -> None:
    service = env[2]({"plainLyrics": "New"}, None)
    (Path(env[0].download.downloads_dir) / "Artist" / "Title.lrc").mkdir(parents=True)
    audio = await _download(env, service)
    assert service._background_tasks
    with capture_logs() as events:
        await _await_sidecar(service)
    assert audio.is_file()
    assert service._background_tasks == set()
    assert any(event["event"] == "lyrics_sidecar_write_failed" for event in events)


async def test_sidecar_bytes_match_render_lrc_for_crlf_and_escaped_artist(
    env: tuple[Any, ...],
) -> None:
    service = env[2](
        {
            "artistName": "Te]st\r\nArtist",
            "syncedLyrics": "[00:12.50] Chorus\r\n[01:05.67] End\r\n",
        },
        None,
    )
    audio = await _download(env, service)
    await _await_sidecar(service)
    sidecar = audio.with_suffix(".lrc")
    expected = LyricsResult(
        synced=True,
        lines=[ParsedLine("Chorus", 12500), ParsedLine("End", 65670)],
        artist="Te]st\r\nArtist",
        artist_provided=True,
    )

    data = sidecar.read_bytes()
    assert data == render_lrc(expected).encode("utf-8")
    assert b"\r" not in data


async def test_sidecar_replace_leaves_no_tmp_file(env: tuple[Any, ...]) -> None:
    service = env[2]({"plainLyrics": "New"}, None)
    audio = await _download(env, service)
    await _await_sidecar(service)
    sidecar = audio.with_suffix(".lrc")
    tmp = sidecar.with_name(sidecar.name + ".tmp")
    assert sidecar.read_text(encoding="utf-8") == "New\n"
    assert not tmp.exists()


async def test_failed_sidecar_write_leaves_no_tmp_file(
    env: tuple[Any, ...],
) -> None:
    service = env[2]({"plainLyrics": "New"}, None)
    sidecar_dir = Path(env[0].download.downloads_dir) / "Artist" / "Title.lrc"
    sidecar_dir.mkdir(parents=True)
    await _download(env, service)
    await _await_sidecar(service)
    assert not (sidecar_dir.parent / "Title.lrc.tmp").exists()


async def test_failed_sidecar_render_keeps_existing_sidecar_and_no_tmp(
    env: tuple[Any, ...],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subshim.services.stream as stream_module

    sidecar = Path(env[0].download.downloads_dir) / "Artist" / "Title.lrc"
    sidecar.parent.mkdir(parents=True)
    sidecar.write_text("OLD", encoding="utf-8")
    service = env[2]({"plainLyrics": "New"}, None)

    def boom(result: LyricsResult) -> str:
        raise RuntimeError("render failed")

    monkeypatch.setattr(stream_module, "render_lrc", boom)
    await _download(env, service)
    await _await_sidecar(service)
    assert sidecar.read_text(encoding="utf-8") == "OLD"
    assert not sidecar.with_name(sidecar.name + ".tmp").exists()
