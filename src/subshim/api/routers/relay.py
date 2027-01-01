"""Relay unknown `/rest/*` requests to the configured upstream (ADR-0013)."""

from __future__ import annotations

import asyncio
import os
import re
import time
from collections.abc import AsyncIterator, Iterable
from urllib.parse import parse_qsl, unquote_plus, urlencode, urlsplit

import httpx
import structlog
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from subshim.api.auth import upstream_credentials
from subshim.api.deps import get_format, render_response
from subshim.api.errors import parse_error_envelope, subsonic_code_for_status
from subshim.api.models import (
    SubsonicError,
    SubsonicErrorResponse,
    SubsonicResponseBase,
)
from subshim.api.relay_info import (
    RELAYED_PROVIDER_ID,
    endpoint_name,
    normalize_envelope,
    response_kind,
    translate_info_response,
    translate_relay_query,
    upstream_info_path,
)
from subshim.core.circuit_breaker import (
    DEFAULT_RELAY_OPEN_MESSAGE,
    CircuitOpenError,
    Outcome,
    canonical_upstream_provider_id,
    classify_exception,
    classify_http_status,
    get_circuit_breaker_registry,
    normalize_upstream_host,
)
from subshim.core.config import UpstreamConfig, get_settings
from subshim.core.config_secrets import SECRET_ENV_VARS
from subshim.core.upstream_state import UPSTREAM_STILL_DOWN
from subshim.logging_setup import sanitize_url

logger = structlog.get_logger()

_TYPES = {"subsonic", "subsonic_upstream"}
_HOP_BY_HOP = {
    "connection", "keep-alive", "te", "trailer", "transfer-encoding", "upgrade",
}  # fmt: skip
_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
_SECRET_PARAM = re.compile(r"(?i)\b([upts])=([^&\s]*)")
_CREDENTIAL_PARAMS = frozenset({"u", "p", "t", "s"})
_CREDENTIAL_FIELDS = _CREDENTIAL_PARAMS | frozenset(
    {"username", "password", "token", "salt", "apikey", "api_key", "access_token"}
)
_FORM_CONTENT_TYPE = "application/x-www-form-urlencoded"
_CREDENTIAL_HEADERS = frozenset({"authorization"})
_CREDENTIAL_HEADER_PREFIXES = (
    "x-auth",
    "x-token",
    "x-api-key",
    "x-session",
    "x-secret",
    "x-credential",
    "x-password",
)
_CREDENTIAL_MARKER = re.compile(
    r"(?i)(auth|token|session|passw|secret|credential|jwt|sid|api[-_]?key)"
)


class _BodyTooLarge(Exception):
    pass


def _select_upstream() -> UpstreamConfig | None:
    ups = [u for u in get_settings().upstreams if u.url and u.type in _TYPES]
    selected = next((u for u in ups if u.default), ups[0] if ups else None)
    logger.debug(
        "upstream_selected",
        provider=selected.name if selected else None,
    )
    return selected


def _redact(text: str) -> str:
    text = _SECRET_PARAM.sub(lambda m: f"{m.group(1)}=***", text)
    settings = get_settings()
    secrets: list[str] = []
    for upstream in getattr(settings, "upstreams", []):
        for attr in ("username", "password", "token"):
            value = getattr(upstream, attr, None)
            if value:
                secrets.append(str(value))
    for client in getattr(settings, "clients", []):
        for attr in ("username", "password"):
            value = getattr(client, attr, None)
            if value:
                secrets.append(str(value))
    # Env-resolved secrets (``*_FILE`` values) may not be in settings yet
    # (for example the yandex OAuth token read from a file): mask them too.
    for name in SECRET_ENV_VARS:
        value = os.environ.get(name)
        if value:
            secrets.append(str(value))
    for secret in secrets:
        text = text.replace(secret, "***")
    return text


def _deployment_mode() -> str:
    server = getattr(get_settings(), "server", None)
    return str(getattr(server, "mode", "standalone"))


def _relay_query(query: str, upstream: UpstreamConfig, mode: str) -> str:
    """Return the upstream query string for ``mode``.

    ``standalone`` never forwards client credentials: they are removed and the
    configured upstream credentials take their place. ``gateway`` forwards the
    client query unchanged because the upstream is the authority for it.
    """
    if mode != "standalone":
        return query
    pairs = [
        (key, value)
        for key, value in parse_qsl(query, keep_blank_values=True)
        if key.lower() not in _CREDENTIAL_PARAMS
    ]
    pairs.extend(upstream_credentials(upstream).items())
    return urlencode(pairs)


