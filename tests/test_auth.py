"""Unit + integration tests for Subsonic API authentication."""

from __future__ import annotations

import base64
from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, patch
from xml.etree import ElementTree as ET

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.requests import Request

from subshim.api import auth
from subshim.api.auth import (
    ClientCredentials,
    extract_credentials,
    get_current_client,
    verify_credentials,
)
from subshim.core.config import Settings

USER_FIELDS = {
    "username",
    "email",
    "scrobblingEnabled",
    "adminRole",
    "settingsRole",
    "downloadRole",
    "uploadRole",
    "playlistRole",
    "coverArtRole",
    "commentRole",
    "podcastRole",
    "shareRole",
    "videoConversionRole",
    "folder",
}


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
    """Swap the client settings from conftest for the ones this test needs."""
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


VALID_TOKEN = "eb6ad84f2269e949c4948b0f32d244fc"  # md5("testpass" + "1234")


@pytest.mark.parametrize(
    "query",
    [
        b"u=testuser&t=abcdef",  # t without s
        b"u=testuser&s=1234",  # s without t
    ],
)
def test_extract_rejects_partial_token_auth(query: bytes) -> None:
    with pytest.raises(HTTPException) as exc_info:
        extract_credentials(_request(query=query))

    assert exc_info.value.status_code == 401


def test_extract_accepts_token_auth() -> None:
    creds = extract_credentials(
        _request(query=b"u=testuser&t=" + VALID_TOKEN.encode() + b"&s=1234")
    )

    assert creds is not None
    assert creds.username == "testuser"
    assert creds.token == VALID_TOKEN
    assert creds.salt == "1234"
    assert creds.password is None


def test_extract_rejects_token_auth_without_username() -> None:
    with pytest.raises(HTTPException) as exc_info:
        extract_credentials(_request(query=b"t=" + VALID_TOKEN.encode() + b"&s=1234"))

    assert exc_info.value.status_code == 401


@pytest.mark.parametrize("prefix", [b"enc:", b"ENC:", b"Enc:"])
def test_extract_decodes_enc_password_case_insensitive_prefix(prefix: bytes) -> None:
    creds = extract_credentials(
        _request(query=b"u=testuser&p=" + prefix + b"7465737470617373")
    )

    assert creds == ClientCredentials(username="testuser", password="testpass")


def test_extract_decodes_enc_password_uppercase_hex_and_utf8() -> None:
    payload = "pässwörd".encode().hex().upper().encode()
    creds = extract_credentials(_request(query=b"u=testuser&p=enc:" + payload))

    assert creds == ClientCredentials(username="testuser", password="pässwörd")


def test_extract_decodes_enc_empty_payload() -> None:
    creds = extract_credentials(_request(query=b"u=testuser&p=enc:"))

    assert creds == ClientCredentials(username="testuser", password="")


@pytest.mark.parametrize(
    "payload",
    [
        b"abc",  # odd length
        b"zz",  # non-hex
        b"61%2062",  # hex with whitespace (decoded to "61 62")
        b"ff",  # invalid UTF-8
        "éé".encode(),  # non-ASCII hex digits
    ],
)
def test_extract_rejects_malformed_enc_password(payload: bytes) -> None:
    with pytest.raises(HTTPException) as exc_info:
        extract_credentials(_request(query=b"u=testuser&p=enc:" + payload))

    assert exc_info.value.status_code == 401
    assert exc_info.value.detail == "Invalid credentials"


def test_extract_basic_auth_password_starting_enc_is_literal() -> None:
    encoded = base64.b64encode(b"testuser:enc:74657374").decode()

    creds = extract_credentials(_request(headers={"Authorization": f"Basic {encoded}"}))

    assert creds == ClientCredentials(username="testuser", password="enc:74657374")


def test_extract_token_auth_takes_precedence_over_malformed_enc_password() -> None:
    creds = extract_credentials(
        _request(query=(b"u=testuser&p=enc:zz&t=" + VALID_TOKEN.encode() + b"&s=1234"))
    )

    assert creds is not None
    assert creds.token == VALID_TOKEN
    assert creds.password is None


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
    """Comparison must not accept a prefix of the password."""
    with (
        _clients(ClientCredentials(username="testuser", password="testpass")),
        pytest.raises(HTTPException),
    ):
        verify_credentials(ClientCredentials(username="testuser", password="test"))


