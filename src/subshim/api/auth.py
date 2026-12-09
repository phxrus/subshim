"""Authentication for Subsonic API."""

from __future__ import annotations

import base64
import binascii
import logging

from fastapi import HTTPException, Request
from pydantic import BaseModel

from subshim.core.config import get_settings

logger = logging.getLogger(__name__)


class ClientCredentials(BaseModel):
    """Credentials for client authentication."""

    username: str
    password: str
    token: str | None = None
    salt: str | None = None
    client: str | None = None


def extract_credentials(request: Request) -> ClientCredentials | None:
    """Extract credentials from Basic auth header or Subsonic query params."""
    auth = request.headers.get("Authorization")
    if auth and auth.startswith("Basic "):
        try:
            decoded = base64.b64decode(auth[6:]).decode()
            user, pwd = decoded.split(":", 1)
            return ClientCredentials(username=user, password=pwd)
        except (binascii.Error, UnicodeDecodeError, ValueError):
            logger.warning("Failed to decode auth credentials")

    params = request.query_params
    username = params.get("u")
    password = params.get("p")
    if username and password:
        return ClientCredentials(
            username=username,
            password=password,
            token=params.get("t"),
            salt=params.get("s"),
        )
    return None


def verify_credentials(creds: ClientCredentials) -> str:
    """Verify credentials and return username."""
    settings = get_settings()
    if settings and hasattr(settings, "clients"):
        for client in settings.clients:
            if client.username == creds.username and client.password == creds.password:
                return creds.username
    raise HTTPException(status_code=401, detail="Invalid credentials")


def get_current_client(request: Request, creds: ClientCredentials | None = None) -> str:
    """Dependency to get the current authenticated client.

    Credentials come from the Subsonic query params (u/p) or a Basic auth
    header. Tests override this dependency directly.
    """
    if creds is None:
        creds = extract_credentials(request)
    if creds is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    return verify_credentials(creds)
