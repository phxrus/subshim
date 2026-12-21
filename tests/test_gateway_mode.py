"""Deployment-mode tests (ADR-0013): `server.mode` and gateway auth delegation."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

import subshim.api.routes  # noqa: F401 - initializes routes before relay import
from subshim.api import auth
from subshim.api.auth import ClientCredentials, verify_credentials
from subshim.api.routers import relay
from subshim.core.config import Settings

UP = dict(name="up", type="subsonic", url="http://up:4533", default=True)
OK = {"subsonic-response": {"status": "ok"}}


def cfg(m: str = "gateway", c: Any = None, u: Any = None) -> Settings:
    return Settings.model_validate(
        {"server": {"mode": m}, "upstreams": u or [UP], "clients": c or []}
    )


def wire(monkeypatch: pytest.MonkeyPatch, handler: Any) -> None:
    def factory(t: int) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            timeout=httpx.Timeout(t),
        )

    monkeypatch.setattr(relay, "create_relay_client", factory)


def test_config_mode_rules() -> None:
    local = cfg("standalone", [{"username": "u", "password": "p"}])
    assert local.server.mode == "standalone"
    assert cfg(c=[]).clients == []
    with pytest.raises(ValidationError, match="upstream"):
        Settings.model_validate({"server": {"mode": "gateway"}, "clients": []})
    with pytest.raises(ValidationError, match="gateway"):
        cfg(u=[{"name": "local", "type": "local"}])
    with pytest.raises(ValidationError, match="client"):
        cfg("standalone")


def test_gateway_http_valid_and_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    """Valid password passes; local clients ignored; bad password gets code 40."""
    from subshim.api.main import get_app
    from subshim.core.provider import MusicProvider, ProviderRegistry

    app = get_app()
    app.dependency_overrides.pop(auth.get_current_client, None)

    seen: list[httpx.Request] = []
    reply = {"code": 200}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(reply["code"], json=OK)

    wire(monkeypatch, handler)
    provider = MagicMock(spec=MusicProvider)
    provider.id, provider.get_album_list = "mock", AsyncMock(return_value=[])
    registry = ProviderRegistry()
    registry.register(provider)
    monkeypatch.setattr("subshim.api.routes.get_provider_registry", lambda: registry)

    for clients in ([], [{"username": "other", "password": "otherpass"}]):
        monkeypatch.setattr(auth, "get_settings", lambda c=clients: cfg(c=c))
        response = TestClient(app).get("/rest/getAlbumList?u=testuser&p=testpass")
        assert response.status_code == 200

    assert len(seen) == 2 and seen[0].url.path == "/rest/ping"
    assert seen[0].url.params["p"] == "testpass"

    reply["code"] = 401
    response = TestClient(app).get("/rest/getAlbumList?u=testuser&p=wrong")
    assert response.status_code == 200
    error = response.json()["subsonic-response"]
    assert error["status"] == "failed"
    assert error["error"]["code"] == 40
    assert "invalid credentials" in error["error"]["message"].lower()


def test_gateway_http_enc_password_is_decoded(monkeypatch: pytest.MonkeyPatch) -> None:
    """Query p=enc:<hex> decodes before the upstream gateway ping."""
    from subshim.api.main import get_app
    from subshim.core.provider import MusicProvider, ProviderRegistry

    app = get_app()
    app.dependency_overrides.pop(auth.get_current_client, None)

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=OK)

    wire(monkeypatch, handler)
    provider = MagicMock(spec=MusicProvider)
    provider.id, provider.get_album_list = "mock", AsyncMock(return_value=[])
    registry = ProviderRegistry()
    registry.register(provider)
    monkeypatch.setattr("subshim.api.routes.get_provider_registry", lambda: registry)
    monkeypatch.setattr(auth, "get_settings", lambda: cfg())

    response = TestClient(app).get(
        "/rest/getAlbumList",
        params={"u": "testuser", "p": "enc:7465737470617373"},
    )

    assert response.status_code == 200
    assert response.json()["subsonic-response"]["status"] == "ok"
    assert len(seen) == 1
    assert seen[0].url.params["p"] == "testpass"

    malformed = TestClient(app).get(
        "/rest/getAlbumList",
        params={"u": "testuser", "p": "enc:zz"},
    )
    assert malformed.status_code == 200
    assert malformed.json()["subsonic-response"]["error"]["code"] == 40
    assert len(seen) == 1


def test_gateway_token_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.params["t"] == "down":
            raise httpx.ConnectError("down")
        failed = {"subsonic-response": {"status": "failed", "error": {"code": 40}}}
        ok = request.url.params["t"] == "deadbeef"
        return httpx.Response(200, json=OK if ok else failed)

    wire(monkeypatch, handler)
    monkeypatch.setattr(auth, "get_settings", lambda: cfg())

    creds = ClientCredentials(username="u", token="deadbeef", salt="1")
    assert verify_credentials(creds) == "u"
    assert seen[0].url.params["t"] == "deadbeef"
    assert seen[0].url.params["s"] == "1" and "p" not in seen[0].url.params
    with pytest.raises(HTTPException) as exc:
        verify_credentials(ClientCredentials(username="u", token="bad", salt="1"))
    assert exc.value.status_code == 401
    with pytest.raises(HTTPException):
        verify_credentials(ClientCredentials(username="u", token="down", salt="1"))


def test_gateway_auth_passes_upstream_tls_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Gateway ping uses the upstream's verify/ca_bundle values."""
    captured: dict[str, Any] = {}

    def factory(t: int, **kwargs: Any) -> httpx.AsyncClient:
        captured.update(kwargs)
        return httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json=OK)),
            timeout=httpx.Timeout(t),
        )

    monkeypatch.setattr(relay, "create_relay_client", factory)
    monkeypatch.setattr(auth, "get_settings", lambda: cfg(u=[dict(UP, verify=False)]))

    assert verify_credentials(ClientCredentials(username="u", password="p")) == "u"
    assert captured["verify"] is False
    assert captured["ca_bundle"] == ""


def test_standalone_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    clients = [{"username": "u", "password": "p"}]
    monkeypatch.setattr(auth, "get_settings", lambda: cfg("standalone", clients))
    wire(monkeypatch, lambda request: pytest.fail("upstream consulted"))

    assert verify_credentials(ClientCredentials(username="u", password="p")) == "u"
    with pytest.raises(HTTPException) as exc:
        verify_credentials(ClientCredentials(username="other", password="p"))
    assert exc.value.status_code == 401
