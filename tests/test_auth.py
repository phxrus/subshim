"""Unit + integration tests for Subsonic API authentication."""

from __future__ import annotations

import base64
from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from subshim.api import auth
from subshim.api.auth import (
    ClientCredentials,
    extract_credentials,
    get_current_client,
    verify_credentials,
)


def _request(
    path: str = "/rest/ping",
    query: bytes = b"",
    headers: dict[str, str] | None = None,
) -> Request:
    raw_headers = [
        (name.lower().encode(), value.encode())
        for name, value in (headers or {}).items()
    ]
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": path,
            "query_string": query,
            "headers": raw_headers,
        }
    )


@contextmanager
def _clients(*clients: ClientCredentials) -> Iterator[None]:
    """Подменить настройки клиентов из conftest на нужные тесту."""
    settings = MagicMock()
    settings.clients = list(clients)
    with patch.object(auth, "get_settings", return_value=settings):
        yield


# --- extract_credentials ---


def test_extract_plaintext_query_params() -> None:
    creds = extract_credentials(_request(query=b"u=testuser&p=testpass&v=1.16.1"))

    assert creds == ClientCredentials(username="testuser", password="testpass")


def test_extract_basic_auth_header() -> None:
    encoded = base64.b64encode(b"testuser:testpass").decode()

    creds = extract_credentials(_request(headers={"Authorization": f"Basic {encoded}"}))

    assert creds == ClientCredentials(username="testuser", password="testpass")


def test_extract_basic_auth_keeps_colon_in_password() -> None:
    encoded = base64.b64encode(b"user:pa:ss:word").decode()

    creds = extract_credentials(_request(headers={"Authorization": f"Basic {encoded}"}))

    assert creds is not None
    assert creds.password == "pa:ss:word"


def test_extract_malformed_basic_auth_is_ignored() -> None:
    assert extract_credentials(_request(headers={"Authorization": "Basic !!!"})) is None


def test_extract_missing_credentials_returns_none() -> None:
    assert extract_credentials(_request()) is None


def test_extract_partial_plaintext_returns_none() -> None:
    assert extract_credentials(_request(query=b"u=testuser")) is None


@pytest.mark.parametrize(
    "query",
    [
        b"u=testuser&p=testpass&t=abcdef&s=1234",
        b"u=testuser&t=abcdef&s=1234",
        b"u=testuser&t=abcdef",
        b"u=testuser&s=1234",
    ],
)
def test_extract_rejects_token_auth(query: bytes) -> None:
    with pytest.raises(HTTPException) as exc_info:
        extract_credentials(_request(query=query))

    assert exc_info.value.status_code == 401
    assert "not supported" in str(exc_info.value.detail)


# --- verify_credentials ---


def test_verify_credentials_accepts_configured_client() -> None:
    with _clients(ClientCredentials(username="testuser", password="testpass")):
        assert (
            verify_credentials(
                ClientCredentials(username="testuser", password="testpass")
            )
            == "testuser"
        )


def test_verify_credentials_rejects_wrong_password() -> None:
    with (
        _clients(ClientCredentials(username="testuser", password="testpass")),
        pytest.raises(HTTPException) as exc_info,
    ):
        verify_credentials(ClientCredentials(username="testuser", password="wrong"))

    assert exc_info.value.status_code == 401


def test_verify_credentials_rejects_unknown_user() -> None:
    with (
        _clients(ClientCredentials(username="testuser", password="testpass")),
        pytest.raises(HTTPException) as exc_info,
    ):
        verify_credentials(ClientCredentials(username="other", password="testpass"))

    assert exc_info.value.status_code == 401


def test_verify_credentials_rejects_prefix_password() -> None:
    """Сравнение не должно принимать префикс пароля."""
    with (
        _clients(ClientCredentials(username="testuser", password="testpass")),
        pytest.raises(HTTPException),
    ):
        verify_credentials(ClientCredentials(username="testuser", password="test"))


# --- get_current_client ---


def test_get_current_client_ok() -> None:
    with _clients(ClientCredentials(username="testuser", password="testpass")):
        assert (
            get_current_client(_request(query=b"u=testuser&p=testpass")) == "testuser"
        )


def test_get_current_client_without_credentials() -> None:
    with pytest.raises(HTTPException) as exc_info:
        get_current_client(_request())

    assert exc_info.value.status_code == 401


def test_get_current_client_rejects_token_auth() -> None:
    with (
        _clients(ClientCredentials(username="testuser", password="testpass")),
        pytest.raises(HTTPException) as exc_info,
    ):
        get_current_client(_request(query=b"u=testuser&t=abcdef&s=1234"))

    assert exc_info.value.status_code == 401


# --- HTTP layer ---


@pytest.fixture
def strict_app() -> FastAPI:
    """App с настоящей зависимостью auth (без dependency_overrides)."""
    from subshim.api.main import get_app

    app = get_app()
    app.dependency_overrides.pop(auth.get_current_client, None)
    return app


def test_http_token_auth_rejected(
    strict_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subshim.api.routes as routes_module

    registry = MagicMock()
    registry.all.return_value = []
    library = MagicMock()
    library.get_album_list = AsyncMock(return_value=[])
    monkeypatch.setattr(routes_module, "get_provider_registry", lambda: registry)
    monkeypatch.setattr(routes_module, "get_library", lambda: library)

    client = TestClient(strict_app)
    response = client.get("/rest/getAlbumList?u=testuser&t=deadbeef&s=1234")

    assert response.status_code == 401
    assert "token" in response.json()["detail"].lower()
