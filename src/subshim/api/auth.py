"""Authentication for Subsonic API.

Supports HTTP Basic Auth, query params ``u`` + ``p`` (plaintext or legacy
``enc:<hex>`` UTF-8 encoding), and Subsonic token auth: ``u`` (username),
``t`` (hex MD5 of password+salt), ``s`` (salt). Token auth is verified against
the same password store as plaintext and is compared case-insensitively
(clients send lowercase hex).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import logging
import time

from fastapi import HTTPException, Request
from pydantic import BaseModel

from subshim.core.circuit_breaker import (
    Outcome,
    canonical_upstream_provider_id,
    classify_exception,
    classify_http_status,
    get_circuit_breaker_registry,
    normalize_upstream_host,
)
from subshim.core.config import Settings, UpstreamConfig, get_settings
from subshim.logging_setup import sanitize_url

logger = logging.getLogger(__name__)

#: Username of the synthetic user accepted when ``auth.guest_mode`` is enabled.
GUEST_USERNAME = "guest"


class ClientCredentials(BaseModel):
    """Credentials for client authentication.

    Either ``password`` (plaintext / Basic) or ``token`` + ``salt`` (Subsonic
    token auth) is set, never both.
    """

    username: str
    password: str | None = None
    client: str | None = None
    token: str | None = None
    salt: str | None = None


def _unauthorized(detail: str) -> HTTPException:
    """HTTP 401 with Subsonic detail (status-code contract unchanged)."""
    return HTTPException(status_code=401, detail=detail)


def _guest_mode(settings: Settings | None = None) -> bool:
    """Return whether the opt-in guest/no-auth mode is enabled."""
    resolved = settings if settings is not None else get_settings()
    return getattr(getattr(resolved, "auth", None), "guest_mode", False) is True


def _decode_query_password(password: str) -> str:
    """Decode the Subsonic legacy ``p=enc:<hex>`` password form.

    The ``enc:`` prefix is case-insensitive; the remainder is hex bytes
    decoded as UTF-8. Malformed hex or UTF-8 is an authentication failure.
    """
    if password[:4].lower() != "enc:":
        return password
    payload = password[4:]
    try:
        decoded = binascii.unhexlify(payload)
    except (binascii.Error, ValueError):
        raise _unauthorized("Invalid credentials") from None
    try:
        return decoded.decode("utf-8")
    except UnicodeDecodeError:
        raise _unauthorized("Invalid credentials") from None


def extract_credentials(request: Request) -> ClientCredentials | None:
    """Extract credentials from Basic auth header or Subsonic query params.

    Accepts Basic auth, plaintext ``u`` + ``p``, and Subsonic token auth
    ``u`` + ``t`` + ``s``. The query password ``p`` also accepts the legacy
    ``enc:<hex>`` form. Basic auth passwords are always literal, and token
    auth takes precedence over ``p``. Token auth requires both ``t`` and ``s``.

    Raises:
        HTTPException: 401 when ``t`` or ``s`` is present without the other,
            when token auth is used without a username, or when ``p`` starts
            with ``enc:`` but is not valid UTF-8 hex.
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
    if token is not None or salt is not None:
        if token is None or salt is None:
            raise _unauthorized("Token authentication requires both t and s")
        username = params.get("u")
        if not username:
            raise _unauthorized("Authentication required")
        # Never log the password, token, or salt.
        return ClientCredentials(username=username, token=token, salt=salt)

    username = params.get("u")
    password = params.get("p")
    if username and password is not None:
        return ClientCredentials(
            username=username, password=_decode_query_password(password)
        )
    return None


def upstream_credentials(upstream: UpstreamConfig) -> dict[str, str]:
    """Return the Subsonic auth params the relay uses for ``upstream``.

    ``standalone`` relay authenticates with the configured upstream account,
    never with the client's credentials. A token from the upstream block is
    used when no username/password pair is configured.
    """
    if upstream.username and upstream.password:
        return {"u": upstream.username, "p": upstream.password}
    if upstream.token:
        params = {"t": upstream.token}
        if upstream.username:
            params["u"] = upstream.username
        return params
    return {}


def _gateway_upstream(settings: Settings) -> UpstreamConfig | None:
    ups = [u for u in settings.upstreams if u.url and u.type.startswith("subsonic")]
    return next((u for u in ups if u.default), ups[0] if ups else None)