def _is_form_body(request: Request) -> bool:
    content_type = request.headers.get("content-type", "")
    return content_type.split(";", 1)[0].strip().lower() == _FORM_CONTENT_TYPE


def _rewrite_form_body(body: bytes, upstream: UpstreamConfig) -> bytes:
    """Strip client credentials from a form body and add upstream credentials.

    Fields other than credential fields are kept byte-for-byte and in their
    original order; the configured upstream credentials are appended.
    """
    fields = [
        part
        for part in body.split(b"&")
        if part
        and unquote_plus(part.split(b"=", 1)[0].decode("latin-1")).lower()
        not in _CREDENTIAL_FIELDS
    ]
    credentials = urlencode(upstream_credentials(upstream)).encode()
    if credentials:
        fields.append(credentials)
    return b"&".join(fields)


def _is_credential_cookie(name: str) -> bool:
    name = name.strip()
    return name.lower() in _CREDENTIAL_PARAMS or bool(_CREDENTIAL_MARKER.search(name))


def _strip_credential_cookies(value: str) -> str | None:
    kept = [
        cookie.strip()
        for cookie in value.split(";")
        if not _is_credential_cookie(cookie.split("=", 1)[0])
    ]
    return "; ".join(kept) or None


def _is_credential_header(key: str) -> bool:
    if key in _CREDENTIAL_HEADERS or key.startswith(_CREDENTIAL_HEADER_PREFIXES):
        return True
    return key.startswith("x-") and bool(_CREDENTIAL_MARKER.search(key))


def _headers(
    raw: Iterable[tuple[bytes, bytes]], drop_host: bool, *, strip_credentials: bool
) -> list[tuple[str, str]]:
    headers: list[tuple[str, str]] = []
    for name, value in raw:
        key = name.decode("latin-1").lower()
        if (
            key in _HOP_BY_HOP
            or key.startswith("proxy-")
            or (drop_host and key == "host")
        ):
            continue
        text = value.decode("latin-1")
        if strip_credentials:
            if _is_credential_header(key):
                continue
            if key == "cookie":
                stripped = _strip_credential_cookies(text)
                if stripped is None:
                    continue
                text = stripped
        headers.append((key, text))
    return headers


def _upstream_host(url: str | None) -> str | None:
    if not url:
        return None
    parts = urlsplit(url)
    host = parts.hostname
    port = parts.port
    if host is None:
        return None
    return f"{host}:{port}" if port else host


def _upstream_url(base: str, path: str, query: str) -> str:
    base = base.rstrip("/")
    suffix = path.removeprefix("/rest") if base.endswith("/rest") else path
    url = base + (suffix if suffix.startswith("/") else f"/{suffix}")
    return f"{url}?{query}" if query else url


async def _limited_body(request: Request, limit: int) -> AsyncIterator[bytes]:
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise _BodyTooLarge
        yield chunk


async def _read_body(request: Request, limit: int) -> bytes:
    chunks: list[bytes] = []
    async for chunk in _limited_body(request, limit):
        chunks.append(chunk)
    return b"".join(chunks)


def create_relay_client(
    timeout: int,
    *,
    verify: bool = True,
    ca_bundle: str = "",
) -> httpx.AsyncClient:
    client_verify: bool | str = ca_bundle if verify and ca_bundle else verify
    return httpx.AsyncClient(
        timeout=httpx.Timeout(timeout),
        follow_redirects=False,
        verify=client_verify,
    )


def create_relay_client_for(
    upstream: UpstreamConfig, timeout: int
) -> httpx.AsyncClient:
    """Create the relay client with the upstream's TLS settings."""
    if upstream.verify and not upstream.ca_bundle:
        return create_relay_client(timeout)
    return create_relay_client(
        timeout,
        verify=upstream.verify,
        ca_bundle=upstream.ca_bundle,
    )


_DEGRADED_EMPTY_ENDPOINTS = frozenset(
    {
        "getArtistInfo2",
        "getTopSongs",
        "getPodcasts",
        "getNewestPodcasts",
        "getVideos",
        "getChatMessages",
    }
)
# Optional media endpoints that upstreams such as Navidrome answer with
# HTTP 410 Gone when they do not implement them. Auth, malformed-request and
# business errors (other 4xx statuses) keep the failed envelope.
_DEGRADED_GONE_ENDPOINTS = frozenset(
    {"getPodcasts", "getNewestPodcasts", "getVideos", "getChatMessages"}
)


