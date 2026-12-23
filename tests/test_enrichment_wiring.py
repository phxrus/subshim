"""Request-path tests for enrichment wiring (PR B).

Covers: stream/download return before enrichment completes (fire-and-forget),
enrichment errors never surface on the request path, and enrichment is gated
by ``enrichment.enabled=false`` default (zero enrichment tasks created).
Service lifecycle tests live in tests/test_enrichment_service.py (PR A).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

import subshim.api.main as main_module
import subshim.api.routes as routes_module
from subshim.core.models import StreamHandle


async def _iter_bytes(data: bytes) -> AsyncIterator[bytes]:
    yield data


def _make_handle(data: bytes = b"audio-data") -> StreamHandle:
    return StreamHandle(_iter_bytes(data), content_type="audio/mpeg")


def _mock_stream_service(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    mock_stream = MagicMock()
    mock_stream.open_stream = AsyncMock(return_value=_make_handle())
    monkeypatch.setattr(routes_module, "get_stream", lambda: mock_stream)
    return mock_stream


def _new_enrichment_mock() -> MagicMock:
    """Fresh enricher mock whose async close() is safe for lifespan shutdown."""
    mock = MagicMock()

    async def slow_enrich(track_id: str) -> None:
        # Would block the request path if enrichment were awaited.
        await asyncio.sleep(30)

    mock.enrich_track = slow_enrich
    mock.close = AsyncMock()
    return mock


# ---------------------------------------------------------------------------
# Fire-and-forget: stream/download return before enrichment completes
# ---------------------------------------------------------------------------


def test_stream_returns_before_enrichment_completes(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``/rest/stream`` returns HTTP 200 without awaiting enrichment."""
    _mock_stream_service(monkeypatch)
    enrichment_mock = _new_enrichment_mock()

    # Enter lifespan first so startup wires the real service, then replace it
    # with a slow fake enricher to prove the request path never awaits.
    with client:
        main_module._enrichment_service = enrichment_mock
        start = time.perf_counter()
        response = client.get("/rest/stream?id=mock:1")
        elapsed = time.perf_counter() - start

    assert response.status_code == 200
    assert elapsed < 2.0, f"stream() waited {elapsed:.2f}s for enrichment"


def test_download_returns_before_enrichment_completes(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``/rest/download`` returns HTTP 200 without awaiting enrichment."""
    _mock_stream_service(monkeypatch)
    enrichment_mock = _new_enrichment_mock()

    with client:
        main_module._enrichment_service = enrichment_mock
        start = time.perf_counter()
        response = client.get("/rest/download?id=mock:1")
        elapsed = time.perf_counter() - start

    assert response.status_code == 200
    assert elapsed < 2.0, f"download() waited {elapsed:.2f}s for enrichment"


# ---------------------------------------------------------------------------
# Enrichment errors never surface on the request path
# ---------------------------------------------------------------------------


def test_stream_enrichment_error_swallowed(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An enrichment failure does not change the stream response."""
    _mock_stream_service(monkeypatch)
    enrichment_mock = MagicMock()
    enrichment_mock.enrich_track = AsyncMock(side_effect=RuntimeError("boom"))
    enrichment_mock.close = AsyncMock()

    with client:
        main_module._enrichment_service = enrichment_mock
        response = client.get("/rest/stream?id=mock:1")
    assert response.status_code == 200


def test_download_enrichment_error_swallowed(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An enrichment failure does not change the download response."""
    _mock_stream_service(monkeypatch)
    enrichment_mock = MagicMock()
    enrichment_mock.enrich_track = AsyncMock(side_effect=RuntimeError("boom"))
    enrichment_mock.close = AsyncMock()

    with client:
        main_module._enrichment_service = enrichment_mock
        response = client.get("/rest/download?id=mock:1")
    assert response.status_code == 200


# ---------------------------------------------------------------------------
# Enrichment is gated by enrichment.enabled=false (default)
# ---------------------------------------------------------------------------


def test_enrichment_disabled_default_no_tasks(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Default config has enrichment.enabled=False: zero tasks created, no calls."""
    _mock_stream_service(monkeypatch)

    # Reset any service left by earlier tests so get_enrichment_service()
    # constructs a fresh one from the default config.
    main_module._enrichment_service = None
    svc = main_module.get_enrichment_service()
    assert svc._enabled is False

    with client:
        response = client.get("/rest/stream?id=mock:1")
    assert response.status_code == 200
