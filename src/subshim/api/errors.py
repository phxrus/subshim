"""Subsonic error layer: map errors under ``/rest/*`` to the API envelope."""

from __future__ import annotations

import json
from typing import Any

import structlog
from fastapi import FastAPI, Request
from fastapi.exception_handlers import (
    http_exception_handler,
    request_validation_exception_handler,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import PlainTextResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from subshim.api.deps import get_format, render_response
from subshim.api.models import SubsonicError as SubsonicErrorPayload
from subshim.api.models import SubsonicErrorResponse

logger = structlog.get_logger()

_REST_PATH = "/rest"


class SubsonicError(Exception):
    """Error that becomes a Subsonic ``status: failed`` envelope.

    The HTTP status defaults to 200 because Subsonic errors normally travel in
    the envelope. Pass ``status_code`` for endpoints that must return a
    non-200 status (for example ``getCoverArt`` answering 404).
    """

    def __init__(self, code: int, message: str, *, status_code: int = 200) -> None:
        self.code = code
        self.message = message
        self.status_code = status_code
        super().__init__(message)


def is_rest_path(path: str) -> bool:
    """Return whether ``path`` is an endpoint under ``/rest``."""
    return path == _REST_PATH or path.startswith(f"{_REST_PATH}/")


def subsonic_code_for_status(status_code: int) -> int:
    """Map an HTTP status code to a Subsonic error code."""
    if status_code in (401, 403):
        return 40
    if status_code in (400, 422):
        return 10
    if status_code in (404, 410):
        return 70
    return 0


def parse_error_envelope(data: bytes) -> tuple[int, str] | None:
    """Extract ``(code, message)`` from a failed Subsonic JSON envelope."""
    if not data[:64].lstrip().startswith(b"{"):
        return None
    try:
        payload: Any = json.loads(data)
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    body = payload.get("subsonic-response")
    if not isinstance(body, dict) or body.get("status") != "failed":
        return None
    error = body.get("error")
    if not isinstance(error, dict):
        return None
    code = error.get("code")
    message = error.get("message")
    if (
        isinstance(code, int)
        and not isinstance(code, bool)
        and isinstance(message, str)
    ):
        return code, message
    return None


def upstream_error(exc: BaseException) -> tuple[int, str] | None:
    """Return the Subsonic code/message of an expected upstream error.

    Upstream provider errors expose ``code`` and ``message`` without importing
    the provider layer here; HTTP status errors expose ``response.status_code``.
    """
    code = getattr(exc, "code", None)
    message = getattr(exc, "message", None)
    if (
        isinstance(code, int)
        and not isinstance(code, bool)
        and isinstance(message, str)
    ):
        return code, message
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if isinstance(status, int) and status >= 400:
        return subsonic_code_for_status(status), f"Upstream returned HTTP {status}"
    return None


def error_response(request: Request, code: int, message: str) -> Response:
    """Render a failed Subsonic envelope in the requested format."""
    response_format = get_format(request, request.query_params.get("f"))
    return render_response(
        SubsonicErrorResponse(
            error=SubsonicErrorPayload(code=code, message=message),
        ),
        response_format,
    )


class SubsonicErrorMiddleware:
    """Turn unhandled errors under ``/rest/*`` into the Subsonic envelope.

    Starlette's ``Exception`` handler re-raises after writing its response,
    which makes uvicorn log a traceback for expected upstream provider errors.
    Catching them here keeps those errors out of the server-error path.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not is_rest_path(scope.get("path", "")):
            await self.app(scope, receive, send)
            return
        started = False

        async def tracked_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        request = Request(scope)
        try:
            await self.app(scope, receive, tracked_send)
        except Exception as exc:
            if started:
                raise
            expected = upstream_error(exc)
            if expected is None:
                raise
            code, message = expected
            logger.warning(
                "upstream_error",
                path=request.url.path,
                code=code,
                message=message,
            )
            response = error_response(request, code, message)
            await response(scope, receive, send)


def _validation_message(exc: RequestValidationError) -> str:
    errors = exc.errors()
    if not errors:
        return "Required parameter is missing"
    first = errors[0]
    locations = [
        str(part)
        for part in first.get("loc", ())
        if part not in {"query", "path", "body", "header", "cookie"}
    ]
    name = ".".join(locations) or "parameter"
    if first.get("type") == "missing":
        return f"Required parameter '{name}' is missing"
    return f"Invalid parameter '{name}': {first.get('msg', 'invalid value')}"


def register_error_handlers(app: FastAPI) -> None:
    """Install the single error layer for ``/rest/*`` endpoints."""

    @app.exception_handler(SubsonicError)
    async def _subsonic_error(request: Request, exc: SubsonicError) -> Response:
        log = logger.debug if exc.code == 70 else logger.warning
        log(
            "subsonic_error",
            path=request.url.path,
            code=exc.code,
            message=exc.message,
        )
        response = error_response(request, exc.code, exc.message)
        response.status_code = exc.status_code
        return response

    @app.exception_handler(RequestValidationError)
    async def _validation_error(
        request: Request, exc: RequestValidationError
    ) -> Response:
        if not is_rest_path(request.url.path):
            return await request_validation_exception_handler(request, exc)
        return error_response(request, 10, _validation_message(exc))

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> Response:
        if not is_rest_path(request.url.path):
            return await http_exception_handler(request, exc)
        detail = exc.detail if isinstance(exc.detail, str) else "Request failed"
        return error_response(
            request, subsonic_code_for_status(exc.status_code), detail
        )

    @app.exception_handler(Exception)
    async def _unexpected_error(request: Request, exc: Exception) -> Response:
        logger.error("unhandled_error", path=request.url.path, error=str(exc))
        if not is_rest_path(request.url.path):
            return PlainTextResponse("Internal Server Error", status_code=500)
        response_format = get_format(request, request.query_params.get("f"))
        response = render_response(
            SubsonicErrorResponse(
                error=SubsonicErrorPayload(code=0, message="Internal server error"),
            ),
            response_format,
        )
        response.status_code = 500
        return response