class _EmptyArtistInfo2(BaseModel):
    """Empty ``artistInfo2`` payload for a degraded relay response."""


class _EmptyTopSongs(BaseModel):
    """Empty ``topSongs`` payload for a degraded relay response."""

    song: list[dict[str, object]] = Field(default_factory=list)


class _EmptyPodcasts(BaseModel):
    """Empty ``podcasts`` payload for a degraded relay response."""

    channel: list[dict[str, object]] = Field(default_factory=list)


class _EmptyNewestPodcasts(BaseModel):
    """Empty ``newestPodcasts`` payload for a degraded relay response."""

    episode: list[dict[str, object]] = Field(default_factory=list)


class _EmptyVideos(BaseModel):
    """Empty ``videos`` payload for a degraded relay response."""

    video: list[dict[str, object]] = Field(default_factory=list)


class _EmptyChatMessages(BaseModel):
    """Empty ``chatMessages`` payload for a degraded relay response."""

    chatMessage: list[dict[str, object]] = Field(default_factory=list)


class _EmptyArtistInfo2Response(SubsonicResponseBase):
    artistInfo2: _EmptyArtistInfo2 = Field(default_factory=_EmptyArtistInfo2)


class _EmptyTopSongsResponse(SubsonicResponseBase):
    topSongs: _EmptyTopSongs = Field(default_factory=_EmptyTopSongs)


class _EmptyPodcastsResponse(SubsonicResponseBase):
    podcasts: _EmptyPodcasts = Field(default_factory=_EmptyPodcasts)


class _EmptyNewestPodcastsResponse(SubsonicResponseBase):
    newestPodcasts: _EmptyNewestPodcasts = Field(default_factory=_EmptyNewestPodcasts)


class _EmptyVideosResponse(SubsonicResponseBase):
    videos: _EmptyVideos = Field(default_factory=_EmptyVideos)


class _EmptyChatMessagesResponse(SubsonicResponseBase):
    chatMessages: _EmptyChatMessages = Field(default_factory=_EmptyChatMessages)


_DEGRADED_RESPONSES: dict[str, type[SubsonicResponseBase]] = {
    "getArtistInfo2": _EmptyArtistInfo2Response,
    "getTopSongs": _EmptyTopSongsResponse,
    "getPodcasts": _EmptyPodcastsResponse,
    "getNewestPodcasts": _EmptyNewestPodcastsResponse,
    "getVideos": _EmptyVideosResponse,
    "getChatMessages": _EmptyChatMessagesResponse,
}


def _should_degrade_for_status(path: str, status_code: int) -> bool:
    """Return whether an upstream HTTP error becomes an empty success."""
    endpoint = endpoint_name(path)
    if endpoint not in _DEGRADED_EMPTY_ENDPOINTS:
        return False
    if status_code >= 500:
        return True
    return status_code == 410 and endpoint in _DEGRADED_GONE_ENDPOINTS


def _is_provider_scoped_artist_id(value: str) -> bool:
    """Return whether ``value`` is a canonical non-relayed provider artist ID."""
    provider, sep, remainder = value.partition(":")
    if not sep or not provider or provider == RELAYED_PROVIDER_ID:
        return False
    kind, kind_sep, external = remainder.partition(":")
    return kind_sep == ":" and kind == "artist" and bool(external)


def _is_provider_scoped_artist_info_request(path: str, query: str) -> bool:
    """Return whether the request targets a provider-scoped getArtistInfo2 ID."""
    if endpoint_name(path) != "getArtistInfo2":
        return False
    return any(
        key == "id" and _is_provider_scoped_artist_id(value)
        for key, value in parse_qsl(query, keep_blank_values=True)
    )


def _degraded_empty_response(path: str, request: Request) -> Response | None:
    """Return a valid empty success envelope for optional relayed endpoints.

    Info enrichments (``getArtistInfo2``, ``getTopSongs``) and optional media
    collections (podcasts, videos, chat) return an empty successful payload
    when the relay is unconfigured, the upstream is unreachable, or the
    upstream reports the endpoint as unsupported.
    """
    endpoint = endpoint_name(path)
    response_type = _DEGRADED_RESPONSES.get(endpoint)
    if response_type is None:
        return None
    envelope = response_type()
    logger.info(
        "relay_degraded_empty",
        endpoint=endpoint,
        path=_redact(request.url.path),
    )
    response_format = get_format(request, request.query_params.get("f"))
    return render_response(envelope, response_format)


router: APIRouter = APIRouter(tags=["relay"])


