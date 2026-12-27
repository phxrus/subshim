"""End-to-end stream proxy tests against a fake Subsonic upstream HTTP client."""

from __future__ import annotations

import os
from collections.abc import AsyncGenerator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

import subshim.api.routes as routes_module
import subshim.core.config as config_module
from subshim.api.auth import get_current_client
from subshim.api.errors import SubsonicErrorMiddleware, register_error_handlers
from subshim.api.routers import media
from subshim.core.provider import ProviderRegistry
from subshim.core.storage import TrackMapping
from subshim.providers.subsonic.provider import SubsonicUpstreamProvider
from subshim.services.stream import StreamService
from subshim.storage.sqlite import SQLiteTrackIndex

AUDIO = bytes(range(256)) * 20
TOTAL = len(AUDIO)
BAD_ID_BODY = (
    b'{"subsonic-response":{"status":"failed","error":'
    b'{"code":70,"message":"Song not found"}}}'
)

Handler = Callable[[httpx.Request], httpx.Response]


def _audio_response(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200,
        content=AUDIO,
        headers={
            "Content-Type": "audio/mpeg",
            "Content-Length": str(TOTAL),
        },
        request=request,
    )


@pytest.fixture
async def stream_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[Any, None]:
    """Run one `/stream` request through the media router and a fake upstream."""
    for key in [k for k in os.environ if k.startswith("SUBSHIM_")]:
        monkeypatch.delenv(key, raising=False)

    settings = config_module.Settings(
        upstreams=[
            {  # type: ignore[list-item]
                "name": "up",
                "type": "subsonic",
                "url": "http://upstream.test",
                "default": True,
            }
        ],
        clients=[{"username": "u", "password": "p"}],  # type: ignore[list-item]
        storage={"sqlite_path": str(tmp_path / "library.db")},  # type: ignore[arg-type]
        download={
            "enabled": False,
            "downloads_dir": str(tmp_path / "downloads"),
            "persisted_dir": str(tmp_path / "persisted"),
        },  # type: ignore[arg-type]
        tagging={"enabled": False},  # type: ignore[arg-type]
    )
    monkeypatch.setattr(config_module, "settings", settings)

    storage = SQLiteTrackIndex(settings.storage.sqlite_path)
    await storage.initialize()

    app = FastAPI()
    app.add_middleware(SubsonicErrorMiddleware)
    register_error_handlers(app)
    app.include_router(media.router)
    app.dependency_overrides[get_current_client] = lambda: "testuser"

    async def run(
        handler: Handler,
        *,
        track_id: str = "subsonic_upstream:track1",
        headers: dict[str, str] | None = None,
    ) -> tuple[httpx.Response, list[httpx.Request]]:
        seen: list[httpx.Request] = []

        def recording(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return handler(request)

        provider = SubsonicUpstreamProvider({"url": "http://upstream.test"})
        await provider._api._client.aclose()
        provider._api._client = httpx.AsyncClient(
            transport=httpx.MockTransport(recording),
            base_url="http://upstream.test",
        )
        registry = ProviderRegistry()
        registry.register(provider)
        service = StreamService(registry, storage)
        monkeypatch.setattr(routes_module, "get_stream", lambda: service)

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            response = await client.get(
                "/stream", params={"id": track_id}, headers=headers
            )
        await service.aclose()
        await provider.close()
        return response, seen

    run_with_storage: Any = run
    run_with_storage.storage = storage
    yield run_with_storage
    await storage.close()


async def test_bad_id_returns_error_envelope_with_consistent_length(
    stream_env: Any,
) -> None:
    """A bad id is a Subsonic code 70 envelope, never a broken audio stream."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=BAD_ID_BODY,
            headers={
                "Content-Type": "application/json",
                "Content-Length": str(len(BAD_ID_BODY)),
            },
            request=request,
        )

    response, seen = await stream_env(
        handler, track_id="subsonic_upstream:does-not-exist"
    )

    assert response.status_code == 200
    envelope = response.json()["subsonic-response"]
    assert envelope["status"] == "failed"
    assert envelope["error"]["code"] == 70
    assert envelope["error"]["message"] == "Song not found"
    assert int(response.headers["content-length"]) == len(response.content)
    assert [request.method for request in seen] == ["GET"]


async def test_missing_local_file_returns_404_subsonic_code_70(
    stream_env: Any,
) -> None:
    """Metadata with a deleted media file answers 404 code 70, not 500."""
    storage = stream_env.storage
    await storage.upsert(
        TrackMapping(
            provider="subsonic_upstream",
            external_id="missing-file",
            local_path="Artist/deleted.mp3",
            downloaded_at="2026-12-27T00:00:00Z",
        )
    )

    response, seen = await stream_env(
        _audio_response, track_id="subsonic_upstream:missing-file"
    )

    assert response.status_code == 404
    envelope = response.json()["subsonic-response"]
    assert envelope["status"] == "failed"
    assert envelope["error"]["code"] == 70
    assert envelope["error"]["message"] == "Local file not found"
    assert seen == []


async def test_full_stream_uses_one_get_without_head_preflight(
    stream_env: Any,
) -> None:
    """Full stream works with one upstream GET and no HEAD request."""
    response, seen = await stream_env(_audio_response)

    assert response.status_code == 200
    assert response.content == AUDIO
    assert response.headers["content-length"] == str(TOTAL)
    assert response.headers["accept-ranges"] == "bytes"
    assert [request.method for request in seen] == ["GET"]
    assert seen[0].headers.get("range") is None


async def test_range_forwarded_and_206_relayed(stream_env: Any) -> None:
    """The Range header reaches the upstream and its 206 is relayed."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            206,
            content=AUDIO[:1024],
            headers={
                "Content-Type": "audio/mpeg",
                "Content-Length": "1024",
                "Content-Range": f"bytes 0-1023/{TOTAL}",
            },
            request=request,
        )

    response, seen = await stream_env(handler, headers={"Range": "bytes=0-1023"})

    assert seen[0].headers["range"] == "bytes=0-1023"
    assert response.status_code == 206
    assert response.headers["content-range"] == f"bytes 0-1023/{TOTAL}"
    assert response.headers["content-length"] == "1024"
    assert response.content == AUDIO[:1024]
    assert len(seen) == 1


