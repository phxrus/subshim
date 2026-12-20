"""Download-time lyrics: one LRCLIB fetch, .lrc sidecar and optional tag embedding."""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterator, Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from mutagen.flac import FLAC
from mutagen.id3 import ID3
from structlog.testing import capture_logs

import subshim.core.config as config_module
import subshim.services.stream as stream_module
from subshim.adapters.lrclib import LrclibClient
from subshim.core.models import Quality, Track
from subshim.core.provider import MusicProvider, ProviderRegistry
from subshim.core.storage import TrackIndex, TrackMapping
from subshim.services.lyrics import LyricsService
from subshim.services.stream import StreamService

Handler = Callable[[httpx.Request], httpx.Response]

LYRICS = {
    "artistName": "Artist",
    "syncedLyrics": "[00:01.50] Hello\n[00:03.00] World\n",
}


def _mp3_data() -> bytes:
    return b"ID3\x03\x00\x00" + b"\x00\x00\x00\x00" + b"\x00" * 64


def _flac_data() -> bytes:
    streaminfo = bytearray(34)
    streaminfo[0:2] = (4096).to_bytes(2, "big")
    streaminfo[2:4] = (4096).to_bytes(2, "big")
    streaminfo[10:12] = (44100 >> 4).to_bytes(2, "big")
    streaminfo[12] = ((44100 & 0xF) << 4) | ((2 - 1) << 1)
    streaminfo[13:18] = (15 << 36).to_bytes(5, "big")
    return b"fLaC" + b"\x80" + (34).to_bytes(3, "big") + bytes(streaminfo)


def _audio(data: bytes) -> object:
    class _Handle:
        def __aiter__(self) -> AsyncIterator[bytes]:
            async def gen() -> AsyncIterator[bytes]:
                yield data

            return gen()

        async def close(self) -> None:
            return None

    return _Handle()


def _track() -> Track:
    return Track(
        id="mock:1", provider="mock", title="Title", artist="Artist", album="Album"
    )


def _json_handler(payload: object, status: int = 200) -> Handler:
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/get")
        return httpx.Response(status, json=payload)

    return handle


def _lyrics_tag(path: Path) -> list[str]:
    if path.suffix == ".mp3":
        tags = ID3(path)
        return [
            str(frame.text) for key, frame in tags.items() if key.startswith("USLT")
        ]
    return list(FLAC(path).get("LYRICS") or [])


def _title_tag(path: Path) -> str | None:
    if path.suffix == ".mp3":
        frame = ID3(path).get("TIT2")
        return str(frame.text[0]) if frame is not None else None
    value = FLAC(path).get("TITLE")
    return value[0] if value else None


def _audio_path(settings: Any, local_path: str | None) -> Path:
    return Path(settings.download.downloads_dir) / (local_path or "")


