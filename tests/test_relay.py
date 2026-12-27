"""Passthrough relay tests (ADR-0013) with a stub upstream, no network."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any, cast
from xml.etree import ElementTree as ET

import httpx
import pytest
from fastapi.responses import StreamingResponse
from starlette.requests import Request

import subshim.api.routes  # noqa: F401 - wraps routes before importing relay
from subshim.api.routers import relay as relay_module
from subshim.core.config import UpstreamConfig, get_settings
from subshim.core.upstream_state import UpstreamState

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
    upstream_state: UpstreamState | None = None,
) -> Request:
    pending = list(body or [b""])

    async def receive() -> dict[str, Any]:
        chunk = pending.pop(0) if pending else b""
        return {"type": "http.request", "body": chunk, "more_body": bool(pending)}

    app = SimpleNamespace(
        state=SimpleNamespace(upstream_state=upstream_state or UpstreamState())
    )
    scope: dict[str, Any] = {
        "type": "http",
        "method": method,
        "path": "/rest/getSong",
        "query_string": query.encode(),
        "headers": headers or [(b"host", b"evil.test")],
        "scheme": "http",
        "server": ("testserver", 80),
        "root_path": "",
        "app": app,
    }
    return Request(scope, receive)


def _patch(
    monkeypatch: pytest.MonkeyPatch,
    handler: Any,
    upstream: UpstreamConfig = UP,
) -> None:
    monkeypatch.setattr(relay_module, "_select_upstream", lambda: upstream)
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


async def test_passthrough_values_are_not_normalized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Successful relayed responses: identity normalized, payload values intact."""
    import subshim

    payload = (
        b'{"subsonic-response":{"status":"ok","version":"9.9.9",'
        b'"type":"upstream","serverVersion":"0.65.0","song":{'
        b'"id":"raw-upstream-id","year":"1960","isDir":"true"}}}'
    )
    state = _Stub()
    state.status = 200
    state.headers = {"content-type": "application/json; charset=utf-8"}
    state.stream = _Stream(_parts(payload[:20], payload[20:]))
    _patch(monkeypatch, state)

    response = await relay_module.relay(_request(query="id=7"), "getSong")

    assert isinstance(response, StreamingResponse) is False
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json; charset=utf-8"
    body = response.body
    data = __import__("json").loads(body)
    env = data["subsonic-response"]
    assert env["type"] == "subshim"
    assert env["serverVersion"] == subshim.__version__
    assert env["version"] == "9.9.9"
    assert env["song"] == {
        "id": "raw-upstream-id",
        "year": "1960",
        "isDir": "true",
    }


async def test_relay_preserves_hires_fields_untouched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = (
        b'{"subsonic-response":{"status":"ok","version":"1.16.1",'
        b'"type":"upstream","serverVersion":"0.65.0","song":{'
        b'"id":"up-1","bitDepth":24,"samplingRate":96000,'
        b'"channelCount":2,"bitRate":0}}}'
    )
    state = _Stub()
    state.status = 200
    state.headers = {"content-type": "application/json"}
    state.stream = _Stream(_parts(payload))
    _patch(monkeypatch, state)

    response = await relay_module.relay(_request(query="id=up-1"), "getSong")

    data = json.loads(bytes(response.body))
    assert data["subsonic-response"]["song"] == {
        "id": "up-1",
        "bitDepth": 24,
        "samplingRate": 96000,
        "channelCount": 2,
        "bitRate": 0,
    }


