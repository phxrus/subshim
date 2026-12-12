"""Passthrough relay tests (ADR-0013) with a stub upstream, no network."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from fastapi.responses import StreamingResponse
from starlette.requests import Request

import subshim.api.routes  # noqa: F401 - wraps routes before importing relay
from subshim.api.routers import relay as relay_module
from subshim.core.config import UpstreamConfig, get_settings

UP = UpstreamConfig(name="up", type="subsonic", url="http://upstream.example:4533")


class _Stream(httpx.AsyncByteStream):
    def __init__(self, parts: AsyncIterator[bytes]) -> None:
        self.parts = parts

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for part in self.parts:
            yield part


async def _parts(*parts: bytes) -> AsyncIterator[bytes]:
    for part in parts:
        yield part


class _Stub:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.status = 200
        self.headers: dict[str, str] = {}
        self.stream = _Stream(_parts(b"ok"))

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status, headers=self.headers, stream=self.stream)


def _request(
    method: str = "GET",
    query: str = "",
    headers: list[tuple[bytes, bytes]] | None = None,
    body: list[bytes] | None = None,
) -> Request:
    pending = list(body or [b""])

    async def receive() -> dict[str, Any]:
        chunk = pending.pop(0) if pending else b""
        return {"type": "http.request", "body": chunk, "more_body": bool(pending)}

    scope: dict[str, Any] = {
        "type": "http",
        "method": method,
        "path": "/rest/getSong",
        "query_string": query.encode(),
        "headers": headers or [(b"host", b"evil.test")],
        "scheme": "http",
        "server": ("testserver", 80),
        "root_path": "",
        "app": None,
    }
    return Request(scope, receive)


def _patch(monkeypatch: pytest.MonkeyPatch, handler: Any) -> None:
    monkeypatch.setattr(relay_module, "_select_upstream", lambda: UP)
    monkeypatch.setattr(
        relay_module,
        "create_relay_client",
        lambda timeout: httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            timeout=httpx.Timeout(timeout),
            follow_redirects=False,
        ),
    )


async def test_relays_status_body_and_content_type(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _Stub()
    state.status, state.headers = 206, {"content-type": "audio/mpeg"}
    state.stream = _Stream(_parts(b"abc"))
    _patch(monkeypatch, state)

    response = await relay_module.relay(_request(query="id=42"), "getSong")

    assert isinstance(response, StreamingResponse)
    assert (response.status_code, response.headers["content-type"]) == (
        206,
        "audio/mpeg",
    )
    body = b"".join([cast(bytes, chunk) async for chunk in response.body_iterator])
    assert body == b"abc"
    assert str(state.requests[0].url) == f"{UP.url}/rest/getSong?id=42"


async def test_forwards_range_and_ignores_client_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _Stub()
    _patch(monkeypatch, state)

    await relay_module.relay(
        _request(
            headers=[
                (b"range", b"bytes=0-1"),
                (b"host", b"evil.test"),
                (b"x-forwarded-host", b"evil.test"),
            ]
        ),
        "getSong",
    )

    sent = state.requests[0]
    assert sent.headers["range"] == "bytes=0-1"
    assert sent.headers["host"] == "upstream.example:4533"
    assert sent.headers["x-forwarded-host"] == "evil.test"
    assert sent.url.host == "upstream.example"
    assert len(state.requests) == 1


async def test_redirect_is_not_followed_off_the_upstream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _Stub()
    state.status = 302
    state.headers = {"location": "http://evil.test/steal"}
    monkeypatch.setattr(relay_module, "_select_upstream", lambda: UP)
    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(state)

    def factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        return real_client(*args, transport=transport, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)

    response = await relay_module.relay(_request(), "getSong")

    assert response.status_code == 302
    assert response.headers["location"] == "http://evil.test/steal"
    assert len(state.requests) == 1
    assert state.requests[0].url.host == "upstream.example"


async def test_streams_without_buffering(monkeypatch: pytest.MonkeyPatch) -> None:
    state = _Stub()
    gate = asyncio.Event()

    async def gated() -> AsyncIterator[bytes]:
        yield b"first"
        await gate.wait()
        yield b"second"

    state.stream = _Stream(gated())
    _patch(monkeypatch, state)

    response = await relay_module.relay(_request(), "getSong")

    assert isinstance(response, StreamingResponse)
    iterator = response.body_iterator.__aiter__()
    assert await iterator.__anext__() == b"first"
    assert not gate.is_set()
    gate.set()
    assert [chunk async for chunk in iterator] == [b"second"]


async def test_strips_generic_proxy_headers_in_both_directions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _Stub()
    state.headers = {
        "proxy-authenticate": "Basic upstream",
        "proxy-custom": "drop-me",
        "x-keep": "yes",
    }
    _patch(monkeypatch, state)

    response = await relay_module.relay(
        _request(
            headers=[
                (b"proxy-authorization", b"Basic client"),
                (b"proxy-custom", b"drop-me"),
                (b"x-keep", b"yes"),
            ]
        ),
        "getSong",
    )
    assert isinstance(response, StreamingResponse)
    async for _ in response.body_iterator:
        pass

    sent = state.requests[0]
    assert "proxy-authorization" not in sent.headers
    assert "proxy-custom" not in sent.headers
    assert sent.headers["x-keep"] == "yes"
    assert "proxy-authenticate" not in response.headers
    assert "proxy-custom" not in response.headers
    assert response.headers["x-keep"] == "yes"


async def test_redacts_query_and_upstream_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = SimpleNamespace(
        upstreams=[
            UpstreamConfig(
                name="up", type="subsonic", url=UP.url, password="upstreampass"
            )
        ],
        server=SimpleNamespace(max_request_size=1024, request_timeout=5),
    )
    monkeypatch.setattr(relay_module, "get_settings", lambda: settings)
    monkeypatch.setattr(relay_module, "_select_upstream", lambda: UP)

    class _Logs:
        def __init__(self) -> None:
            self.events: list[tuple[str, dict[str, Any]]] = []

        def warning(self, event: str, **kwargs: Any) -> None:
            self.events.append((event, kwargs))

    logs = _Logs()
    monkeypatch.setattr(relay_module, "logger", logs)

    async def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down p=clientpass t=tokenval s=saltval upstreampass")

    monkeypatch.setattr(
        relay_module,
        "create_relay_client",
        lambda timeout: httpx.AsyncClient(
            transport=httpx.MockTransport(boom), timeout=httpx.Timeout(timeout)
        ),
    )
    query = "p=clientpass&t=tokenval&s=saltval"

    response = await relay_module.relay(_request(query=query), "getSong")

    assert response.status_code == 502
    text = repr(logs.events) + repr(response.body)
    for secret in ("clientpass", "tokenval", "saltval", "upstreampass"):
        assert secret not in text


async def test_error_and_limit_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings().server, "max_request_size", 4)
    _patch(monkeypatch, _Stub())

    monkeypatch.setattr(relay_module, "_select_upstream", lambda: None)
    response = await relay_module.relay(_request(), "getSong")
    assert response.status_code == 200
    assert b"Endpoint not supported by this server" in response.body

    monkeypatch.setattr(relay_module, "_select_upstream", lambda: UP)
    declared = _request(headers=[(b"content-length", b"8")])
    assert (await relay_module.relay(declared, "getSong")).status_code == 413

    async def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down p=secret")

    _patch(monkeypatch, boom)
    response = await relay_module.relay(_request(query="p=secret"), "getSong")
    assert response.status_code == 502

    async def drain(request: httpx.Request) -> httpx.Response:
        await request.aread()
        return httpx.Response(200, stream=_Stream(_parts(b"ok")))

    _patch(monkeypatch, drain)
    oversized = _request(method="POST", body=[b"aaaa", b"aaaa"])
    assert (await relay_module.relay(oversized, "getSong")).status_code == 413