def test_verify_credentials_accepts_valid_token() -> None:
    with _clients(ClientCredentials(username="testuser", password="testpass")):
        assert (
            verify_credentials(
                ClientCredentials(username="testuser", token=VALID_TOKEN, salt="1234")
            )
            == "testuser"
        )


def test_verify_credentials_accepts_token_case_insensitive() -> None:
    """Clients send lowercase hex; uppercase token must still verify."""
    with _clients(ClientCredentials(username="testuser", password="testpass")):
        assert (
            verify_credentials(
                ClientCredentials(
                    username="testuser",
                    token=VALID_TOKEN.upper(),
                    salt="1234",
                )
            )
            == "testuser"
        )


def test_verify_credentials_rejects_wrong_token() -> None:
    with (
        _clients(ClientCredentials(username="testuser", password="testpass")),
        pytest.raises(HTTPException) as exc_info,
    ):
        verify_credentials(
            ClientCredentials(username="testuser", token="deadbeef", salt="1234")
        )

    assert exc_info.value.status_code == 401


def test_verify_credentials_rejects_wrong_token_with_empty_salt() -> None:
    """A wrong token is not accepted when the salt is empty or missing."""
    with (
        _clients(ClientCredentials(username="testuser", password="testpass")),
        pytest.raises(HTTPException) as exc_info,
    ):
        verify_credentials(
            ClientCredentials(username="testuser", token="deadbeef", salt="")
        )

    assert exc_info.value.status_code == 401


def test_verify_credentials_rejects_unknown_user_with_token() -> None:
    with (
        _clients(ClientCredentials(username="testuser", password="testpass")),
        pytest.raises(HTTPException) as exc_info,
    ):
        verify_credentials(
            ClientCredentials(username="other", token=VALID_TOKEN, salt="1234")
        )

    assert exc_info.value.status_code == 401


def test_verify_credentials_rejects_non_hex_token() -> None:
    """Malformed token is an authentication failure (401), never a 500."""
    for token in ("\u00e9", "zz", "abcdef0123456789abcdef01234567"):
        with (
            _clients(ClientCredentials(username="testuser", password="testpass")),
            pytest.raises(HTTPException) as exc_info,
        ):
            verify_credentials(
                ClientCredentials(username="testuser", token=token, salt="1234")
            )
        assert exc_info.value.status_code == 401
        assert exc_info.value.status_code != 500


def test_verify_credentials_rejects_empty_salt_with_valid_token() -> None:
    """Empty salt with a valid token is rejected, never a 500."""
    with (
        _clients(ClientCredentials(username="testuser", password="testpass")),
        pytest.raises(HTTPException) as exc_info,
    ):
        verify_credentials(
            ClientCredentials(username="testuser", token=VALID_TOKEN, salt="")
        )

    assert exc_info.value.status_code == 401


def test_verify_credentials_unknown_user_and_wrong_token_same_body() -> None:
    """Unknown user and wrong token return byte-identical 401 detail."""
    with _clients(ClientCredentials(username="testuser", password="testpass")):
        try:
            verify_credentials(
                ClientCredentials(username="other", token=VALID_TOKEN, salt="1234")
            )
        except HTTPException as exc_info:
            unknown_detail = exc_info.detail
        try:
            verify_credentials(
                ClientCredentials(username="testuser", token="deadbeef", salt="1234")
            )
        except HTTPException as exc_info:
            wrong_token_detail = exc_info.detail

    assert unknown_detail == wrong_token_detail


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


def test_get_current_client_accepts_token_auth() -> None:
    with _clients(ClientCredentials(username="testuser", password="testpass")):
        assert (
            get_current_client(
                _request(query=b"u=testuser&t=" + VALID_TOKEN.encode() + b"&s=1234")
            )
            == "testuser"
        )


def test_get_current_client_accepts_enc_password() -> None:
    with _clients(ClientCredentials(username="testuser", password="testpass")):
        assert (
            get_current_client(_request(query=b"u=testuser&p=enc:7465737470617373"))
            == "testuser"
        )


