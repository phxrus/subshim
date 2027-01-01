"""HTTP stream/download tagging behavior per download mode (item 317).

Findings pinned here:

- Cached files served by ``/rest/stream`` and ``/rest/download`` are tagged
  once at download/promotion time through ``_tag_downloaded_file`` /
  ``apply_tags`` (``tagging.enabled``); ``Content-Length`` and ``Range``
  reflect the tagged file and requests never re-tag.
- With ``download.enabled=false`` a cache miss is pure provider passthrough:
  bytes are forwarded unchanged and untagged, no file is written.
- A tagging failure logs ``tagging_failed`` and serves the untagged file
  without HTTP 500.
"""

from __future__ import annotations

import asyncio
import io
import os
import struct
from collections.abc import AsyncGenerator, AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import FastAPI
from mutagen.id3 import ID3
from mutagen.mp4 import MP4
from structlog.testing import capture_logs

import subshim.api.routes as routes_module
import subshim.core.config as config_module
import subshim.services.stream as stream_module
from subshim.api.auth import get_current_client
from subshim.api.routers import media
from subshim.core.models import StreamHandle, Track
from subshim.core.provider import MusicProvider, ProviderRegistry
from subshim.core.tagging import apply_tags as real_apply_tags
from subshim.services.stream import StreamService
from subshim.storage.sqlite import SQLiteTrackIndex

RAW_AUDIO = b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\x00" * 64


def _mp4_data() -> bytes:
    """Minimal MP4/M4A structure valid for mutagen's MP4 atom writer."""
    mvhd = struct.pack(">I4sI", 108, b"mvhd", 0)
    mvhd += struct.pack(">IIII", 0, 0, 1000, 0)
    mvhd += struct.pack(">IhH", 0x00010000, 0x0100, 0)
    mvhd += b"\x00" * 8 + b"\x00" * 36 + b"\x00" * 24 + struct.pack(">I", 2)
    moov = struct.pack(">I", 8 + len(mvhd)) + b"moov" + mvhd
    ftyp = (
        struct.pack(">I", 28)
        + b"ftyp"
        + b"M4A "
        + struct.pack(">I", 0)
        + b"M4A mp42isom"
    )
    return ftyp + moov


RAW_MP4 = _mp4_data()


def _mp4_audio(data: bytes = RAW_MP4) -> StreamHandle:
    async def _chunks() -> AsyncIterator[bytes]:
        yield data

    return StreamHandle(_chunks(), "audio/mp4", len(data))


def _mp4_tags(data: bytes) -> Any:
    return MP4(io.BytesIO(data))


def _track() -> Track:
    return Track(
        id="mock:1",
        provider="mock",
        title="Title",
        artist="Artist",
        album="Album",
    )


def _audio(data: bytes = RAW_AUDIO) -> StreamHandle:
    async def _chunks() -> AsyncIterator[bytes]:
        yield data

    return StreamHandle(_chunks(), "audio/mpeg", len(data))


def _audio_with_type(content_type: str) -> StreamHandle:
    async def _chunks() -> AsyncIterator[bytes]:
        yield RAW_AUDIO

    return StreamHandle(_chunks(), content_type, len(RAW_AUDIO))


async def _wait_background(service: StreamService) -> None:
    for _ in range(500):
        if not service._background_tasks and not service._download_tasks:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("background tasks did not finish")


@pytest.fixture
async def route_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[tuple[Any, ...], None]:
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
        },  # type: ignore[arg-type]
        path_template="{artist}/{title}",
        tagging={"enabled": True, "embed_cover": False},  # type: ignore[arg-type]
        storage_mode="cache",
    )
    monkeypatch.setattr(config_module, "settings", settings)

    storage = SQLiteTrackIndex(settings.storage.sqlite_path)
    await storage.initialize()

    provider: Any = MagicMock(spec=MusicProvider)
    provider.id = "mock"
    provider.get_track = AsyncMock(return_value=_track())
    provider.open_stream = AsyncMock(side_effect=lambda *a, **k: _audio())
    provider.get_cover = AsyncMock(return_value=None)
    provider.close = AsyncMock()
    registry = ProviderRegistry()
    registry.register(provider)
    service = StreamService(registry, storage)

    async def _noop_enrich(track_id: str) -> None:
        return None

    monkeypatch.setattr(media, "_enrich_after_stream", _noop_enrich)
    app = FastAPI()
    app.include_router(media.router, prefix="/rest")
    app.dependency_overrides[get_current_client] = lambda: "testuser"
    monkeypatch.setattr(routes_module, "get_stream", lambda: service)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield settings, storage, provider, service, client

    await service.aclose()
    await storage.close()


