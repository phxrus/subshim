"""Subsonic error layer: auth, validation, upstream and unknown endpoints."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from xml.etree import ElementTree as ET

import httpx
import pytest
from fastapi.testclient import TestClient
from structlog.testing import capture_logs

from subshim.api.errors import parse_error_envelope, upstream_error
from subshim.api.main import create_app
from subshim.api.routers import relay as relay_module
from subshim.core.config import Settings, UpstreamConfig
from subshim.core.models import StreamHandle
from subshim.providers.subsonic.api import SubsonicError as UpstreamSubsonicError

UPSTREAM = UpstreamConfig(
    name="up", type="subsonic", url="http://upstream.example:4533"
)
GOOD = {"u": "testuser", "p": "testpass"}


@pytest.fixture
def strict_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    import subshim.core.config as config_module

    settings = Settings.model_validate(
        {
            "upstreams": [{"name": "test", "type": "local", "default": True}],
            "clients": [{"username": GOOD["u"], "password": GOOD["p"]}],
        }
    )
    monkeypatch.setattr(config_module, "settings", settings)
    return TestClient(create_app())


def _error(
    response: Any, response_format: str, status_code: int = 200
) -> tuple[str, int, str]:
    assert response.status_code == status_code
    if response_format == "xml":
        root = ET.fromstring(response.content)  # noqa: S314 - server-generated XML
        return (
            root.findtext("status") or "",
            int(root.findtext("error/code") or "-1"),
            root.findtext("error/message") or "",
        )
    body = response.json()["subsonic-response"]
    error = body["error"]
    return body["status"], error["code"], error["message"]


@pytest.mark.parametrize("response_format", ["json", "xml"])
@pytest.mark.parametrize(
    "credentials",
    [
        "",
        "u=testuser&p=wrong",
        "u=testuser&t=deadbeef&s=1234",
        "u=testuser&t=deadbeef",
    ],
)
def test_ping_rejects_bad_credentials(
    strict_client: TestClient,
    response_format: str,
    credentials: str,
) -> None:
    query = f"f={response_format}" + (f"&{credentials}" if credentials else "")
    response = strict_client.get(f"/rest/ping?{query}")

    status, code, message = _error(response, response_format)
    assert status == "failed"
    assert code in (40, 41)
    assert message


def test_ping_default_format_is_an_error_envelope(strict_client: TestClient) -> None:
    response = strict_client.get("/rest/ping")

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "failed"
    assert body["error"]["code"] == 40


@pytest.mark.parametrize("response_format", ["json", "xml"])
@pytest.mark.parametrize("endpoint", ["getMusicFolders", "getLicense"])
def test_other_endpoint_rejects_missing_credentials(
    strict_client: TestClient, response_format: str, endpoint: str
) -> None:
    response = strict_client.get(f"/rest/{endpoint}?f={response_format}")

    status, code, message = _error(response, response_format)
    assert status == "failed"
    assert code in (40, 41)
    assert message


@pytest.mark.parametrize("response_format", ["json", "xml"])
@pytest.mark.parametrize(
    "endpoint",
    [
        "setRating?id=mock:123",
        "getAlbum",
        "scrobble",
    ],
)
def test_missing_required_parameter_is_code_10(
    strict_client: TestClient,
    response_format: str,
    endpoint: str,
) -> None:
    separator = "&" if "?" in endpoint else "?"
    query = f"{endpoint}{separator}f={response_format}&u={GOOD['u']}&p={GOOD['p']}"
    response = strict_client.get(f"/rest/{query}")

    status, code, message = _error(response, response_format)
    assert status == "failed"
    assert code == 10
    assert "required parameter" in message.lower()


@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_invalid_parameter_is_code_10(
    strict_client: TestClient, response_format: str
) -> None:
    response = strict_client.get(
        "/rest/setRating",
        params={"id": "mock:123", "rating": "abc", "f": response_format, **GOOD},
    )

    status, code, message = _error(response, response_format)
    assert status == "failed"
    assert code == 10
    assert "invalid parameter" in message.lower()


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"not json",
        b"[]",
        b'{"subsonic-response":{"status":"ok"}}',
        b'{"subsonic-response":{"status":"failed","error":"bad"}}',
        b'{"subsonic-response":{"status":"failed","error":{"code":true}}}',
        b'{"subsonic-response":{"status":"failed","error":{"code":70,"message":5}}}',
    ],
)
def test_parse_error_envelope_rejects_non_error_payloads(payload: bytes) -> None:
    assert parse_error_envelope(payload) is None


def test_upstream_error_detects_http_status_error() -> None:
    class _StatusError(Exception):
        response = SimpleNamespace(status_code=404)

    assert upstream_error(_StatusError()) == (70, "Upstream returned HTTP 404")


@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_get_album_upstream_error_passes_code_without_unhandled_log(
    strict_client: TestClient,
    response_format: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subshim.api.routes as routes_module

    library = MagicMock()

    async def get_album(album_id: str) -> Any:
        raise UpstreamSubsonicError(70, "Album not found")

    library.get_album = get_album
    monkeypatch.setattr(routes_module, "get_library", lambda: library)

    with capture_logs() as logs:
        response = strict_client.get(
            "/rest/getAlbum",
            params={"id": "bad", "f": response_format, **GOOD},
        )

    status, code, message = _error(response, response_format)
    assert status == "failed"
    assert (code, message) == (70, "Album not found")
    events = [entry.get("event") for entry in logs]
    assert "unhandled_error" not in events
    assert "upstream_error" in events
    assert all("exception" not in entry for entry in logs)


@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_get_cover_art_upstream_error_body_becomes_envelope(
    strict_client: TestClient,
    response_format: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subshim.api.routes as routes_module

    payload = (
        b'{"subsonic-response":{"status":"failed",'
        b'"error":{"code":70,"message":"Cover not found"},'
        b'"type":"navidrome"}}'
    )
    stream = MagicMock()
    stream.get_cover = AsyncMock(return_value=payload)
    monkeypatch.setattr(routes_module, "get_stream", lambda: stream)

    response = strict_client.get(
        "/rest/getCoverArt",
        params={"id": "bad", "f": response_format, **GOOD},
    )

    status, code, message = _error(response, response_format, 404)
    assert status == "failed"
    assert (code, message) == (70, "Cover not found")


@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_get_cover_art_upstream_not_found_error_returns_404(
    strict_client: TestClient,
    response_format: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subshim.api.routes as routes_module

    stream = MagicMock()
    stream.get_cover = AsyncMock(
        side_effect=UpstreamSubsonicError(70, "Artwork not found")
    )
    monkeypatch.setattr(routes_module, "get_stream", lambda: stream)

    response = strict_client.get(
        "/rest/getCoverArt",
        params={"id": "bad", "f": response_format, **GOOD},
    )

    status, code, message = _error(response, response_format, 404)
    assert status == "failed"
    assert (code, message) == (70, "Artwork not found")


@pytest.mark.parametrize("response_format", ["json", "xml"])
@pytest.mark.parametrize("status_code", [404, 410])
def test_get_cover_art_upstream_http_error_returns_404(
    strict_client: TestClient,
    response_format: str,
    status_code: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subshim.api.routes as routes_module

    class _MissingArtwork(Exception):
        response = SimpleNamespace(status_code=status_code)

    stream = MagicMock()
    stream.get_cover = AsyncMock(side_effect=_MissingArtwork())
    monkeypatch.setattr(routes_module, "get_stream", lambda: stream)

    response = strict_client.get(
        "/rest/getCoverArt",
        params={"id": "bad", "f": response_format, **GOOD},
    )

    status, code, message = _error(response, response_format, 404)
    assert status == "failed"
    assert (code, message) == (70, f"Upstream returned HTTP {status_code}")


@pytest.mark.parametrize("response_format", ["json", "xml"])
@pytest.mark.parametrize("failure", ["none", "not_implemented"])
def test_get_cover_art_unavailable_returns_404(
    strict_client: TestClient,
    response_format: str,
    failure: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subshim.api.routes as routes_module

    stream = MagicMock()
    if failure == "none":
        stream.get_cover = AsyncMock(return_value=None)
    else:
        stream.get_cover = AsyncMock(side_effect=NotImplementedError)
    monkeypatch.setattr(routes_module, "get_stream", lambda: stream)

    response = strict_client.get(
        "/rest/getCoverArt",
        params={"id": "bad", "f": response_format, **GOOD},
    )

    status, code, message = _error(response, response_format, 404)
    assert status == "failed"
    assert (code, message) == (70, "Cover art not available")


def test_stream_upstream_error_passes_code(
    strict_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subshim.api.routes as routes_module

    stream = MagicMock()
    stream.open_stream = AsyncMock(
        side_effect=UpstreamSubsonicError(70, "Track not found")
    )
    monkeypatch.setattr(routes_module, "get_stream", lambda: stream)

    response = strict_client.get(
        "/rest/stream",
        params={"id": "bad", "f": "json", **GOOD},
    )

    status, code, message = _error(response, "json")
    assert status == "failed"
    assert (code, message) == (70, "Track not found")
    assert stream.open_stream.await_count == 1


def _patch_media_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    import subshim.api.routers.media as media_module

    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr(
        media_module,
        "asyncio",
        SimpleNamespace(sleep=fake_sleep, create_task=asyncio.create_task),
    )
    return sleeps


def test_stream_success_on_first_attempt_does_not_retry(
    strict_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subshim.api.routes as routes_module

    sleeps = _patch_media_sleep(monkeypatch)

    async def chunks() -> AsyncIterator[bytes]:
        yield b"audio"

    handle = StreamHandle(chunks(), "audio/mpeg", 5)
    stream = MagicMock()
    stream.open_stream = AsyncMock(return_value=handle)
    monkeypatch.setattr(routes_module, "get_stream", lambda: stream)

    response = strict_client.get(
        "/rest/stream", params={"id": "mock:1", "f": "json", **GOOD}
    )

    assert response.status_code == 200
    assert response.content == b"audio"
    assert stream.open_stream.await_count == 1
    assert sleeps == []


def test_stream_open_retry_after_failure_then_success(
    strict_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subshim.api.routes as routes_module

    sleeps = _patch_media_sleep(monkeypatch)

    async def chunks() -> AsyncIterator[bytes]:
        yield b"audio"

    handle = StreamHandle(chunks(), "audio/mpeg", 5)
    stream = MagicMock()
    stream.open_stream = AsyncMock(
        side_effect=[httpx.ConnectError("network down"), handle]
    )
    monkeypatch.setattr(routes_module, "get_stream", lambda: stream)

    with capture_logs() as logs:
        response = strict_client.get(
            "/rest/stream", params={"id": "mock:1", "f": "json", **GOOD}
        )

    assert response.status_code == 200
    assert response.content == b"audio"
    assert stream.open_stream.await_count == 2
    assert sleeps == [0.5]
    retry_events = [
        entry for entry in logs if entry.get("event") == "stream_open_retry"
    ]
    assert len(retry_events) == 1
    assert retry_events[0]["track_id"] == "mock:1"


@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_stream_open_failure_after_retry_returns_502_before_headers(
    strict_client: TestClient,
    response_format: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subshim.api.routes as routes_module

    sleeps = _patch_media_sleep(monkeypatch)
    stream = MagicMock()
    stream.open_stream = AsyncMock(side_effect=httpx.ConnectError("network down"))
    monkeypatch.setattr(routes_module, "get_stream", lambda: stream)

    response = strict_client.get(
        "/rest/stream", params={"id": "mock:1", "f": response_format, **GOOD}
    )

    assert response.status_code == 502
    assert stream.open_stream.await_count == 2
    assert sleeps == [0.5]
    expected_type = (
        "application/json" if response_format == "json" else "application/xml"
    )
    assert response.headers["content-type"].startswith(expected_type)
    assert "accept-ranges" not in response.headers
    status, code, message = _error(response, response_format, 502)
    assert status == "failed"
    assert (code, message) == (0, "Stream failed: network down")


def test_stream_range_not_satisfiable_is_416_without_retry(
    strict_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subshim.api.routes as routes_module
    from subshim.services.stream import RangeNotSatisfiableError

    sleeps = _patch_media_sleep(monkeypatch)
    stream = MagicMock()
    stream.open_stream = AsyncMock(side_effect=RangeNotSatisfiableError(100))
    monkeypatch.setattr(routes_module, "get_stream", lambda: stream)

    response = strict_client.get(
        "/rest/stream",
        params={"id": "mock:1", "f": "json", **GOOD},
        headers={"Range": "bytes=200-300"},
    )

    assert response.status_code == 416
    assert response.headers["content-range"] == "bytes */100"
    assert stream.open_stream.await_count == 1
    assert sleeps == []


def test_download_upstream_error_passes_code(
    strict_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subshim.api.routes as routes_module

    stream = MagicMock()
    stream.open_stream = AsyncMock(
        side_effect=UpstreamSubsonicError(70, "Track not found")
    )
    monkeypatch.setattr(routes_module, "get_stream", lambda: stream)

    response = strict_client.get(
        "/rest/download",
        params={"id": "bad", "f": "json", **GOOD},
    )

    status, code, message = _error(response, "json")
    assert status == "failed"
    assert (code, message) == (70, "Track not found")


@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_cover_art_generic_error_becomes_code_0(
    strict_client: TestClient,
    response_format: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subshim.api.routes as routes_module

    stream = MagicMock()
    stream.get_cover = AsyncMock(side_effect=RuntimeError("boom"))
    monkeypatch.setattr(routes_module, "get_stream", lambda: stream)

    response = strict_client.get(
        "/rest/getCoverArt",
        params={"id": "bad", "f": response_format, **GOOD},
    )

    status, code, message = _error(response, response_format, 502)
    assert status == "failed"
    assert (code, message) == (0, "Cover failed: boom")


@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_cover_art_network_error_returns_502(
    strict_client: TestClient,
    response_format: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subshim.api.routes as routes_module

    stream = MagicMock()
    stream.get_cover = AsyncMock(side_effect=httpx.ConnectError("network down"))
    monkeypatch.setattr(routes_module, "get_stream", lambda: stream)

    response = strict_client.get(
        "/rest/getCoverArt",
        params={"id": "bad", "f": response_format, **GOOD},
    )

    status, code, message = _error(response, response_format, 502)
    assert status == "failed"
    assert (code, message) == (0, "Cover failed: network down")


@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_cover_art_upstream_http_500_keeps_http_200(
    strict_client: TestClient,
    response_format: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subshim.api.routes as routes_module

    class _ServerError(Exception):
        response = SimpleNamespace(status_code=500)

    stream = MagicMock()
    stream.get_cover = AsyncMock(side_effect=_ServerError())
    monkeypatch.setattr(routes_module, "get_stream", lambda: stream)

    response = strict_client.get(
        "/rest/getCoverArt",
        params={"id": "bad", "f": response_format, **GOOD},
    )

    status, code, message = _error(response, response_format, 200)
    assert status == "failed"
    assert (code, message) == (0, "Upstream returned HTTP 500")


def _relay_client(monkeypatch: pytest.MonkeyPatch, status: int, body: bytes) -> None:
    class _Body(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield body

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status,
            headers={"content-type": "application/json"},
            stream=_Body(),
        )

    monkeypatch.setattr(relay_module, "_select_upstream", lambda: UPSTREAM)
    monkeypatch.setattr(
        relay_module,
        "create_relay_client",
        lambda timeout: httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            timeout=httpx.Timeout(timeout),
        ),
    )


@pytest.mark.parametrize("response_format", ["json", "xml"])
@pytest.mark.parametrize("upstream_status", [404, 405, 410, 501])
def test_unknown_endpoint_upstream_error_becomes_envelope(
    strict_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    response_format: str,
    upstream_status: int,
) -> None:
    _relay_client(monkeypatch, upstream_status, b"<html>not found</html>")

    response = strict_client.get(
        "/rest/getJukeboxStatus",
        params={"f": response_format, **GOOD},
    )

    status, code, message = _error(response, response_format)
    assert status == "failed"
    assert code in (0, 70)
    assert message


def test_unknown_endpoint_preserves_upstream_subsonic_error(
    strict_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = (
        b'{"subsonic-response":{"status":"failed",'
        b'"error":{"code":70,"message":"No such endpoint"}}}'
    )
    _relay_client(monkeypatch, 404, body)

    response = strict_client.get(
        "/rest/getJukeboxPlaylist",
        params={"f": "json", **GOOD},
    )

    status, code, message = _error(response, "json")
    assert status == "failed"
    assert (code, message) == (70, "No such endpoint")


@pytest.mark.parametrize(
    "endpoint",
    ["getPodcasts", "getNewestPodcasts", "getVideos", "getChatMessages"],
)
@pytest.mark.parametrize("response_format", ["json", "xml"])
@pytest.mark.parametrize("upstream_status", [401, 403])
def test_optional_media_endpoints_preserve_upstream_auth_errors(
    strict_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    endpoint: str,
    response_format: str,
    upstream_status: int,
) -> None:
    _relay_client(monkeypatch, upstream_status, b"forbidden")
    response = strict_client.get(
        f"/rest/{endpoint}",
        params={"f": response_format, **GOOD},
    )

    status, code, message = _error(response, response_format)
    assert status == "failed"
    assert code == 40
    assert message


@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_unsupported_http_method_returns_envelope(
    strict_client: TestClient, response_format: str
) -> None:
    response = strict_client.request(
        "PROPFIND",
        f"/rest/getAlbumList?f={response_format}&u={GOOD['u']}&p={GOOD['p']}",
    )

    status, code, message = _error(response, response_format)
    assert status == "failed"
    assert code in (0, 70)
    assert message