async def _upstream_accepts(upstream: UpstreamConfig, creds: ClientCredentials) -> bool:
    from subshim.api.routers.relay import create_relay_client_for

    base = (upstream.url or "").rstrip("/")
    # Never log the password, token or salt carried in these params.
    params = {"v": "1.16.1", "c": "subshim", "f": "json", "u": creds.username}
    if creds.token is not None:
        params |= {"t": creds.token, "s": creds.salt or ""}
    else:
        params["p"] = creds.password or ""

    breaker_registry = get_circuit_breaker_registry()
    breaker_provider = canonical_upstream_provider_id(upstream.type)
    breaker_host = normalize_upstream_host(upstream.url)
    lease = breaker_registry.admit(breaker_provider, breaker_host)

    client = create_relay_client_for(upstream, upstream.timeout)
    url = f"{base}/ping" if base.endswith("/rest") else f"{base}/rest/ping"
    started = time.perf_counter()
    try:
        response = await client.get(url, params=params)
    except asyncio.CancelledError:
        breaker_registry.record(lease, Outcome.NEUTRAL)
        raise
    except Exception as exc:
        breaker_registry.record(lease, classify_exception(exc))
        logger.debug(
            "upstream_http",
            extra={
                "method": "GET",
                "url": sanitize_url(url),
                "status": None,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                "bytes": 0,
                "error_type": type(exc).__name__,
            },
        )
        raise
    else:
        breaker_registry.record(lease, classify_http_status(response.status_code))
    finally:
        await client.aclose()
    logger.debug(
        "upstream_http",
        extra={
            "method": "GET",
            "url": sanitize_url(str(response.request.url)),
            "status": response.status_code,
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            "bytes": len(response.content),
        },
    )

    if response.status_code != 200:
        return False
    try:
        subsonic = response.json().get("subsonic-response", {})
    except (AttributeError, ValueError):
        return False
    return bool(subsonic.get("status") == "ok")


def verify_credentials(creds: ClientCredentials) -> str:
    """Verify credentials and return the authenticated username.

    In ``gateway`` mode authentication is delegated to the configured upstream
    `ping`; the local ``clients`` list is not consulted. In ``standalone`` mode
    the local list is checked.

    Supports plaintext (``u``+``p`` / Basic) and Subsonic token auth
    (``t`` = md5(password + ``s``), compared case-insensitively with
    ``hmac.compare_digest``). Malformed tokens and empty salts are
    authentication failures, never server errors. When ``auth.guest_mode`` is
    enabled an authentication failure falls back to the synthetic guest user.
    """
    settings = get_settings()
    try:
        return _verify_credentials(settings, creds)
    except HTTPException:
        if _guest_mode(settings):
            return GUEST_USERNAME
        raise


def _verify_credentials(settings: Settings, creds: ClientCredentials) -> str:
    mode = getattr(getattr(settings, "server", None), "mode", "standalone")
    if mode == "gateway":
        upstream = _gateway_upstream(settings)
        if upstream is None:
            # Config validation rejects this combination; fail closed otherwise.
            logger.error("gateway_mode_without_upstream")
        else:
            try:
                if asyncio.run(_upstream_accepts(upstream, creds)):
                    return creds.username
            except Exception:
                # Upstream unreachable or misbehaving: do not authenticate.
                logger.warning("gateway_upstream_auth_failed")
        raise _unauthorized("Invalid credentials")
    if settings and hasattr(settings, "clients"):
        for client in settings.clients:
            if not hmac.compare_digest(
                client.username.encode("utf-8"), creds.username.encode("utf-8")
            ):
                continue
            if creds.token is not None:
                if not creds.salt:
                    raise _unauthorized("Invalid credentials")
                try:
                    token_bytes = bytes.fromhex(creds.token)
                except (ValueError, TypeError):
                    raise _unauthorized("Invalid credentials") from None
                expected = hashlib.md5(  # noqa: S324 - MD5 mandated by Subsonic token scheme
                    (client.password + creds.salt).encode()
                ).digest()
                if hmac.compare_digest(token_bytes, expected):
                    return creds.username
            elif creds.password is not None and hmac.compare_digest(
                client.password.encode("utf-8"), creds.password.encode("utf-8")
            ):
                return creds.username
    raise _unauthorized("Invalid credentials")


def get_current_client(request: Request) -> str:
    """Dependency to get the current authenticated client.

    Credentials come from the Subsonic query params (u/p) or a Basic auth
    header. Tests override this dependency directly. With ``auth.guest_mode``
    enabled, missing or rejected credentials authenticate as ``guest``.
    """
    try:
        creds = extract_credentials(request)
        if creds is None:
            raise _unauthorized("Authentication required")
        username = verify_credentials(creds)
    except HTTPException:
        if not _guest_mode():
            request.state.auth = "failed"
            raise
        username = GUEST_USERNAME
    request.state.auth = "ok"
    return username