def _final_path(settings: Any) -> Path:
    return Path(settings.download.downloads_dir) / "Artist" / "Title.mp3"


def _id3_text(data: bytes, frame: str) -> str:
    tags: Any = ID3(io.BytesIO(data))
    return str(tags[frame].text[0])


@pytest.mark.asyncio
async def test_cached_stream_serves_tagged_file_and_range_reflects_it(
    route_env: tuple[Any, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, _storage, provider, service, client = route_env
    spy = MagicMock(wraps=real_apply_tags)
    monkeypatch.setattr(stream_module, "apply_tags", spy)

    response = await client.get("/rest/stream", params={"id": "mock:1"})
    await _wait_background(service)

    final = _final_path(settings)
    tagged = final.read_bytes()
    assert response.status_code == 200
    assert tagged != RAW_AUDIO
    assert response.content == tagged
    assert response.headers["content-length"] == str(len(tagged))
    assert response.headers["accept-ranges"] == "bytes"
    assert _id3_text(response.content, "TIT2") == "Title"
    assert _id3_text(response.content, "TPE1") == "Artist"
    assert spy.call_count == 1
    assert provider.open_stream.await_count == 1

    provider.open_stream.reset_mock()
    spy.reset_mock()
    cached = await client.get("/rest/stream", params={"id": "mock:1"})
    assert cached.status_code == 200
    assert cached.content == tagged
    assert provider.open_stream.await_count == 0
    spy.assert_not_called()

    ranged = await client.get(
        "/rest/stream",
        params={"id": "mock:1"},
        headers={"Range": "bytes=0-9"},
    )
    assert ranged.status_code == 206
    assert ranged.content == tagged[:10]
    assert ranged.headers["content-length"] == "10"
    assert ranged.headers["content-range"] == f"bytes 0-9/{len(tagged)}"


@pytest.mark.asyncio
async def test_cached_download_serves_tagged_file(
    route_env: tuple[Any, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, _storage, provider, service, client = route_env
    spy = MagicMock(wraps=real_apply_tags)
    monkeypatch.setattr(stream_module, "apply_tags", spy)

    response = await client.get("/rest/download", params={"id": "mock:1"})
    await _wait_background(service)

    final = _final_path(settings)
    tagged = final.read_bytes()
    assert response.status_code == 200
    assert tagged != RAW_AUDIO
    assert response.content == tagged
    assert response.headers["content-length"] == str(len(tagged))
    assert response.headers["accept-ranges"] == "bytes"
    assert response.headers["content-disposition"].startswith("attachment;")
    assert _id3_text(response.content, "TIT2") == "Title"
    assert spy.call_count == 1
    assert provider.open_stream.await_count == 1


@pytest.mark.asyncio
async def test_downloads_disabled_is_pure_passthrough_for_both_routes(
    route_env: tuple[Any, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, storage, provider, service, client = route_env
    settings.download.enabled = False
    spy = MagicMock(wraps=real_apply_tags)
    monkeypatch.setattr(stream_module, "apply_tags", spy)

    stream_response = await client.get("/rest/stream", params={"id": "mock:1"})
    assert stream_response.status_code == 200
    assert stream_response.content == RAW_AUDIO
    assert stream_response.headers["content-length"] == str(len(RAW_AUDIO))
    assert stream_response.headers["accept-ranges"] == "bytes"

    download_response = await client.get("/rest/download", params={"id": "mock:1"})
    assert download_response.status_code == 200
    assert download_response.content == RAW_AUDIO
    assert download_response.headers["content-length"] == str(len(RAW_AUDIO))
    assert download_response.headers["content-disposition"].startswith("attachment;")

    assert provider.open_stream.await_count == 2
    spy.assert_not_called()
    assert await storage.get("mock", "1") is None
    assert service._background_tasks == set()
    assert service._download_tasks == {}
    assert not Path(settings.download.downloads_dir).exists()
    assert not Path(settings.download.persisted_dir).exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("content_type", "expected_header"),
    [
        ("audio/mpeg", 'attachment; filename="track.mp3"'),
        ("audio/mp3", 'attachment; filename="track.mp3"'),
        ("audio/flac", 'attachment; filename="track.flac"'),
        ("audio/ogg", 'attachment; filename="track.ogg"'),
        ("audio/m4a", 'attachment; filename="track.m4a"'),
        ("audio/mp4", 'attachment; filename="track.mp4"'),
        ("audio/opus", 'attachment; filename="track.opus"'),
        ("audio/wav", 'attachment; filename="track.wav"'),
    ],
)
async def test_download_content_disposition_uses_expected_extension(
    route_env: tuple[Any, ...],
    content_type: str,
    expected_header: str,
) -> None:
    settings, _storage, provider, _service, client = route_env
    settings.download.enabled = False
    provider.open_stream = AsyncMock(
        side_effect=lambda *a, **k: _audio_with_type(content_type)
    )

    response = await client.get("/rest/download", params={"id": "mock:1"})

    assert response.status_code == 200
    assert response.headers["content-type"] == content_type
    assert response.headers["content-disposition"] == expected_header


@pytest.mark.asyncio
async def test_download_content_disposition_keeps_quoted_fixed_filename(
    route_env: tuple[Any, ...],
) -> None:
    settings, _storage, provider, _service, client = route_env
    settings.download.enabled = False
    provider.open_stream = AsyncMock(
        side_effect=lambda *a, **k: _audio_with_type("audio/mpeg; charset=binary")
    )

    response = await client.get("/rest/download", params={"id": "mock:1"})

    assert response.status_code == 200
    assert response.headers["content-disposition"] == 'attachment; filename="track.mp3"'
    assert "\r" not in response.headers["content-disposition"]
    assert "\n" not in response.headers["content-disposition"]


@pytest.mark.asyncio
async def test_explicit_download_track_tags_when_background_disabled(
    route_env: tuple[Any, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, _storage, provider, service, client = route_env
    settings.download.enabled = False
    spy = MagicMock(wraps=real_apply_tags)
    monkeypatch.setattr(stream_module, "apply_tags", spy)

    mapping = await service.download_track("mock:1")
    await _wait_background(service)
    final = Path(settings.download.downloads_dir) / mapping.local_path
    tagged = final.read_bytes()
    assert tagged != RAW_AUDIO
    assert _id3_text(tagged, "TIT2") == "Title"
    assert spy.call_count == 1

    response = await client.get("/rest/stream", params={"id": "mock:1"})
    assert response.status_code == 200
    assert response.content == tagged
    assert response.headers["content-length"] == str(len(tagged))
    assert provider.open_stream.await_count == 1
    spy.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["/rest/stream", "/rest/download"])
async def test_tagging_failure_serves_untagged_file_and_logs(
    route_env: tuple[Any, ...],
    monkeypatch: pytest.MonkeyPatch,
    route: str,
) -> None:
    settings, _storage, provider, service, client = route_env
    monkeypatch.setattr(
        stream_module,
        "apply_tags",
        MagicMock(side_effect=ValueError("bad tags")),
    )

    with capture_logs() as events:
        response = await client.get(route, params={"id": "mock:1"})
    await _wait_background(service)

    final = _final_path(settings)
    assert response.status_code == 200
    assert response.content == RAW_AUDIO
    assert response.headers["content-length"] == str(len(RAW_AUDIO))
    assert final.read_bytes() == RAW_AUDIO
    assert any(event["event"] == "tagging_failed" for event in events)
    assert provider.open_stream.await_count == 1


def _serve_mp4(provider: Any) -> None:
    provider.open_stream.side_effect = lambda *a, **k: _mp4_audio()


@pytest.mark.asyncio
async def test_cached_flac_in_mp4_stream_is_tagged_and_served_as_audio_mp4(
    route_env: tuple[Any, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, _storage, provider, service, client = route_env
    _serve_mp4(provider)
    spy = MagicMock(wraps=real_apply_tags)
    monkeypatch.setattr(stream_module, "apply_tags", spy)

    response = await client.get(
        "/rest/stream", params={"id": "mock:1", "bitRate": "1411"}
    )
    await _wait_background(service)

    final = Path(settings.download.downloads_dir) / "Artist" / "Title.mp4"
    assert final.exists()
    assert not final.with_suffix(".flac").exists()
    tagged = final.read_bytes()
    assert tagged != RAW_MP4
    assert spy.call_count == 1
    assert spy.call_args.args[0].suffix == ".mp4"
    tags = _mp4_tags(tagged)
    assert tags["\xa9nam"] == ["Title"]
    assert tags["\xa9art"] == ["Artist"]

    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/mp4"
    assert response.content == tagged
    assert response.headers["content-length"] == str(len(tagged))
    assert response.headers["accept-ranges"] == "bytes"
    etag = response.headers["etag"]
    last_modified = response.headers["last-modified"]
    assert etag
    assert last_modified
    assert provider.open_stream.await_count == 1

    provider.open_stream.reset_mock()
    spy.reset_mock()
    cached = await client.get("/rest/stream", params={"id": "mock:1"})
    assert cached.status_code == 200
    assert cached.content == tagged
    assert cached.headers["etag"] == etag
    assert cached.headers["last-modified"] == last_modified
    assert provider.open_stream.await_count == 0
    spy.assert_not_called()

    ranged = await client.get(
        "/rest/stream",
        params={"id": "mock:1"},
        headers={"Range": "bytes=0-9"},
    )
    assert ranged.status_code == 206
    assert ranged.content == tagged[:10]
    assert ranged.headers["content-length"] == "10"
    assert ranged.headers["content-range"] == f"bytes 0-9/{len(tagged)}"
    assert ranged.headers["content-type"] == "audio/mp4"
    assert ranged.headers["etag"] == etag
    assert ranged.headers["last-modified"] == last_modified
    assert provider.open_stream.await_count == 0
    spy.assert_not_called()

    unsatisfiable = await client.get(
        "/rest/stream",
        params={"id": "mock:1"},
        headers={"Range": f"bytes={len(tagged)}-"},
    )
    assert unsatisfiable.status_code == 416
    assert unsatisfiable.headers["content-range"] == f"bytes */{len(tagged)}"
    assert final.read_bytes() == tagged
    assert provider.open_stream.await_count == 0
    spy.assert_not_called()


@pytest.mark.asyncio
async def test_cached_flac_in_mp4_download_route_serves_audio_mp4(
    route_env: tuple[Any, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, _storage, provider, service, client = route_env
    _serve_mp4(provider)
    spy = MagicMock(wraps=real_apply_tags)
    monkeypatch.setattr(stream_module, "apply_tags", spy)

    response = await client.get("/rest/download", params={"id": "mock:1"})
    await _wait_background(service)

    final = Path(settings.download.downloads_dir) / "Artist" / "Title.mp4"
    tagged = final.read_bytes()
    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/mp4"
    assert response.headers["content-disposition"] == 'attachment; filename="track.mp4"'
    assert response.content == tagged
    assert response.headers["content-length"] == str(len(tagged))
    assert _mp4_tags(response.content)["\xa9nam"] == ["Title"]
    assert spy.call_count == 1

    provider.open_stream.reset_mock()
    spy.reset_mock()
    cached = await client.get("/rest/download", params={"id": "mock:1"})
    assert cached.status_code == 200
    assert cached.content == tagged
    assert provider.open_stream.await_count == 0
    spy.assert_not_called()


@pytest.mark.asyncio
async def test_mp4_passthrough_when_downloads_disabled(
    route_env: tuple[Any, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, storage, provider, service, client = route_env
    settings.download.enabled = False
    _serve_mp4(provider)
    spy = MagicMock(wraps=real_apply_tags)
    monkeypatch.setattr(stream_module, "apply_tags", spy)

    stream_response = await client.get("/rest/stream", params={"id": "mock:1"})
    true_download = await client.get("/rest/download", params={"id": "mock:1"})
    for response in (stream_response, true_download):
        assert response.status_code == 200
        assert response.content == RAW_MP4
        assert response.headers["content-length"] == str(len(RAW_MP4))
        assert response.headers["content-type"] == "audio/mp4"
        assert response.headers["accept-ranges"] == "bytes"

    assert provider.open_stream.await_count == 2
    spy.assert_not_called()
    assert await storage.get("mock", "1") is None
    assert service._background_tasks == set()
    assert service._download_tasks == {}
    assert not Path(settings.download.downloads_dir).exists()
    assert not Path(settings.download.persisted_dir).exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["/rest/stream", "/rest/download"])
async def test_mp4_tagging_failure_serves_untagged_file_and_logs(
    route_env: tuple[Any, ...],
    monkeypatch: pytest.MonkeyPatch,
    route: str,
) -> None:
    settings, _storage, provider, service, client = route_env
    _serve_mp4(provider)
    monkeypatch.setattr(
        stream_module,
        "apply_tags",
        MagicMock(side_effect=ValueError("bad tags")),
    )

    with capture_logs() as events:
        response = await client.get(route, params={"id": "mock:1"})
    await _wait_background(service)

    final = Path(settings.download.downloads_dir) / "Artist" / "Title.mp4"
    assert response.status_code == 200
    assert response.content == RAW_MP4
    assert response.headers["content-length"] == str(len(RAW_MP4))
    assert response.headers["content-type"] == "audio/mp4"
    assert final.read_bytes() == RAW_MP4
    assert any(event["event"] == "tagging_failed" for event in events)
    assert provider.open_stream.await_count == 1
