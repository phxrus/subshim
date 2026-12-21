"""Relay unknown `/rest/*` requests to the configured upstream (ADR-0013)."""

from __future__ import annotations

import json
import re
import time
from collections.abc import AsyncIterator, Iterable
from urllib.parse import parse_qsl, unquote_plus, urlencode
from xml.etree import ElementTree as ET

import httpx
import structlog
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from subshim import __version__
from subshim.api.auth import upstream_credentials
from subshim.api.deps import get_format, render_response
from subshim.api.errors import parse_error_envelope, subsonic_code_for_status
from subshim.api.models import SubsonicError, SubsonicErrorResponse
from subshim.api.relay_info import (
    is_artist_info_endpoint,
    response_kind,
    translate_artist_info_response,
    translate_info_query,
)
from subshim.core.config import UpstreamConfig, get_settings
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


# Subsonic/OpenSubsonic endpoints whose relayed envelopes are normalized
# (per ADR-0013 as amended by ADR-0027 item 6).
_NORMALIZE_PATHS = {"getScanStatus", "getArtistInfo2", "getOpenSubsonicExtensions"}


def _normalize_envelope(body: bytes, content_type: str) -> tuple[bytes, str | None]:
    """Normalize a relayed Subsonic envelope identity (JSON or XML).

    Sets ``type`` to ``subshim`` and ``serverVersion`` to the installed
    package version, leaving all other response values verbatim. Returns
    the (possibly rewritten) body and the new content type, or the
    original body and ``None`` when no envelope was found or parsed.

    ``content_type`` is the upstream response content type; it selects
    JSON vs XML handling regardless of the request's ``f`` parameter.
    """
    ct = content_type.split(";", 1)[0].strip().lower()

    if ct == "application/xml":
        try:
            root = ET.fromstring(body)  # noqa: S314 - server-generated XML
        except ET.ParseError:
            return body, None
        if root.tag.split("}", 1)[-1] != "subsonic-response":
            return body, None
        for name, value in (("type", "subshim"), ("serverVersion", __version__)):
            root.set(name, value)
        return ET.tostring(
            root, encoding="utf-8", xml_declaration=True
        ), "application/xml"

    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        return body, None
    envelope = data.get("subsonic-response") if isinstance(data, dict) else None
    if not isinstance(envelope, dict):
        return body, None
    envelope["type"] = "subshim"
    envelope["serverVersion"] = __version__
    return json.dumps(data).encode("utf-8"), "application/json"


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


router: APIRouter = APIRouter(tags=["relay"])


@router.api_route("/rest/{path:path}", methods=_METHODS)
async def relay(request: Request, path: str) -> Response:
    """Relay an unknown `/rest/*` request to the configured Subsonic upstream."""
    upstream = _select_upstream()
    if upstream is None or not upstream.url:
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
    client = create_relay_client_for(
        upstream,
        get_settings().server.request_timeout,
    )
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
        await client.aclose()
        return JSONResponse(status_code=413, content=too_large)

    query = translate_info_query(
        path,
        _relay_query(request.url.query, upstream, mode),
    )
    outbound = client.build_request(
        request.method,
        _upstream_url(upstream.url, f"/rest/{path}", query),
        headers=headers,
        content=content,
    )
    safe_url = sanitize_url(str(outbound.url))
    sent_at = time.perf_counter()
    try:
        upstream_response = await client.send(outbound, stream=True)
    except _BodyTooLarge:
        await client.aclose()
        return JSONResponse(status_code=413, content=too_large)
    except httpx.HTTPError as exc:
        await client.aclose()
        logger.warning(
            "relay_failed",
            provider=upstream.name,
            method=request.method,
            url=safe_url,
            path=_redact(request.url.path),
            error=_redact(str(exc)),
            duration_ms=round((time.perf_counter() - started) * 1000, 1),
        )
        response_format = get_format(request, request.query_params.get("f"))
        return render_response(
            SubsonicErrorResponse(
                error=SubsonicError(
                    code=0,
                    message="Upstream service unavailable",
                )
            ),
            response_format,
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
            method=request.method,
            url=safe_url,
            path=_redact(request.url.path),
            status=upstream_response.status_code,
            code=code,
            error=_redact(message),
            duration_ms=round((time.perf_counter() - started) * 1000, 1),
        )
        response_format = get_format(request, request.query_params.get("f"))
        return render_response(
            SubsonicErrorResponse(
                error=SubsonicError(
                    code=code,
                    message=message,
                )
            ),
            response_format,
        )

    if is_artist_info_endpoint(path):
        kind = response_kind(upstream_response.headers.get("content-type"))
        content_type = upstream_response.headers.get("content-type", "").split(";")[0]
        declared_length = upstream_response.headers.get("content-length")
        within_limit = not (
            declared_length
            and declared_length.isdigit()
            and int(declared_length) > limit
        )
        if kind is not None and within_limit:
            upstream_body = await upstream_response.aread()
            translated = translate_artist_info_response(kind, upstream_body)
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
                bytes=len(upstream_body),
            )
            response_body = upstream_body if translated is None else translated
            normalized_body, normalized_type = _normalize_envelope(
                response_body, content_type
            )
            if normalized_type is not None:
                response_body = normalized_body
                response_headers.pop("content-type", None)
            response_headers.pop("content-encoding", None)
            response_headers["content-length"] = str(len(response_body))
            return Response(
                content=response_body,
                status_code=upstream_response.status_code,
                media_type=normalized_type or content_type,
                headers=response_headers,
            )

    content_type = upstream_response.headers.get("content-type", "").split(";")[0]

    if path in _NORMALIZE_PATHS and content_type == "application/json":
        envelope_body = await upstream_response.aread()
        normalized_body, normalized_type = _normalize_envelope(
            envelope_body, content_type
        )
        if normalized_type is not None:
            await upstream_response.aclose()
            await client.aclose()
            logger.debug(
                "upstream_http",
                method=request.method,
                url=safe_url,
                status=upstream_response.status_code,
                duration_ms=round((time.perf_counter() - sent_at) * 1000, 1),
                bytes=len(normalized_body),
            )
            return Response(
                content=normalized_body,
                status_code=upstream_response.status_code,
                media_type=normalized_type or "application/json",
            )
        await upstream_response.aclose()
        await client.aclose()
        return Response(
            content=envelope_body,
            status_code=upstream_response.status_code,
            media_type=content_type,
        )

    if path in _NORMALIZE_PATHS and content_type == "application/xml":
        envelope_body = await upstream_response.aread()
        normalized_body, normalized_type = _normalize_envelope(
            envelope_body, content_type
        )
        if normalized_type is not None:
            await upstream_response.aclose()
            await client.aclose()
            logger.debug(
                "upstream_http",
                method=request.method,
                url=safe_url,
                status=upstream_response.status_code,
                duration_ms=round((time.perf_counter() - sent_at) * 1000, 1),
                bytes=len(normalized_body),
            )
            return Response(
                content=normalized_body,
                status_code=upstream_response.status_code,
                media_type=normalized_type or "application/xml",
            )
        await upstream_response.aclose()
        await client.aclose()
        return Response(
            content=envelope_body,
            status_code=upstream_response.status_code,
            media_type=content_type,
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