@pytest.fixture
async def env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[tuple[Any, ...], None]:
    settings = config_module.Settings(
        upstreams=[{"name": "test", "type": "local", "default": True}],  # type: ignore[list-item]
        clients=[{"username": "u", "password": "p"}],  # type: ignore[list-item]
        storage={"sqlite_path": str(tmp_path / "library.db")},  # type: ignore[arg-type]
        download={
            "downloads_dir": str(tmp_path / "downloads"),
            "enabled": False,
        },  # type: ignore[arg-type]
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
    registry = ProviderRegistry()
    registry.register(provider)
    requests: list[httpx.Request] = []
    services: list[StreamService] = []

    def make_service(handler: Handler) -> StreamService:
        def record(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return handler(request)

        http = httpx.AsyncClient(
            transport=httpx.MockTransport(record),
            base_url="https://lrclib.test/api",
        )
        service = StreamService(registry, storage, LyricsService(LrclibClient(http)))
        services.append(service)
        return service

    yield settings, storage, provider, requests, make_service
    for service in services:
        await service.aclose()


@pytest.mark.parametrize(
    ("quality", "audio", "suffix"),
    [
        (Quality.HIGH, _mp3_data(), ".mp3"),
        (Quality.LOSSLESS, _flac_data(), ".flac"),
    ],
)
async def test_fresh_download_writes_sidecar_and_embeds_lyrics_once(
    env: tuple[Any, ...],
    quality: Quality,
    audio: bytes,
    suffix: str,
) -> None:
    settings, storage, provider, requests, make_service = env
    provider.open_stream.return_value = _audio(audio)
    service = make_service(_json_handler(LYRICS))

    mapping = await service.download_track("mock:1", quality=quality)

    path = _audio_path(settings, mapping.local_path)
    assert path.suffix == suffix
    assert path.read_bytes() != audio  # tags were written into the audio file
    assert path.with_suffix(".lrc").read_text(encoding="utf-8") == (
        "[au:Artist]\n[00:01.50] Hello\n[00:03.00] World\n"
    )
    assert _lyrics_tag(path) == ["Hello\nWorld"]
    assert len(requests) == 1
    storage.upsert.assert_awaited_once()


async def test_tagging_disabled_skips_tag_write_but_writes_sidecar(
    env: tuple[Any, ...],
) -> None:
    settings, storage, provider, requests, make_service = env
    settings.tagging.enabled = False
    original = _mp3_data()
    provider.open_stream.return_value = _audio(original)
    service = make_service(_json_handler(LYRICS))

    mapping = await service.download_track("mock:1")

    path = _audio_path(settings, mapping.local_path)
    assert path.read_bytes() == original
    assert path.with_suffix(".lrc").is_file()
    assert _lyrics_tag(path) == []
    assert len(requests) == 1
    storage.upsert.assert_awaited_once()


async def test_embed_lyrics_disabled_writes_tags_but_no_lyrics(
    env: tuple[Any, ...],
) -> None:
    settings, _storage, provider, requests, make_service = env
    settings.tagging.embed_lyrics = False
    provider.open_stream.return_value = _audio(_mp3_data())
    service = make_service(_json_handler(LYRICS))

    mapping = await service.download_track("mock:1")

    path = _audio_path(settings, mapping.local_path)
    assert path.with_suffix(".lrc").is_file()
    assert _lyrics_tag(path) == []
    assert _title_tag(path) == "Title"
    assert len(requests) == 1


@pytest.mark.parametrize(
    "handler",
    [
        _json_handler({"message": "not found"}, status=404),
        _json_handler({"syncedLyrics": None, "plainLyrics": ""}),
    ],
)
async def test_lrclib_miss_completes_download_without_sidecar_or_lyrics_tag(
    env: tuple[Any, ...], handler: Handler
) -> None:
    settings, _storage, provider, requests, make_service = env
    provider.open_stream.return_value = _audio(_mp3_data())
    service = make_service(handler)

    mapping = await service.download_track("mock:1")

    path = _audio_path(settings, mapping.local_path)
    assert path.is_file()
    assert not path.with_suffix(".lrc").exists()
    assert _lyrics_tag(path) == []
    assert _title_tag(path) == "Title"
    assert len(requests) == 1


async def test_tagging_failure_still_completes_download_and_logs(
    env: tuple[Any, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, storage, provider, requests, make_service = env
    provider.open_stream.return_value = _audio(_mp3_data())
    service = make_service(_json_handler(LYRICS))

    def boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("bad tags")

    monkeypatch.setattr(stream_module, "apply_tags", boom)
    with capture_logs() as events:
        mapping = await service.download_track("mock:1")

    path = _audio_path(settings, mapping.local_path)
    assert path.is_file()
    assert path.with_suffix(".lrc").is_file()
    assert any(event["event"] == "tagging_failed" for event in events)
    assert len(requests) == 1
    storage.upsert.assert_awaited_once()


async def test_lyrics_fetch_failure_logs_and_still_tags_download(
    env: tuple[Any, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, _storage, provider, requests, make_service = env
    provider.open_stream.return_value = _audio(_mp3_data())
    service = make_service(_json_handler(LYRICS))
    assert service._lyrics_service is not None
    monkeypatch.setattr(
        service._lyrics_service,
        "fetch",
        AsyncMock(side_effect=RuntimeError("lyrics down")),
    )

    with capture_logs() as events:
        mapping = await service.download_track("mock:1")

    path = _audio_path(settings, mapping.local_path)
    assert path.is_file()
    assert not path.with_suffix(".lrc").exists()
    assert _lyrics_tag(path) == []
    assert _title_tag(path) == "Title"
    assert any(event["event"] == "lyrics_sidecar_write_failed" for event in events)
    assert len(requests) == 0


async def test_sidecar_write_failure_still_embeds_lyrics(
    env: tuple[Any, ...],
) -> None:
    settings, _storage, provider, requests, make_service = env
    provider.open_stream.return_value = _audio(_mp3_data())
    service = make_service(_json_handler(LYRICS))
    sidecar = _audio_path(settings, "Artist/Title.lrc")
    sidecar.mkdir(parents=True)

    with capture_logs() as events:
        mapping = await service.download_track("mock:1")

    path = _audio_path(settings, mapping.local_path)
    assert path.is_file()
    assert sidecar.is_dir()
    assert _lyrics_tag(path) == ["Hello\nWorld"]
    assert any(event["event"] == "lyrics_sidecar_write_failed" for event in events)
    assert len(requests) == 1


async def test_already_local_track_skips_lyrics_fetch_and_retag(
    env: tuple[Any, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, storage, provider, requests, make_service = env
    path = _audio_path(settings, "Artist/Title.mp3")
    path.parent.mkdir(parents=True)
    path.write_bytes(_mp3_data())
    storage.get.return_value = TrackMapping(
        provider="mock", external_id="1", local_path="Artist/Title.mp3"
    )
    spy = MagicMock()
    monkeypatch.setattr(stream_module, "apply_tags", spy)
    service = make_service(_json_handler(LYRICS))

    result = await service.download_track("mock:1")

    assert result.local_path == "Artist/Title.mp3"
    provider.get_track.assert_not_called()
    provider.open_stream.assert_not_called()
    spy.assert_not_called()
    storage.upsert.assert_not_awaited()
    assert requests == []
    assert not path.with_suffix(".lrc").exists()
