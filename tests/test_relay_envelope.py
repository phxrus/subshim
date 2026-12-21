"""ADR-0013: unknown `/rest/*` without an upstream returns the error envelope."""

from __future__ import annotations

from collections.abc import AsyncIterator
from xml.etree import ElementTree as ET

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from subshim.api.main import create_app
from subshim.api.routers import relay as relay_module
from subshim.core.config import UpstreamConfig

UPSTREAM = UpstreamConfig(
    name="up", type="subsonic", url="http://upstream.example:4533"
)
MESSAGE = "Endpoint not supported by this server"
UPSTREAM_BODY = b'{"subsonic-response":{"status":"ok"}}'


class _Body(httpx.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield UPSTREAM_BODY


@pytest.fixture
def client() -> TestClient:
    from subshim.api.auth import get_current_client

    app: FastAPI = create_app()
    app.dependency_overrides[get_current_client] = lambda: "testuser"
    return TestClient(app)


def test_unknown_rest_endpoint_returns_json_envelope(client: TestClient) -> None:
    response = client.get("/rest/getAlbumInfo2")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    body = response.json()["subsonic-response"]
    assert body["status"] == "failed"
    assert body["error"] == {"code": 0, "message": MESSAGE}
    assert body["version"] == "1.16.1"


def test_unknown_rest_endpoint_returns_xml_envelope(client: TestClient) -> None:
    response = client.get("/rest/getAlbumInfo2", params={"f": "xml"})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/xml")
    root = ET.fromstring(response.content)  # noqa: S314 - server-generated XML
    assert root.tag == "subsonic-response"
    assert root.findtext("status") == "failed"
    assert root.findtext("version") == "1.16.1"
    assert root.findtext("error/code") == "0"
    assert root.findtext("error/message") == MESSAGE


@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_native_rest_endpoint_unchanged(
    client: TestClient, response_format: str
) -> None:
    response = client.get(
        "/rest/ping",
        params={
            "f": response_format,
            "u": "testuser",
            "p": "testpass",
        },
    )

    assert response.status_code == 200
    if response_format == "xml":
        root = ET.fromstring(response.content)  # noqa: S314 - server-generated XML
        assert root.findtext("status") == "ok"
        assert root.find("error") is None
    else:
        body = response.json()["subsonic-response"]
        assert body["status"] == "ok"
        assert "error" not in body


def test_unknown_path_outside_rest_still_404(client: TestClient) -> None:
    assert client.get("/not-a-subsonic-path").status_code == 404


def test_configured_upstream_is_still_relayed(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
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

    response = client.get("/rest/getAlbumInfo2")

    assert response.status_code == 200
    assert response.json()["subsonic-response"]["status"] == "ok"