def test_get_current_client_rejects_wrong_token() -> None:
    with (
        _clients(ClientCredentials(username="testuser", password="testpass")),
        pytest.raises(HTTPException) as exc_info,
    ):
        get_current_client(_request(query=b"u=testuser&t=deadbeef&s=1234"))

    assert exc_info.value.status_code == 401


# --- HTTP layer ---


@pytest.fixture
def strict_app() -> FastAPI:
    """App with the real auth dependency (no dependency_overrides)."""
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

    # Wrong token -> HTTP 200 failed envelope code 40.
    response = client.get("/rest/getAlbumList?u=testuser&t=deadbeef&s=1234")
    assert response.status_code == 200
    error = response.json()["subsonic-response"]
    assert error["status"] == "failed"
    assert error["error"]["code"] == 40
    assert "invalid credentials" in error["error"]["message"].lower()

    # Missing salt -> failed envelope code 40.
    response = client.get("/rest/getAlbumList?u=testuser&t=deadbeef")
    assert response.status_code == 200
    assert response.json()["subsonic-response"]["error"]["code"] == 40

    # Non-hex token -> failed envelope code 40, never 500.
    response = client.get("/rest/getAlbumList?u=testuser&t=%C3%A9&s=1234")
    assert response.status_code == 200
    assert response.json()["subsonic-response"]["error"]["code"] == 40
    assert response.status_code != 500