async def test_range_ignored_by_upstream_is_sliced_locally(stream_env: Any) -> None:
    """When upstream returns 200, the proxy slices the requested range."""

    def handler(request: httpx.Request) -> httpx.Response:
        return _audio_response(request)

    response, seen = await stream_env(handler, headers={"Range": "bytes=0-1023"})

    assert seen[0].headers["range"] == "bytes=0-1023"
    assert response.status_code == 206
    assert response.headers["content-range"] == f"bytes 0-1023/{TOTAL}"
    assert response.headers["content-length"] == "1024"
    assert response.content == AUDIO[:1024]


async def test_open_ended_range(stream_env: Any) -> None:
    """An open-ended bytes=start- range returns the tail with a correct length."""

    def handler(request: httpx.Request) -> httpx.Response:
        return _audio_response(request)

    start = 2048
    response, _seen = await stream_env(handler, headers={"Range": f"bytes={start}-"})

    assert response.status_code == 206
    assert response.headers["content-range"] == f"bytes {start}-{TOTAL - 1}/{TOTAL}"
    assert response.headers["content-length"] == str(TOTAL - start)
    assert response.content == AUDIO[start:]


@pytest.mark.parametrize(
    ("range_value", "upstream_called"),
    [
        ("bytes=999999-", True),
        ("bytes=abc", False),
        ("bytes=0-abc", False),
        ("bytes=10-5", False),
        ("bytes=0-1,4-5", False),
        ("items=0-1", False),
        ("bytes=-", False),
    ],
)
async def test_invalid_range_returns_416(
    stream_env: Any, range_value: str, upstream_called: bool
) -> None:
    """Unsatisfiable or malformed ranges return 416, not a wrong 206."""
    response, seen = await stream_env(_audio_response, headers={"Range": range_value})

    assert response.status_code == 416
    if upstream_called:
        assert response.headers["content-range"] == f"bytes */{TOTAL}"
        assert len(seen) == 1
    else:
        assert seen == []


async def test_suffix_range(stream_env: Any) -> None:
    """A suffix range returns the last N bytes."""

    response, _seen = await stream_env(_audio_response, headers={"Range": "bytes=-4"})

    assert response.status_code == 206
    assert response.headers["content-range"] == f"bytes {TOTAL - 4}-{TOTAL - 1}/{TOTAL}"
    assert response.content == AUDIO[-4:]


async def test_range_ignored_with_unknown_length_streams_full_200(
    stream_env: Any,
) -> None:
    """Without a known total the proxy streams the full 200 response accurately."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            stream=httpx.ByteStream(AUDIO),
            headers={"Content-Type": "audio/mpeg"},
            request=request,
        )

    response, seen = await stream_env(handler, headers={"Range": "bytes=0-1023"})

    assert seen[0].headers["range"] == "bytes=0-1023"
    assert response.status_code == 200
    assert response.content == AUDIO


async def test_upstream_416_is_relayed(stream_env: Any) -> None:
    """A 416 from an upstream that honours Range is relayed as 416."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            416,
            headers={"Content-Range": f"bytes */{TOTAL}"},
            request=request,
        )

    response, _seen = await stream_env(handler, headers={"Range": "bytes=999999-"})

    assert response.status_code == 416
    assert response.headers["content-range"] == f"bytes */{TOTAL}"


async def test_upstream_416_without_content_range(stream_env: Any) -> None:
    """A 416 without an upstream Content-Range is still relayed as 416."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(416, request=request)

    response, _seen = await stream_env(handler, headers={"Range": "bytes=999999-"})

    assert response.status_code == 416
    assert "content-range" not in response.headers


def test_range_helpers_edge_cases() -> None:
    """Empty totals are unsatisfiable; signature-less callables are skipped."""
    from subshim.services.stream import (
        RangeNotSatisfiableError,
        _accepts_range_header,
        parse_range_header,
        resolve_byte_range,
    )

    with pytest.raises(RangeNotSatisfiableError) as exc_info:
        resolve_byte_range(parse_range_header("bytes=0-"), 0)
    assert exc_info.value.total == 0

    class BuiltinProvider:
        open_stream = len

    assert _accepts_range_header(BuiltinProvider()) is False  # type: ignore[arg-type]