def _breaker_open_response(path: str, request: Request) -> Response:
    """Render a relay fail-fast response without touching the network."""
    degraded = _degraded_empty_response(path, request)
    if degraded is not None:
        return degraded
    response_format = get_format(request, request.query_params.get("f"))
    return render_response(
        SubsonicErrorResponse(
            error=SubsonicError(code=0, message=DEFAULT_RELAY_OPEN_MESSAGE)
        ),
        response_format,
        log_error=False,
    )


@router.api_route("/rest/{path:path}", methods=_METHODS)
async def relay(request: Request, path: str) -> Response:
    """Relay an unknown `/rest/*` request to the configured Subsonic upstream."""
    if _is_provider_scoped_artist_info_request(path, request.url.query):
        degraded = _degraded_empty_response(path, request)
        if degraded is not None:
            return degraded
    upstream = _select_upstream()
    if upstream is None or not upstream.url:
        degraded = _degraded_empty_response(path, request)
        if degraded is not None:
            return degraded
        envelope = SubsonicErrorResponse(
            error=SubsonicError(
                code=0,
                message="Endpoint not supported by this server",
            )
        )
        response_format = get_format(request, request.query_params.get("f"))
        return render_response(envelope, response_format)
    limit = get_settings().server.max_request_size
    too_large = {"detail": "Request body too large"}
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        return JSONResponse(status_code=413, content=too_large)

    started = time.perf_counter()
    mode = _deployment_mode()
    strip_credentials = mode == "standalone"
    headers = _headers(
        request.headers.raw,
        True,
        strip_credentials=strip_credentials,
    )
    try:
        if strip_credentials and _is_form_body(request):
            form = await _read_body(request, limit)
            body_content = _rewrite_form_body(form, upstream)
            headers = [
                (key, value) for key, value in headers if key != "content-length"
            ]
            headers.append(("content-length", str(len(body_content))))
            content: bytes | AsyncIterator[bytes] = body_content
        else:
            content = _limited_body(request, limit)
    except _BodyTooLarge:
        return JSONResponse(status_code=413, content=too_large)

    breaker_registry = get_circuit_breaker_registry()
    breaker_provider = canonical_upstream_provider_id(upstream.type)
    breaker_host = normalize_upstream_host(upstream.url)
    try:
        breaker_lease = breaker_registry.admit(breaker_provider, breaker_host)
    except CircuitOpenError:
        return _breaker_open_response(path, request)

    client = create_relay_client_for(
        upstream,
        get_settings().server.request_timeout,
    )
    query = translate_relay_query(
        path,
        _relay_query(request.url.query, upstream, mode),
    )
    upstream_path = upstream_info_path(path)
    try:
        outbound = client.build_request(
            request.method,
            _upstream_url(upstream.url, f"/rest/{upstream_path}", query),
            headers=headers,
            content=content,
        )
    except Exception:
        breaker_registry.record(breaker_lease, Outcome.NEUTRAL)
        await client.aclose()
        raise
    safe_url = sanitize_url(str(outbound.url))
    upstream_host = _upstream_host(upstream.url)
    sent_at = time.perf_counter()
    try:
        upstream_response = await client.send(outbound, stream=True)
        breaker_registry.record(
            breaker_lease, classify_http_status(upstream_response.status_code)
        )
        result = request.app.state.upstream_state.record(
            upstream.name,
            upstream_host,
            True,
            interval=float(
                getattr(
                    getattr(get_settings(), "logging", None),
                    "upstream_interval",
                    60,
                )
            ),
        )
        if result is not None:
            event, suppressed = result
            state = request.app.state.upstream_state.snapshot().get(
                (upstream.name, upstream_host or ""),
                {},
            )
            logger.info(
                "upstream recovered",
                provider=upstream.name,
                host=upstream_host,
                method=request.method,
                url=safe_url,
                state_event=event,
                suppressed_repeats=suppressed,
                failed=state.get("last_failure_count", 0),
                down_s=round(float(state.get("down_time") or 0.0), 1),
                duration_ms=round((time.perf_counter() - started) * 1000, 1),
            )
    except _BodyTooLarge:
        breaker_registry.record(breaker_lease, Outcome.NEUTRAL)
        await client.aclose()
        return JSONResponse(status_code=413, content=too_large)
    except asyncio.CancelledError:
        breaker_registry.record(breaker_lease, Outcome.NEUTRAL)
        await client.aclose()
        raise
    except httpx.HTTPError as exc:
        breaker_registry.record(breaker_lease, classify_exception(exc))
        await client.aclose()
        result = request.app.state.upstream_state.record(
            upstream.name,
            upstream_host,
            False,
            interval=float(
                getattr(
                    getattr(get_settings(), "logging", None), "upstream_interval", 60
                )
            ),
        )
        if result is not None:
            event, suppressed = result
            state = request.app.state.upstream_state.snapshot().get(
                (upstream.name, upstream_host or ""),
                {},
            )
            if event == UPSTREAM_STILL_DOWN:
                logger.warning(
                    "upstream still down",
                    provider=upstream.name,
                    host=upstream_host,
                    method=request.method,
                    url=safe_url,
                    path=_redact(request.url.path),
                    error=_redact(str(exc)),
                    state_event=event,
                    suppressed_repeats=suppressed,
                    failed=state.get("failure_count", 0),
                    down_s=round(float(state.get("down_time") or 0.0), 1),
                    duration_ms=round((time.perf_counter() - started) * 1000, 1),
                )
            else:
                logger.warning(
                    "upstream unreachable",
                    provider=upstream.name,
                    host=upstream_host,
                    method=request.method,
                    url=safe_url,
                    path=_redact(request.url.path),
                    error=_redact(str(exc)),
                    state_event=event,
                    suppressing_repeats=1,
                    suppressed_repeats=suppressed,
                    duration_ms=round((time.perf_counter() - started) * 1000, 1),
                )
        response_format = get_format(request, request.query_params.get("f"))
        degraded = _degraded_empty_response(path, request)
        if degraded is not None:
            return degraded
        return render_response(
            SubsonicErrorResponse(
                error=SubsonicError(
                    code=0,
                    message="Upstream service unavailable",
                )
            ),
            response_format,
            log_error=False,
        )

    if upstream_response.status_code >= 400:
        upstream_body = await upstream_response.aread()
        await upstream_response.aclose()
        await client.aclose()
        parsed = parse_error_envelope(upstream_body)
        if parsed is not None:
            code, message = parsed
        else:
            code = subsonic_code_for_status(upstream_response.status_code)
            message = f"Upstream returned HTTP {upstream_response.status_code}"
        logger.warning(
            "relay_upstream_error",
            provider=upstream.name,
            path=_redact(request.url.path),
            status=upstream_response.status_code,
            code=code,
            error=_redact(message),
            duration_ms=round((time.perf_counter() - started) * 1000, 1),
        )
        response_format = get_format(request, request.query_params.get("f"))
        if _should_degrade_for_status(path, upstream_response.status_code):
            degraded = _degraded_empty_response(path, request)
            if degraded is not None:
                return degraded
        return render_response(
            SubsonicErrorResponse(error=SubsonicError(code=code, message=message)),
            response_format,
            log_error=False,
        )

    kind = response_kind(upstream_response.headers.get("content-type"))
    declared_length = upstream_response.headers.get("content-length")
    within_limit = not (
        declared_length and declared_length.isdigit() and int(declared_length) > limit
    )
    if kind is not None and within_limit:
        upstream_body = await upstream_response.aread()
        response_body = upstream_body
        translated = translate_info_response(path, kind, upstream_body)
        response_body = upstream_body if translated is None else translated
        normalized = normalize_envelope(kind, response_body)
        response_body = normalized if normalized is not None else response_body
        response_headers = dict(
            _headers(upstream_response.headers.raw, False, strip_credentials=False)
        )
        await upstream_response.aclose()
        await client.aclose()
        logger.debug(
            "upstream_http",
            method=request.method,
            url=safe_url,
            status=upstream_response.status_code,
            duration_ms=round((time.perf_counter() - sent_at) * 1000, 1),
            bytes=len(response_body),
        )
        response_headers.pop("content-encoding", None)
        response_headers["content-length"] = str(len(response_body))
        return Response(
            content=response_body,
            status_code=upstream_response.status_code,
            headers=response_headers,
        )

    async def body() -> AsyncIterator[bytes]:
        total = 0
        try:
            async for chunk in upstream_response.aiter_raw():
                total += len(chunk)
                yield chunk
        finally:
            await upstream_response.aclose()
            await client.aclose()
            logger.debug(
                "upstream_http",
                method=request.method,
                url=safe_url,
                status=upstream_response.status_code,
                duration_ms=round((time.perf_counter() - sent_at) * 1000, 1),
                bytes=total,
            )

    return StreamingResponse(
        body(),
        status_code=upstream_response.status_code,
        headers=dict(
            _headers(upstream_response.headers.raw, False, strip_credentials=False)
        ),
    )