def test_http_token_auth_succeeds(
    strict_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subshim.api.routes as routes_module
    from subshim.core.provider import MusicProvider, ProviderRegistry

    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"
    provider.get_album_list = AsyncMock(return_value=[])

    registry = ProviderRegistry()
    registry.register(provider)

    monkeypatch.setattr(routes_module, "get_provider_registry", lambda: registry)

    client = TestClient(strict_app)

    # Valid token -> reaches the router (200).
    response = client.get("/rest/getAlbumList?u=testuser&t=" + VALID_TOKEN + "&s=1234")
    assert response.status_code == 200


# --- getUser and guest mode ---


def _configured_client(
    monkeypatch: pytest.MonkeyPatch,
    *,
    clients: list[dict[str, str]] | None = None,
    guest_mode: bool = False,
) -> TestClient:
    """Build a strict app whose settings include the auth section."""
    import subshim.core.config as config_module
    from subshim.api.main import create_app

    if clients is None:
        clients = [{"username": "testuser", "password": "testpass"}]
    settings = Settings.model_validate(
        {
            "upstreams": [{"name": "test", "type": "local", "default": True}],
            "clients": clients,
            "auth": {"guest_mode": guest_mode},
        }
    )
    monkeypatch.setattr(config_module, "settings", settings)
    return TestClient(create_app())


@pytest.mark.parametrize("path", ["getUser", "getUser.view"])
@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_get_user_valid_credentials(
    monkeypatch: pytest.MonkeyPatch, path: str, response_format: str
) -> None:
    client = _configured_client(monkeypatch)
    response = client.get(f"/rest/{path}?u=testuser&p=testpass&f={response_format}")

    assert response.status_code == 200
    if response_format == "xml":
        root = ET.fromstring(response.content)  # noqa: S314 - server-generated XML
        assert root.findtext("status") == "ok"
        assert root.findtext("user/username") == "testuser"
        assert root.findtext("user/adminRole") == "true"
        assert root.findtext("user/folder") == "1"
        for field in USER_FIELDS:
            assert root.find(f"user/{field}") is not None
    else:
        body = response.json()["subsonic-response"]
        assert body["status"] == "ok"
        user = body["user"]
        assert USER_FIELDS <= set(user)
        assert user["username"] == "testuser"
        assert user["email"] == ""
        assert user["adminRole"] is True
        assert user["folder"] == [1]
        for field in USER_FIELDS - {"username", "email", "adminRole", "folder"}:
            assert isinstance(user[field], bool)


def test_get_user_feishin_query_string(monkeypatch: pytest.MonkeyPatch) -> None:
    """The exact query Feishin Login sends is accepted."""
    client = _configured_client(monkeypatch)
    response = client.get(
        "/rest/getUser.view?c=Feishin&f=json&v=1.13.0"
        "&username=testuser&u=testuser&s=1234&t=" + VALID_TOKEN
    )

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert body["user"]["username"] == "testuser"
    assert body["user"]["adminRole"] is True


@pytest.mark.parametrize("path", ["ping", "getUser"])
@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_http_enc_password_succeeds_on_all_endpoints(
    monkeypatch: pytest.MonkeyPatch, path: str, response_format: str
) -> None:
    client = _configured_client(monkeypatch)
    response = client.get(
        f"/rest/{path}",
        params={"u": "testuser", "p": "enc:7465737470617373", "f": response_format},
    )

    assert response.status_code == 200
    if response_format == "xml":
        root = ET.fromstring(response.content)  # noqa: S314 - server-generated XML
        assert root.findtext("status") == "ok"
        if path == "getUser":
            assert root.findtext("user/username") == "testuser"
    else:
        body = response.json()["subsonic-response"]
        assert body["status"] == "ok"
        if path == "getUser":
            assert body["user"]["username"] == "testuser"


def test_http_enc_password_utf8_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _configured_client(
        monkeypatch,
        clients=[{"username": "testuser", "password": "pässwörd"}],
    )
    response = client.get(
        "/rest/getUser",
        params={"u": "testuser", "p": "enc:" + "pässwörd".encode().hex()},
    )

    assert response.status_code == 200
    assert response.json()["subsonic-response"]["user"]["username"] == "testuser"


@pytest.mark.parametrize("response_format", ["json", "xml"])
@pytest.mark.parametrize("value", ["enc:abc", "enc:zz", "enc:ff", "enc:61%2062"])
def test_http_malformed_enc_password_returns_code_40(
    monkeypatch: pytest.MonkeyPatch, response_format: str, value: str
) -> None:
    client = _configured_client(monkeypatch)
    response = client.get(
        "/rest/getUser",
        params={
            "u": "testuser",
            "p": value.replace("%20", " "),
            "f": response_format,
        },
    )

    assert response.status_code == 200
    if response_format == "xml":
        root = ET.fromstring(response.content)  # noqa: S314 - server-generated XML
        assert root.findtext("status") == "failed"
        assert root.findtext("error/code") == "40"
    else:
        body = response.json()["subsonic-response"]
        assert body["status"] == "failed"
        assert body["error"]["code"] == 40


def test_http_basic_auth_enc_password_is_literal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _configured_client(
        monkeypatch,
        clients=[{"username": "testuser", "password": "enc:74657374"}],
    )
    encoded = base64.b64encode(b"testuser:enc:74657374").decode()
    response = client.get(
        "/rest/getUser",
        headers={"Authorization": f"Basic {encoded}"},
        params={"f": "json"},
    )

    assert response.status_code == 200
    assert response.json()["subsonic-response"]["user"]["username"] == "testuser"


def test_http_token_auth_ignores_malformed_enc_p(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _configured_client(monkeypatch)
    response = client.get(
        "/rest/getUser",
        params={
            "u": "testuser",
            "t": VALID_TOKEN,
            "s": "1234",
            "p": "enc:zz",
            "f": "json",
        },
    )

    assert response.status_code == 200
    assert response.json()["subsonic-response"]["user"]["username"] == "testuser"


def test_guest_mode_on_accepts_malformed_enc_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _configured_client(monkeypatch, clients=[], guest_mode=True)
    response = client.get(
        "/rest/getUser",
        params={"u": "stranger", "p": "enc:zz", "f": "json"},
    )

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert body["user"]["username"] == "guest"


@pytest.mark.parametrize("response_format", ["json", "xml"])
@pytest.mark.parametrize(
    "credentials",
    [
        "",
        "&u=testuser&p=wrong",
        "&u=other&p=testpass",
        "&u=testuser&t=deadbeef&s=1234",
        "&u=testuser&t=deadbeef",
    ],
)
def test_get_user_auth_failure_returns_code_40_envelope(
    monkeypatch: pytest.MonkeyPatch,
    response_format: str,
    credentials: str,
) -> None:
    client = _configured_client(monkeypatch)
    query = f"f={response_format}" + (f"&{credentials}" if credentials else "")
    response = client.get(f"/rest/getUser?{query}")

    assert response.status_code == 200
    if response_format == "xml":
        root = ET.fromstring(response.content)  # noqa: S314 - server-generated XML
        assert root.findtext("status") == "failed"
        assert int(root.findtext("error/code") or "-1") == 40
        assert root.findtext("error/message")
    else:
        body = response.json()["subsonic-response"]
        assert body["status"] == "failed"
        assert body["error"]["code"] == 40
        assert body["error"]["message"]


@pytest.mark.parametrize(
    "query",
    ["", "u=stranger&p=wrong", "u=testuser&t=deadbeef&s=1234"],
)
def test_guest_mode_off_rejects_empty_and_arbitrary_credentials(
    monkeypatch: pytest.MonkeyPatch, query: str
) -> None:
    client = _configured_client(monkeypatch, guest_mode=False)
    response = client.get("/rest/getUser?f=json" + (f"&{query}" if query else ""))

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "failed"
    assert body["error"]["code"] == 40


@pytest.mark.parametrize(
    "query",
    [
        "",
        "u=stranger&p=wrong",
        "u=stranger&t=deadbeef&s=1234",
        "u=stranger&t=deadbeef",
        "c=Feishin&v=1.13.0&username=stranger&u=stranger&s=1234&t=deadbeef",
    ],
)
def test_guest_mode_on_accepts_empty_and_arbitrary_credentials(
    monkeypatch: pytest.MonkeyPatch, query: str
) -> None:
    client = _configured_client(monkeypatch, clients=[], guest_mode=True)
    path = "/rest/getUser.view" if "c=Feishin" in query else "/rest/getUser"
    response = client.get(f"{path}?f=json" + (f"&{query}" if query else ""))

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    user = body["user"]
    assert user["username"] == "guest"
    assert user["adminRole"] is False
    assert user["folder"] == [1]


def test_guest_mode_on_prefers_valid_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _configured_client(monkeypatch, guest_mode=True)
    response = client.get("/rest/getUser?u=testuser&p=testpass&f=json")

    assert response.status_code == 200
    user = response.json()["subsonic-response"]["user"]
    assert user["username"] == "testuser"
    assert user["adminRole"] is True


def test_guest_mode_config_default_env_and_without_clients(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    assert Settings(_env_file=None).auth.guest_mode is False  # type: ignore[call-arg]

    monkeypatch.delenv("SUBSHIM_CLIENT_USER")
    with pytest.raises(ValidationError, match="client"):
        Settings(_env_file=None)  # type: ignore[call-arg]

    monkeypatch.setenv("SUBSHIM_AUTH__GUEST_MODE", "true")
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.auth.guest_mode is True
    assert settings.clients == []


# --- authenticate ---


@pytest.mark.parametrize("path", ["authenticate", "authenticate.view"])
@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_authenticate_valid_credentials(
    monkeypatch: pytest.MonkeyPatch, path: str, response_format: str
) -> None:
    client = _configured_client(monkeypatch)
    response = client.get(f"/rest/{path}?u=testuser&p=testpass&f={response_format}")

    assert response.status_code == 200
    if response_format == "xml":
        root = ET.fromstring(response.content)  # noqa: S314 - server-generated XML
        assert root.findtext("status") == "ok"
        assert root.findtext("type") == "subshim"
        assert root.findtext("user/username") == "testuser"
        assert root.findtext("user/adminRole") == "true"
        assert root.findtext("user/folder") == "1"
        for field in USER_FIELDS:
            assert root.find(f"user/{field}") is not None
    else:
        body = response.json()["subsonic-response"]
        assert body["status"] == "ok"
        assert body["type"] == "subshim"
        user = body["user"]
        assert USER_FIELDS <= set(user)
        assert user["username"] == "testuser"
        assert user["email"] == ""
        assert user["adminRole"] is True
        assert user["folder"] == [1]
        for field in USER_FIELDS - {"username", "email", "adminRole", "folder"}:
            assert isinstance(user[field], bool)


def test_authenticate_user_matches_get_user(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _configured_client(monkeypatch)
    authenticated = client.get("/rest/authenticate.view?u=testuser&p=testpass&f=json")
    fetched = client.get("/rest/getUser.view?u=testuser&p=testpass&f=json")

    assert authenticated.status_code == 200
    assert fetched.status_code == 200
    assert (
        authenticated.json()["subsonic-response"]["user"]
        == fetched.json()["subsonic-response"]["user"]
    )


def test_authenticate_accepts_token_and_basic_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _configured_client(monkeypatch)

    token_response = client.get(
        "/rest/authenticate.view?f=json&u=testuser&s=1234&t=" + VALID_TOKEN
    )
    assert token_response.status_code == 200
    token_body = token_response.json()["subsonic-response"]
    assert token_body["status"] == "ok"
    assert token_body["user"]["username"] == "testuser"

    encoded = base64.b64encode(b"testuser:testpass").decode()
    basic_response = client.get(
        "/rest/authenticate.view?f=json",
        headers={"Authorization": f"Basic {encoded}"},
    )
    assert basic_response.status_code == 200
    basic_body = basic_response.json()["subsonic-response"]
    assert basic_body["status"] == "ok"
    assert basic_body["user"]["username"] == "testuser"


def test_authenticate_feishin_query_string(monkeypatch: pytest.MonkeyPatch) -> None:
    """The exact query Feishin Login sends is accepted."""
    client = _configured_client(monkeypatch)
    response = client.get(
        "/rest/authenticate.view?c=Feishin&f=json&v=1.13.0"
        "&username=testuser&u=testuser&s=1234&t=" + VALID_TOKEN
    )

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert body["type"] == "subshim"
    assert body["user"]["username"] == "testuser"
    assert body["user"]["adminRole"] is True


@pytest.mark.parametrize("response_format", ["json", "xml"])
@pytest.mark.parametrize(
    ("credentials", "message"),
    [
        ("", "Authentication required"),
        ("&u=testuser&p=wrong", "Invalid credentials"),
        ("&u=other&p=testpass", "Invalid credentials"),
        ("&u=testuser&t=deadbeef&s=1234", "Invalid credentials"),
        ("&u=testuser&t=deadbeef", "Token authentication requires both t and s"),
    ],
)
def test_authenticate_auth_failure_returns_code_40_envelope(
    monkeypatch: pytest.MonkeyPatch,
    response_format: str,
    credentials: str,
    message: str,
) -> None:
    client = _configured_client(monkeypatch)
    query = f"f={response_format}" + (f"&{credentials}" if credentials else "")
    response = client.get(f"/rest/authenticate?{query}")

    assert response.status_code == 200
    if response_format == "xml":
        root = ET.fromstring(response.content)  # noqa: S314 - server-generated XML
        assert root.findtext("status") == "failed"
        assert root.findtext("type") == "subshim"
        assert int(root.findtext("error/code") or "-1") == 40
        assert root.findtext("error/message") == message
    else:
        body = response.json()["subsonic-response"]
        assert body["status"] == "failed"
        assert body["type"] == "subshim"
        assert body["error"]["code"] == 40
        assert body["error"]["message"] == message


def test_authenticate_does_not_relay_to_upstream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subshim.core.config as config_module
    from subshim.api.main import create_app
    from subshim.api.routers import relay as relay_module

    relay_calls: list[str] = []

    def fail_relay(*args: object, **kwargs: object) -> None:
        relay_calls.append("relay")
        raise AssertionError("authenticate must not relay to upstream")

    monkeypatch.setattr(relay_module, "_select_upstream", fail_relay)
    monkeypatch.setattr(relay_module, "create_relay_client", fail_relay)
    monkeypatch.setattr(relay_module, "create_relay_client_for", fail_relay)

    settings = Settings.model_validate(
        {
            "upstreams": [
                {
                    "name": "up",
                    "type": "subsonic",
                    "url": "https://upstream.example",
                    "default": True,
                }
            ],
            "clients": [{"username": "testuser", "password": "testpass"}],
        }
    )
    monkeypatch.setattr(config_module, "settings", settings)
    client = TestClient(create_app())

    response = client.get("/rest/authenticate.view?u=testuser&p=testpass&f=json")

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert body["user"]["username"] == "testuser"
    assert relay_calls == []


def test_authenticate_guest_mode_returns_guest_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _configured_client(monkeypatch, clients=[], guest_mode=True)
    response = client.get("/rest/authenticate.view?f=json")

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert body["type"] == "subshim"
    assert body["user"]["username"] == "guest"
    assert body["user"]["adminRole"] is False
    assert body["user"]["folder"] == [1]
