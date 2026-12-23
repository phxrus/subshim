"""Code 70 (data not found) is logged at debug, not warning/error."""

from __future__ import annotations

from collections.abc import MutableMapping
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from structlog.testing import capture_logs

from subshim.api.deps import render_response
from subshim.api.errors import SubsonicError as SubsonicErrorExc
from subshim.api.errors import register_error_handlers
from subshim.api.models import SubsonicError as SubsonicErrorModel
from subshim.api.models import SubsonicErrorResponse


def _log_levels(logs: list[MutableMapping[str, Any]]) -> dict[str, str]:
    """Map event name -> log level from captured structlog entries."""
    levels: dict[str, str] = {}
    for entry in logs:
        event = entry.get("event")
        if event:
            level = entry.get("log_level")
            if isinstance(level, str):
                levels[event] = level
    return levels


def _make_app() -> FastAPI:
    app = FastAPI()
    register_error_handlers(app)

    @app.get("/rest/test70")
    def _raise70() -> None:
        raise SubsonicErrorExc(70, "data not found")

    @app.get("/rest/test10")
    def _raise10() -> None:
        raise SubsonicErrorExc(10, "invalid parameter")

    return app


def test_subsonic_error_code_70_logs_debug() -> None:
    """SubsonicError with code 70 is logged at debug level."""
    app = _make_app()
    client = TestClient(app)
    with capture_logs() as logs:
        response = client.get("/rest/test70")

    assert response.status_code == 200
    levels = _log_levels(logs)
    assert levels.get("subsonic_error") == "debug"


def test_subsonic_error_code_other_logs_warning() -> None:
    """SubsonicError with a non-70 code is still logged at warning level."""
    app = _make_app()
    client = TestClient(app)
    with capture_logs() as logs:
        response = client.get("/rest/test10")

    assert response.status_code == 200
    levels = _log_levels(logs)
    assert levels.get("subsonic_error") == "warning"


def test_client_error_code_70_logs_debug() -> None:
    """SubsonicErrorResponse with code 70 is logged at debug level."""

    envelope = SubsonicErrorResponse(
        error=SubsonicErrorModel(code=70, message="data not found")
    )
    with capture_logs() as logs:
        render_response(envelope, "json")

    levels = _log_levels(logs)
    assert levels.get("client_error") == "debug"


def test_client_error_code_other_logs_warning() -> None:
    """SubsonicErrorResponse with a non-70 code is logged at warning level."""

    envelope = SubsonicErrorResponse(
        error=SubsonicErrorModel(code=10, message="invalid parameter")
    )
    with capture_logs() as logs:
        render_response(envelope, "json")

    levels = _log_levels(logs)
    assert levels.get("client_error") == "warning"
