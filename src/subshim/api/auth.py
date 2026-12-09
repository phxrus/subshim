"""Authentication for Subsonic API.

Поддерживается только plaintext-аутентификация: HTTP Basic Auth или query
params ``u`` + ``p``. Token-auth (``t`` = md5(password + salt), ``s`` = salt)
не реализован — такие запросы явно отклоняются с 401, а не проверяются
частично: молчаливое игнорирование ``t``/``s`` может создать впечатление,
что токен принимается, и замаскировать неправильно настроенный клиент.
"""

from __future__ import annotations

import base64
import binascii
import hmac
import logging

from fastapi import HTTPException, Request
from pydantic import BaseModel

from subshim.core.config import get_settings

logger = logging.getLogger(__name__)


class ClientCredentials(BaseModel):
    """Credentials for client authentication."""

    username: str
    password: str
    client: str | None = None


def _unauthorized(detail: str) -> HTTPException:
    """HTTP 401 с Subsonic detail (статус-код контракта не меняется)."""
    return HTTPException(status_code=401, detail=detail)


def extract_credentials(request: Request) -> ClientCredentials | None:
    """Extract plaintext credentials from Basic auth header or Subsonic params.

    Raises:
        HTTPException: 401, если клиент прислал token-auth (``t``/``s``)
            вместо plaintext-пароля — такой режим не поддерживается.
    """
    auth = request.headers.get("Authorization")
    if auth and auth.startswith("Basic "):
        try:
            decoded = base64.b64decode(auth[6:]).decode()
            user, pwd = decoded.split(":", 1)
            return ClientCredentials(username=user, password=pwd)
        except (binascii.Error, UnicodeDecodeError, ValueError):
            logger.warning("Failed to decode auth credentials")

    params = request.query_params
    token = params.get("t")
    salt = params.get("s")
    if token or salt:
        logger.warning(
            "token_auth_unsupported has_token=%s has_salt=%s",
            token is not None,
            salt is not None,
        )
        raise _unauthorized(
            "Token authentication (t/s) is not supported; use plaintext password (p)"
        )

    username = params.get("u")
    password = params.get("p")
    if username and password:
        return ClientCredentials(username=username, password=password)
    return None


def verify_credentials(creds: ClientCredentials) -> str:
    """Verify plaintext credentials and return username."""
    settings = get_settings()
    if settings and hasattr(settings, "clients"):
        for client in settings.clients:
            # compare_digest: не утекает длина совпадающего префикса.
            if hmac.compare_digest(
                client.username, creds.username
            ) and hmac.compare_digest(client.password, creds.password):
                return creds.username
    raise _unauthorized("Invalid credentials")


def get_current_client(request: Request) -> str:
    """Dependency to get the current authenticated client.

    Credentials come from the Subsonic query params (u/p) or a Basic auth
    header. Tests override this dependency directly.
    """
    creds = extract_credentials(request)
    if creds is None:
        raise _unauthorized("Authentication required")
    return verify_credentials(creds)