async def test_relayed_envelope_identity_normalized_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Relayed JSON envelope: type->subshim, serverVersion->installed version,
    payload fields and version untouched."""
    import subshim

    payload = (
        b'{"subsonic-response":{"status":"ok","version":"9.9.9",'
        b'"type":"upstream","serverVersion":"0.65.0","song":{'
        b'"id":"raw-upstream-id","year":"1960","isDir":"true"}}}'
    )
    state = _Stub()
    state.status = 200
    state.headers = {"content-type": "application/json; charset=utf-8"}
    state.stream = _Stream(_parts(payload))
    _patch(monkeypatch, state)

    response = await relay_module.relay(_request(query="id=7"), "getScanStatus")

    assert isinstance(response, StreamingResponse) is False
    assert response.status_code == 200
    body = response.body
    data = __import__("json").loads(body)
    env = data["subsonic-response"]
    assert env["type"] == "subshim"
    assert env["serverVersion"] == subshim.__version__
    assert env["version"] == "9.9.9"
    assert env["status"] == "ok"
    assert env["song"] == {
        "id": "raw-upstream-id",
        "year": "1960",
        "isDir": "true",
    }


async def test_relayed_envelope_identity_normalized_xml(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Relayed XML envelope: type->subshim, serverVersion->installed version,
    payload fields and version untouched."""
    import subshim

    payload = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<subsonic-response status="ok" version="9.9.9" type="upstream" '
        b'serverVersion="0.65.0"><scanStatus scanning="false" '
        b'lastScan="2026-12-20T18:45:00Z"/></subsonic-response>'
    )
    state = _Stub()
    state.status = 200
    state.headers = {"content-type": "application/xml"}
    state.stream = _Stream(_parts(payload))
    _patch(monkeypatch, state)

    response = await relay_module.relay(_request(query="id=7"), "getScanStatus")

    assert isinstance(response, StreamingResponse) is False
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/xml"
    body = response.body
    assert b'type="subshim"' in body
    assert b'serverVersion="' + subshim.__version__.encode() + b'"' in body
    assert b'status="ok"' in body
    assert b'version="9.9.9"' in body
    assert b'<scanStatus scanning="false" lastScan="2026-12-20T18:45:00Z"/>' in body


