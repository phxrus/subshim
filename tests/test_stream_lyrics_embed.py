"""Tests for optional lyrics tag embedding in StreamService.download_track."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from mutagen.id3 import ID3

import subshim.core.config as config_module
from subshim.adapters.lrclib import LrclibClient
from subshim.core.models import Track
from subshim.core.provider import MusicProvider, ProviderRegistry
from subshim.core.storage import TrackIndex, TrackMapping
from subshim.services.lyrics import LyricsService
from subshim.services.stream import StreamService


def _syncsafe(n: int) -> bytes:
    return bytes([(n >> 21) & 0x7F, (n >> 14) & 0x7F, (n >> 7) & 0x7F, n & 0x7F])


def _mp3_data() -> bytes:
    return b"ID3\x03\x00\x00" + _syncsafe(0) + b"\x00" * 64


class _Fetcher:
    """LyricsFetcher stub that counts fetch calls."""

    def __init__(self, payload: dict[str, Any] | None) -> None:
        self._payload = payload
        self.calls = 0

    async def fetch(self, track: Track) -> dict[str, Any] | None:
        self.calls += 1
        return self._payload

    async def aclose(self) -> None:
        return None


def _audio(data: bytes) -> Any:
    class _Handle:
        def __aiter__(self) -> AsyncIterator[bytes]:
            async def gen() -> AsyncIterator[bytes]:
                yield data

            return gen()

        async def close(self) -> None: ...

    return _Handle()


def _track() -> Track:
    return Track(
        id="mock:1",
        provider="mock",
        title="Title",
        artist="Artist",
        album="Album",
    )


@pytest.fixture
def env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[config_module.Settings, MagicMock, MagicMock, Any]:
    settings = config_module.Settings(
        upstreams=[{"name": "test", "type": "local", "default": True}],  # type: ignore[list-item]
        clients=[{"username": "u", "password": "p"}],  # type: ignore[list-item]
        storage={"sqlite_path": str(tmp_path / "library.db")},  # type: ignore[arg-type]
        download={"downloads_dir": str(tmp_path / "downloads")},  # type: ignore[arg-type]
        path_template="{artist}/{title}",
        tagging={
            "enabled": True,
            "embed_cover": False,
            "embed_lyrics": True,
        },  # type: ignore[arg-type]
    )
    monkeypatch.setattr(config_module, "settings", settings)
    storage = MagicMock(spec=TrackIndex)
    storage.get = AsyncMock(return_value=None)
    storage.upsert = AsyncMock()
    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"
    provider.get_track = AsyncMock(return_value=_track())
    provider.open_stream = AsyncMock(return_value=_audio(_mp3_data()))
    provider.get_cover = AsyncMock(return_value=None)
    registry = ProviderRegistry()
    registry.register(provider)

    def make(
        payload: dict[str, Any] | None,
    ) -> tuple[StreamService, _Fetcher]:
        fetcher = _Fetcher(payload)
        service = StreamService(registry, storage, LyricsService(fetcher))
        return service, fetcher

    return settings, storage, provider, make


async def _download(settings: config_module.Settings, service: StreamService) -> Path:
    mapping = await service.download_track("mock:1")
    return Path(settings.download.downloads_dir) / (mapping.local_path or "")


async def test_embed_lyrics_true_writes_tag_and_sidecar_once(
    env: tuple[config_module.Settings, MagicMock, MagicMock, Any],
) -> None:
    settings, _storage, provider, make = env
    service, fetcher = make(
        {
            "syncedLyrics": "[00:01.50] Hello\n[00:03.00] World",
            "artistName": "Artist",
        }
    )

    audio = await _download(settings, service)

    frames = ID3(audio).getall("USLT")
    assert len(frames) == 1
    assert frames[0].text == "Hello\nWorld"
    assert audio.with_suffix(".lrc").read_text("utf-8") == (
        "[au:Artist]\n[00:01.50] Hello\n[00:03.00] World\n"
    )
    assert fetcher.calls == 1
    provider.get_cover.assert_not_called()


async def test_embed_lyrics_false_writes_sidecar_without_tag(
    env: tuple[config_module.Settings, MagicMock, MagicMock, Any],
) -> None:
    settings, _storage, _provider, make = env
    settings.tagging.embed_lyrics = False
    service, fetcher = make({"plainLyrics": "First line\nSecond line"})

    audio = await _download(settings, service)

    assert ID3(audio).getall("USLT") == []
    assert audio.with_suffix(".lrc").read_text("utf-8") == ("First line\nSecond line\n")
    assert fetcher.calls == 1


async def test_embed_lyrics_with_tagging_disabled_writes_sidecar_only(
    env: tuple[config_module.Settings, MagicMock, MagicMock, Any],
) -> None:
    settings, _storage, _provider, make = env
    settings.tagging.enabled = False
    settings.tagging.embed_lyrics = True
    service, fetcher = make({"plainLyrics": "Hello"})

    audio = await _download(settings, service)

    assert audio.read_bytes() == _mp3_data()
    assert audio.with_suffix(".lrc").read_text("utf-8") == "Hello\n"
    assert fetcher.calls == 1


async def test_embed_lyrics_missing_lyrics_writes_no_tag_or_sidecar(
    env: tuple[config_module.Settings, MagicMock, MagicMock, Any],
) -> None:
    settings, _storage, _provider, make = env
    service, fetcher = make(None)

    audio = await _download(settings, service)

    tags = ID3(audio)
    assert tags.getall("USLT") == []
    assert tags.get("TIT2") is not None
    assert not audio.with_suffix(".lrc").exists()
    assert fetcher.calls == 1


async def test_single_lrclib_request_per_download(
    env: tuple[config_module.Settings, MagicMock, MagicMock, Any],
) -> None:
    settings, _storage, _provider, _make = env
    settings.tagging.embed_lyrics = True
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.url.path.endswith("/get")
        return httpx.Response(200, json={"plainLyrics": "Hello"})

    http = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url=settings.lyrics.base_url,
    )
    # Reuse the env's registry/storage through a fresh service with the LRCLIB client.
    storage: MagicMock = env[1]
    provider: MagicMock = env[2]
    registry = ProviderRegistry()
    registry.register(provider)
    service = StreamService(registry, storage, LyricsService(LrclibClient(http)))
    try:
        audio = await _download(settings, service)
    finally:
        await service.aclose()

    assert len(requests) == 1
    frames = ID3(audio).getall("USLT")
    assert len(frames) == 1
    assert frames[0].text == "Hello"
    assert audio.with_suffix(".lrc").read_text("utf-8") == "Hello\n"


async def test_existing_local_track_early_return_does_not_fetch_or_retag(
    env: tuple[config_module.Settings, MagicMock, MagicMock, Any],
) -> None:
    settings, storage, _provider, make = env
    local = Path(settings.download.downloads_dir) / "Artist" / "Title.mp3"
    local.parent.mkdir(parents=True)
    local.write_bytes(_mp3_data())
    storage.get = AsyncMock(
        return_value=TrackMapping(
            provider="mock",
            external_id="1",
            local_path="Artist/Title.mp3",
        )
    )
    service, fetcher = make({"plainLyrics": "Hello"})

    result = await service.download_track("mock:1")

    assert result.local_path == "Artist/Title.mp3"
    assert local.read_bytes() == _mp3_data()
    assert not local.with_suffix(".lrc").exists()
    assert fetcher.calls == 0
