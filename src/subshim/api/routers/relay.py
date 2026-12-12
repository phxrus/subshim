"""Relay unknown `/rest/*` requests to the configured upstream (ADR-0013)."""

from __future__ import annotations

import re
import time
from collections.abc import AsyncIterator, Iterable

import httpx
import structlog
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from subshim.api.deps import get_format, render_response
from subshim.api.models import SubsonicError, SubsonicErrorResponse
from subshim.core.config import UpstreamConfig, get_settings

logger = structlog.get_logger()

_TYPES = {"subsonic", "subsonic_upstream"}
_HOP_BY_HOP = {
    "connection", "keep-alive", "te", "trailer", "transfer-encoding", "upgrade",
}  # fmt: skip
_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
_SECRET_PARAM = re.compile(r"(?i)\b([pts])=([^&\s]*)")


class _BodyTooLarge(Exception):
    pass


def _select_upstream() -> UpstreamConfig | None:
    ups = [u for u in get_settings().upstreams if u.url and u.type in _TYPES]
    return next((u for u in ups if u.default), ups[0] if ups else None)


def _redact(text: str) -> str:
    text = _SECRET_PARAM.sub(lambda m: f"{m.group(1)}=***", text)
    for password in (u.password for u in get_settings().upstreams if u.password):
        text = text.replace(password, "***")
    return text


def _headers(
    raw: Iterable[tuple[bytes, bytes]], drop_host: bool
) -> list[tuple[str, str]]:
    return [
        (key, value.decode("latin-1"))
        for name, value in raw
        if (key := name.decode("latin-1").lower()) not in _HOP_BY_HOP
        and not key.startswith("proxy-")
        and not (drop_host and key == "host")
    ]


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


def create_relay_client(timeout: int) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=httpx.Timeout(timeout), follow_redirects=False)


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
    client = create_relay_client(get_settings().server.request_timeout)
    outbound = client.build_request(
        request.method,
        _upstream_url(upstream.url, f"/rest/{path}", request.url.query),
        headers=_headers(request.headers.raw, True),
        content=_limited_body(request, limit),
    )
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
            path=_redact(request.url.path),
            error=_redact(str(exc)),
            duration_ms=round((time.perf_counter() - started) * 1000, 1),
        )
        return JSONResponse(status_code=502, content={"detail": "Relay failed"})

    async def body() -> AsyncIterator[bytes]:
        try:
            async for chunk in upstream_response.aiter_raw():
                yield chunk
        finally:
            await upstream_response.aclose()
            await client.aclose()

    return StreamingResponse(
        body(),
        status_code=upstream_response.status_code,
        headers=dict(_headers(upstream_response.headers.raw, False)),
    )