async def test_relayed_non_envelope_body_passthrough(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Non-JSON/non-XML bodies stream through unchanged (binary/media)."""
    payload = b"binary-audio-chunks"
    state = _Stub()
    state.status = 206
    state.headers = {"content-type": "audio/mpeg"}
    state.stream = _Stream(_parts(payload))
    _patch(monkeypatch, state)

    response = await relay_module.relay(_request(query="id=42"), "getSong")

    assert isinstance(response, StreamingResponse)
    assert response.status_code == 206
    body = b"".join([cast(bytes, chunk) async for chunk in response.body_iterator])
    assert body == payload


async def test_relayed_error_envelope_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Upstream HTTP >= 400 keeps the native subshim error envelope (idempotent)."""
    import subshim

    payload = (
        b'{"subsonic-response":{"status":"failed","version":"1.16.1",'
        b'"type":"subshim","serverVersion":"1.0.2.dev9",'
        b'"error":{"code":70,"message":"data not found"}}}'
    )
    state = _Stub()
    state.status = 404
    state.headers = {"content-type": "application/json"}
    state.stream = _Stream(_parts(payload))
    _patch(monkeypatch, state)

    response = await relay_module.relay(_request(query="id=7"), "getArtistInfo2")

    assert response.status_code == 200
    data = __import__("json").loads(response.body)
    env = data["subsonic-response"]
    assert env["status"] == "failed"
    assert env["error"] == {"code": 70, "message": "data not found"}
    assert env["type"] == "subshim"
    assert env["serverVersion"] == subshim.__version__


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


@pytest.mark.parametrize(
    ("verify", "ca_bundle", "expected"),
    [
        (True, "", True),
        (False, "", False),
        (True, "/etc/subshim/ca.pem", "/etc/subshim/ca.pem"),
    ],
)
def test_create_relay_client_passes_tls_options(
    monkeypatch: pytest.MonkeyPatch,
    verify: bool,
    ca_bundle: str,
    expected: bool | str,
) -> None:
    """The relay HTTP client receives the resolved verify setting."""
    captured: dict[str, Any] = {}

    class _FakeAsyncClient:
        def __init__(self, **kwargs: Any) -> None:
            captured.update(kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)

    relay_module.create_relay_client(30, verify=verify, ca_bundle=ca_bundle)

    assert captured["verify"] == expected
    assert captured["follow_redirects"] is False


async def test_relay_passes_upstream_tls_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Relay uses the selected upstream's verify/ca_bundle values."""
    state = _Stub()
    captured: dict[str, Any] = {}
    upstream = UpstreamConfig(
        name="up",
        type="subsonic",
        url=UP.url,
        verify=False,
    )

    def factory(
        timeout: int, *, verify: bool = True, ca_bundle: str = ""
    ) -> httpx.AsyncClient:
        captured.update(timeout=timeout, verify=verify, ca_bundle=ca_bundle)
        return httpx.AsyncClient(
            transport=httpx.MockTransport(state),
            timeout=httpx.Timeout(timeout),
            follow_redirects=False,
        )

    monkeypatch.setattr(relay_module, "_select_upstream", lambda: upstream)
    monkeypatch.setattr(relay_module, "create_relay_client", factory)

    response = await relay_module.relay(_request(), "getSong")

    assert isinstance(response, StreamingResponse)
    async for _ in response.body_iterator:
        pass
    assert captured["verify"] is False
    assert captured["ca_bundle"] == ""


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


async def test_standalone_uses_upstream_credentials_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Standalone relay carries upstream credentials, never client credentials."""
    upstream = UpstreamConfig(
        name="up",
        type="subsonic",
        url=UP.url,
        username="upstreamuser",
        password="upstreampass",
    )
    settings = SimpleNamespace(
        upstreams=[upstream],
        clients=[SimpleNamespace(username="clientuser", password="clientpass")],
        server=SimpleNamespace(
            mode="standalone", max_request_size=1024, request_timeout=5
        ),
    )
    monkeypatch.setattr(relay_module, "get_settings", lambda: settings)
    state = _Stub()
    _patch(monkeypatch, state, upstream)

    await relay_module.relay(
        _request(
            query="id=42&u=clientuser&p=clientpass&t=clienttoken&s=clientsalt",
            headers=[
                (b"host", b"evil.test"),
                (b"authorization", b"Basic Y2xpZW50OnBhc3M="),
                (b"cookie", b"subsonic_session=clienttoken; theme=dark"),
                (b"x-api-key", b"clientapikey"),
                (b"x-auth-token", b"clientauthtoken"),
                (b"x-session-id", b"clientsession"),
                (b"x-keep", b"yes"),
            ],
        ),
        "getSong",
    )

    sent = state.requests[0]
    assert sent.url.params["id"] == "42"
    assert sent.url.params["u"] == "upstreamuser"
    assert sent.url.params["p"] == "upstreampass"
    for name in ("t", "s"):
        assert name not in sent.url.params
    assert "authorization" not in sent.headers
    for name in ("x-api-key", "x-auth-token", "x-session-id"):
        assert name not in sent.headers
    assert sent.headers["x-keep"] == "yes"
    assert sent.headers["cookie"] == "theme=dark"
    text = str(sent.url) + repr(list(sent.headers.items()))
    for secret in ("clientuser", "clientpass", "clienttoken", "clientsalt"):
        assert secret not in text


async def test_standalone_uses_upstream_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A token-only upstream block supplies ``t`` and drops credential cookies."""
    upstream = UpstreamConfig(
        name="up",
        type="subsonic",
        url=UP.url,
        username="upstreamuser",
        token="upstreamtoken",
    )
    settings = SimpleNamespace(
        upstreams=[upstream],
        clients=[SimpleNamespace(username="clientuser", password="clientpass")],
        server=SimpleNamespace(
            mode="standalone", max_request_size=1024, request_timeout=5
        ),
    )
    monkeypatch.setattr(relay_module, "get_settings", lambda: settings)
    state = _Stub()
    _patch(monkeypatch, state, upstream)

    await relay_module.relay(
        _request(
            query="id=7&u=clientuser&p=clientpass",
            headers=[(b"cookie", b"u=clientuser")],
        ),
        "getSong",
    )

    sent = state.requests[0]
    assert sent.url.params["t"] == "upstreamtoken"
    assert sent.url.params["u"] == "upstreamuser"
    assert "p" not in sent.url.params
    assert "cookie" not in sent.headers
    assert "clientuser" not in str(sent.url) + repr(list(sent.headers.items()))


async def test_gateway_forwards_client_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Gateway relay leaves the client credentials for the upstream authority."""
    upstream = UpstreamConfig(
        name="up",
        type="subsonic",
        url=UP.url,
        username="upstreamuser",
        password="upstreampass",
    )
    settings = SimpleNamespace(
        upstreams=[upstream],
        clients=[],
        server=SimpleNamespace(
            mode="gateway", max_request_size=1024, request_timeout=5
        ),
    )
    monkeypatch.setattr(relay_module, "get_settings", lambda: settings)
    state = _Stub()
    _patch(monkeypatch, state, upstream)

    await relay_module.relay(
        _request(
            query="id=42&u=clientuser&p=clientpass",
            headers=[
                (b"authorization", b"Basic Y2xpZW50OnBhc3M="),
                (b"cookie", b"subsonic_session=clienttoken"),
                (b"x-api-key", b"clientapikey"),
                (b"x-auth-token", b"clientauthtoken"),
                (b"x-session-id", b"clientsession"),
                (b"x-keep", b"yes"),
            ],
        ),
        "getSong",
    )

    sent = state.requests[0]
    assert sent.url.params["u"] == "clientuser"
    assert sent.url.params["p"] == "clientpass"
    assert sent.headers["authorization"] == "Basic Y2xpZW50OnBhc3M="
    assert sent.headers["cookie"] == "subsonic_session=clienttoken"
    assert sent.headers["x-api-key"] == "clientapikey"
    assert sent.headers["x-auth-token"] == "clientauthtoken"
    assert sent.headers["x-session-id"] == "clientsession"
    assert sent.headers["x-keep"] == "yes"
    assert "upstreamuser" not in str(sent.url)


async def test_standalone_rewrites_form_body_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A form body carries upstream credentials, never the client's values."""
    upstream = UpstreamConfig(
        name="up",
        type="subsonic",
        url=UP.url,
        username="upstreamuser",
        password="upstreampass",
    )
    settings = SimpleNamespace(
        upstreams=[upstream],
        clients=[SimpleNamespace(username="clientuser", password="clientpass")],
        server=SimpleNamespace(
            mode="standalone", max_request_size=1024, request_timeout=5
        ),
    )
    monkeypatch.setattr(relay_module, "get_settings", lambda: settings)
    seen: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        await request.aread()
        seen.append(request)
        return httpx.Response(200, stream=_Stream(_parts(b"ok")))

    _patch(monkeypatch, handler, upstream)
    body = b"u=clientuser&p=clientpass&t=clienttoken&s=clientsalt&id=42&name=keep"

    response = await relay_module.relay(
        _request(
            method="POST",
            query="id=42",
            headers=[
                (b"content-type", b"application/x-www-form-urlencoded"),
                (b"content-length", str(len(body)).encode()),
            ],
            body=[body],
        ),
        "getSong",
    )
    assert isinstance(response, StreamingResponse)
    async for _ in response.body_iterator:
        pass

    sent = seen[0]
    assert sent.content == b"id=42&name=keep&u=upstreamuser&p=upstreampass"
    assert sent.headers["content-length"] == str(len(sent.content))
    assert sent.url.params["u"] == "upstreamuser"
    assert sent.url.params["p"] == "upstreampass"
    text = sent.content.decode() + str(sent.url)
    for secret in ("clientuser", "clientpass", "clienttoken", "clientsalt"):
        assert secret not in text


async def test_standalone_streams_non_form_body_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Octet-stream bodies are streamed as-is, even when they look like a form."""
    upstream = UpstreamConfig(
        name="up",
        type="subsonic",
        url=UP.url,
        username="upstreamuser",
        password="upstreampass",
    )
    settings = SimpleNamespace(
        upstreams=[upstream],
        clients=[SimpleNamespace(username="clientuser", password="clientpass")],
        server=SimpleNamespace(
            mode="standalone", max_request_size=1024, request_timeout=5
        ),
    )
    monkeypatch.setattr(relay_module, "get_settings", lambda: settings)
    seen: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        await request.aread()
        seen.append(request)
        return httpx.Response(200, stream=_Stream(_parts(b"ok")))

    _patch(monkeypatch, handler, upstream)
    body = b"u=clientuser&p=clientpass"

    response = await relay_module.relay(
        _request(
            method="POST",
            headers=[
                (b"content-type", b"application/octet-stream"),
                (b"content-length", str(len(body)).encode()),
            ],
            body=[body],
        ),
        "getSong",
    )
    assert isinstance(response, StreamingResponse)
    async for _ in response.body_iterator:
        pass

    sent = seen[0]
    assert sent.content == body
    assert sent.headers["content-length"] == str(len(body))


async def test_redacts_client_and_upstream_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = SimpleNamespace(
        upstreams=[
            UpstreamConfig(
                name="up",
                type="subsonic",
                url=UP.url,
                username="upstreamuser",
                password="upstreampass",
                token="upstreamtoken",
            )
        ],
        clients=[SimpleNamespace(username="clientuser", password="clientpass")],
        server=SimpleNamespace(
            mode="standalone", max_request_size=1024, request_timeout=5
        ),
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
        raise httpx.ConnectError(
            "down u=clientuser p=clientpass t=tokenval s=saltval "
            "upstreampass upstreamtoken upstreamuser clientpass"
        )

    monkeypatch.setattr(
        relay_module,
        "create_relay_client",
        lambda timeout: httpx.AsyncClient(
            transport=httpx.MockTransport(boom), timeout=httpx.Timeout(timeout)
        ),
    )
    query = "u=clientuser&p=clientpass&t=tokenval&s=saltval"

    response = await relay_module.relay(_request(query=query), "getSong")

    assert response.status_code == 200
    assert b"Upstream service unavailable" in response.body
    text = repr(logs.events) + repr(response.body)
    for secret in (
        "clientuser",
        "clientpass",
        "tokenval",
        "saltval",
        "upstreamuser",
        "upstreampass",
        "upstreamtoken",
    ):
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
    assert response.status_code == 200
    assert b"Upstream service unavailable" in response.body

    async def drain(request: httpx.Request) -> httpx.Response:
        await request.aread()
        return httpx.Response(200, stream=_Stream(_parts(b"ok")))

    _patch(monkeypatch, drain)
    oversized = _request(method="POST", body=[b"aaaa", b"aaaa"])
    assert (await relay_module.relay(oversized, "getSong")).status_code == 413

    oversized_form = _request(
        method="POST",
        headers=[(b"content-type", b"application/x-www-form-urlencoded")],
        body=[b"id=1", b"&x=2"],
    )
    assert (await relay_module.relay(oversized_form, "getSong")).status_code == 413


async def test_relay_logs_upstream_unreachable_once_then_suppresses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = SimpleNamespace(
        upstreams=[UP],
        clients=[],
        server=SimpleNamespace(
            mode="standalone", max_request_size=1024, request_timeout=5
        ),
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

    call_count = 0

    async def boom(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        raise httpx.ConnectError("down")

    monkeypatch.setattr(
        relay_module,
        "create_relay_client",
        lambda timeout: httpx.AsyncClient(
            transport=httpx.MockTransport(boom), timeout=httpx.Timeout(timeout)
        ),
    )

    state = UpstreamState(now=lambda: 0.0)  # fresh state per test

    await relay_module.relay(_request(upstream_state=state), "getSong")
    await relay_module.relay(_request(upstream_state=state), "getSong")
    await relay_module.relay(_request(upstream_state=state), "getSong")

    unreachable = [
        (event, kwargs)
        for event, kwargs in logs.events
        if kwargs.get("state_event") == "upstream_unreachable"
    ]
    assert len(unreachable) == 1
    assert unreachable[0][0] == "upstream unreachable"
    assert unreachable[0][1]["host"] == "upstream.example:4533"
    assert unreachable[0][1]["suppressing_repeats"] == 1
    assert unreachable[0][1]["suppressed_repeats"] == 0


async def test_relay_logs_still_down_after_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = SimpleNamespace(
        upstreams=[UP],
        clients=[],
        server=SimpleNamespace(
            mode="standalone", max_request_size=1024, request_timeout=5
        ),
    )
    monkeypatch.setattr(relay_module, "get_settings", lambda: settings)
    monkeypatch.setattr(relay_module, "_select_upstream", lambda: UP)

    class _Logs:
        def __init__(self) -> None:
            self.events: list[tuple[str, dict[str, Any]]] = []

        def warning(self, event: str, **kwargs: Any) -> None:
            self.events.append((event, kwargs))

        def info(self, event: str, **kwargs: Any) -> None:
            self.events.append((event, kwargs))

    logs = _Logs()
    monkeypatch.setattr(relay_module, "logger", logs)

    times = iter([0.0, 0.0, 120.0])

    async def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    monkeypatch.setattr(
        relay_module,
        "create_relay_client",
        lambda timeout: httpx.AsyncClient(
            transport=httpx.MockTransport(boom), timeout=httpx.Timeout(timeout)
        ),
    )

    state = UpstreamState(now=lambda: next(times))

    await relay_module.relay(
        _request(upstream_state=state), "getSong"
    )  # t=0 unreachable
    await relay_module.relay(
        _request(upstream_state=state), "getSong"
    )  # t=0 suppressed (same instant)
    await relay_module.relay(
        _request(upstream_state=state), "getSong"
    )  # t=120 still_down

    unreachable = [
        (event, kwargs)
        for event, kwargs in logs.events
        if kwargs.get("state_event") == "upstream_unreachable"
    ]
    still_down = [
        (event, kwargs)
        for event, kwargs in logs.events
        if kwargs.get("state_event") == "upstream_still_down"
    ]
    assert len(unreachable) == 1
    assert unreachable[0][1]["suppressed_repeats"] == 0
    assert len(still_down) == 1
    assert still_down[0][0] == "upstream still down"
    assert still_down[0][1]["suppressed_repeats"] == 1
    assert still_down[0][1]["down_s"] == 120.0


async def test_relay_logs_upstream_recovered_after_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = SimpleNamespace(
        upstreams=[UP],
        clients=[],
        server=SimpleNamespace(
            mode="standalone", max_request_size=1024, request_timeout=5
        ),
    )
    monkeypatch.setattr(relay_module, "get_settings", lambda: settings)
    monkeypatch.setattr(relay_module, "_select_upstream", lambda: UP)

    class _Logs:
        def __init__(self) -> None:
            self.events: list[tuple[str, dict[str, Any]]] = []

        def warning(self, event: str, **kwargs: Any) -> None:
            self.events.append((event, kwargs))

        def info(self, event: str, **kwargs: Any) -> None:
            self.events.append((event, kwargs))

    logs = _Logs()
    monkeypatch.setattr(relay_module, "logger", logs)

    times = iter([0.0, 0.0, 120.0])

    async def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    async def ok(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=_Stream(_parts(b"ok")))

    transport_mode = iter(["boom", "boom", "ok"])

    def make_client(timeout: float) -> httpx.AsyncClient:
        mode = next(transport_mode)

        async def handler(request: httpx.Request) -> httpx.Response:
            if mode == "boom":
                raise httpx.ConnectError("down")
            return httpx.Response(200, stream=_Stream(_parts(b"ok")))

        return httpx.AsyncClient(
            transport=httpx.MockTransport(handler), timeout=httpx.Timeout(timeout)
        )

    monkeypatch.setattr(relay_module, "create_relay_client", make_client)

    state = UpstreamState(now=lambda: next(times))

    await relay_module.relay(
        _request(upstream_state=state), "getSong"
    )  # t=0 unreachable
    await relay_module.relay(
        _request(upstream_state=state), "getSong"
    )  # t=0 suppressed
    response = await relay_module.relay(
        _request(upstream_state=state), "getSong"
    )  # t=120 recovered

    assert response.status_code == 200
    recovered = [
        (event, kwargs)
        for event, kwargs in logs.events
        if kwargs.get("state_event") == "upstream_recovered"
    ]
    assert len(recovered) == 1
    assert recovered[0][0] == "upstream recovered"
    assert recovered[0][1]["suppressed_repeats"] == 1
    assert recovered[0][1]["down_s"] == 120.0


async def test_artist_info_and_top_songs_degrade_when_relay_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(relay_module, "_select_upstream", lambda: None)

    artist = await relay_module.relay(_request(query="id=ar-1"), "getArtistInfo2")
    artist_json = __import__("json").loads(artist.body)["subsonic-response"]
    assert artist_json["status"] == "ok"
    assert artist_json["artistInfo2"] == {}

    songs = await relay_module.relay(_request(query="artist=ar-1"), "getTopSongs")
    songs_json = __import__("json").loads(songs.body)["subsonic-response"]
    assert songs_json["status"] == "ok"
    assert songs_json["topSongs"] == {"song": []}

    other = await relay_module.relay(_request(query="id=7"), "getSong")
    other_json = __import__("json").loads(other.body)["subsonic-response"]
    assert other_json["status"] == "failed"


async def test_artist_info_and_top_songs_degrade_when_upstream_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Name or service not known")

    _patch(monkeypatch, handler)

    artist = await relay_module.relay(_request(query="id=1"), "getArtistInfo2")
    artist_json = __import__("json").loads(artist.body)["subsonic-response"]
    assert artist.status_code == 200
    assert artist_json["status"] == "ok"
    assert artist_json["artistInfo2"] == {}
    assert "error" not in artist_json

    songs = await relay_module.relay(_request(query="id=1"), "getTopSongs.view")
    songs_json = __import__("json").loads(songs.body)["subsonic-response"]
    assert songs_json["status"] == "ok"
    assert songs_json["topSongs"] == {"song": []}


async def test_artist_info_and_top_songs_degrade_on_upstream_5xx_xml(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _Stub()
    state.status = 502
    state.headers = {"content-type": "text/plain"}
    state.stream = _Stream(_parts(b"bad gateway"))
    _patch(monkeypatch, state)

    response = await relay_module.relay(_request(query="f=xml&id=1"), "getTopSongs")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/xml")
    body = bytes(response.body).decode("utf-8")
    assert "<status>ok</status>" in body
    assert "<topSongs" in body
    assert "<error" not in body

    other = await relay_module.relay(_request(query="id=1"), "getSong")
    other_json = __import__("json").loads(other.body)["subsonic-response"]
    assert other_json["status"] == "failed"


_OPTIONAL_MEDIA_ENDPOINTS = [
    ("getPodcasts", "podcasts", "channel"),
    ("getNewestPodcasts", "newestPodcasts", "episode"),
    ("getVideos", "videos", "video"),
    ("getChatMessages", "chatMessages", "chatMessage"),
]


def _assert_empty_success(
    response: Any,
    response_format: str,
    key: str,
    child: str,
) -> None:
    assert response.status_code == 200
    if response_format == "xml":
        assert response.headers["content-type"].startswith("application/xml")
        root = ET.fromstring(bytes(response.body))  # noqa: S314 - server XML
        assert root.findtext("status") == "ok"
        assert root.find(key) is not None
        assert root.find("error") is None
    else:
        env = json.loads(bytes(response.body))["subsonic-response"]
        assert env["status"] == "ok"
        assert env[key] == {child: []}
        assert "error" not in env


@pytest.mark.parametrize("response_format", ["json", "xml"])
@pytest.mark.parametrize(("endpoint", "key", "child"), _OPTIONAL_MEDIA_ENDPOINTS)
async def test_optional_media_endpoints_degrade_when_relay_disabled(
    monkeypatch: pytest.MonkeyPatch,
    response_format: str,
    endpoint: str,
    key: str,
    child: str,
) -> None:
    monkeypatch.setattr(relay_module, "_select_upstream", lambda: None)

    response = await relay_module.relay(
        _request(query=f"f={response_format}"), endpoint
    )
    _assert_empty_success(response, response_format, key, child)


@pytest.mark.parametrize(("endpoint", "key", "child"), _OPTIONAL_MEDIA_ENDPOINTS)
async def test_optional_media_endpoints_degrade_when_upstream_unreachable(
    monkeypatch: pytest.MonkeyPatch,
    endpoint: str,
    key: str,
    child: str,
) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Name or service not known")

    _patch(monkeypatch, handler)

    response = await relay_module.relay(_request(query="f=json"), endpoint)
    _assert_empty_success(response, "json", key, child)


@pytest.mark.parametrize("response_format", ["json", "xml"])
@pytest.mark.parametrize("status", [410, 500, 501])
@pytest.mark.parametrize(("endpoint", "key", "child"), _OPTIONAL_MEDIA_ENDPOINTS)
async def test_optional_media_endpoints_degrade_on_unsupported_status(
    monkeypatch: pytest.MonkeyPatch,
    response_format: str,
    status: int,
    endpoint: str,
    key: str,
    child: str,
) -> None:
    state = _Stub()
    state.status = status
    state.headers = {"content-type": "text/plain"}
    state.stream = _Stream(_parts(b"not implemented"))
    _patch(monkeypatch, state)

    response = await relay_module.relay(
        _request(query=f"f={response_format}"), endpoint
    )
    _assert_empty_success(response, response_format, key, child)


@pytest.mark.parametrize(
    ("status", "expected_code"),
    [(400, 10), (401, 40), (403, 40), (404, 70), (405, 0), (422, 10)],
)
@pytest.mark.parametrize("endpoint", ["getPodcasts", "getChatMessages"])
async def test_optional_media_endpoints_preserve_4xx_errors(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    expected_code: int,
    endpoint: str,
) -> None:
    state = _Stub()
    state.status = status
    state.headers = {"content-type": "text/plain"}
    state.stream = _Stream(_parts(b"upstream error"))
    _patch(monkeypatch, state)

    response = await relay_module.relay(_request(query="f=json"), endpoint)
    env = json.loads(bytes(response.body))["subsonic-response"]
    assert env["status"] == "failed"
    assert env["error"]["code"] == expected_code


@pytest.mark.parametrize("endpoint", [row[0] for row in _OPTIONAL_MEDIA_ENDPOINTS])
async def test_optional_media_endpoints_preserve_upstream_subsonic_error(
    monkeypatch: pytest.MonkeyPatch,
    endpoint: str,
) -> None:
    payload = (
        b'{"subsonic-response":{"status":"failed",'
        b'"error":{"code":70,"message":"No such podcast"}}}'
    )
    state = _Stub()
    state.status = 404
    state.headers = {"content-type": "application/json"}
    state.stream = _Stream(_parts(payload))
    _patch(monkeypatch, state)

    response = await relay_module.relay(_request(query="f=json"), endpoint)
    env = json.loads(bytes(response.body))["subsonic-response"]
    assert env["status"] == "failed"
    assert env["error"] == {"code": 70, "message": "No such podcast"}


@pytest.mark.parametrize("endpoint", ["getArtistInfo2", "getTopSongs"])
async def test_info_endpoints_preserve_4xx_errors(
    monkeypatch: pytest.MonkeyPatch,
    endpoint: str,
) -> None:
    state = _Stub()
    state.status = 410
    state.headers = {"content-type": "text/plain"}
    state.stream = _Stream(_parts(b"gone"))
    _patch(monkeypatch, state)

    response = await relay_module.relay(_request(query="f=json&id=1"), endpoint)
    env = json.loads(bytes(response.body))["subsonic-response"]
    assert env["status"] == "failed"
    assert env["error"]["code"] == 70
