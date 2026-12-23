"""Request-path tests for enrichment wiring (PR B of split).

Covers: stream/download return before enrichment completes (fire-and-forget),
enrichment errors never surface on the request path, and enrichment is gated
by ``enrichment.enabled=false`` default. Service lifecycle tests live in
tests/test_enrichment_service.py (PR A).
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


# ---------------------------------------------------------------------------
# Fire-and-forget: stream/download return before enrichment completes
# ---------------------------------------------------------------------------


def test_stream_returns_before_enrichment_completes(
    app: TestClient, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``/rest/stream`` returns HTTP 200 without awaiting enrichment."""
    _mock_stream_service(monkeypatch)

    enrichment_mock = MagicMock()

    async def slow_enrich(track_id: str) -> None:
        # Would block the request path if enrichment were awaited.
        await asyncio.sleep(30)

    enrichment_mock.enrich_track = slow_enrich
    main_module._enrichment_service = enrichment_mock

    start = time.perf_counter()
    response = client.get("/rest/stream?id=mock:1")
    elapsed = time.perf_counter() - start

    assert response.status_code == 200
    assert elapsed < 2.0, f"stream() waited {elapsed:.2f}s for enrichment"


def test_download_returns_before_enrichment_completes(
    app: TestClient, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``/rest/download`` returns HTTP 200 without awaiting enrichment."""
    _mock_stream_service(monkeypatch)

    enrichment_mock = MagicMock()

    async def slow_enrich(track_id: str) -> None:
        await asyncio.sleep(30)

    enrichment_mock.enrich_track = slow_enrich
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
    app: TestClient, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An enrichment failure does not change the stream response."""
    _mock_stream_service(monkeypatch)

    enrichment_mock = MagicMock()
    enrichment_mock.enrich_track = AsyncMock(side_effect=RuntimeError("boom"))
    main_module._enrichment_service = enrichment_mock

    response = client.get("/rest/stream?id=mock:1")
    assert response.status_code == 200


def test_download_enrichment_error_swallowed(
    app: TestClient, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An enrichment failure does not change the download response."""
    _mock_stream_service(monkeypatch)

    enrichment_mock = MagicMock()
    enrichment_mock.enrich_track = AsyncMock(side_effect=RuntimeError("boom"))
    main_module._enrichment_service = enrichment_mock

    response = client.get("/rest/download?id=mock:1")
    assert response.status_code == 200


# ---------------------------------------------------------------------------
# Enrichment is gated by enrichment.enabled=false (default)
# ---------------------------------------------------------------------------


def test_enrichment_disabled_by_default(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Default config has enrichment.enabled=False, so enrich_track is a no-op."""
    _mock_stream_service(monkeypatch)

    response = client.get("/rest/stream?id=mock:1")
    assert response.status_code == 200

    # Reset any service left by earlier tests so get_enrichment_service()
    # constructs a fresh one from the default config.
    main_module._enrichment_service = None
    svc = main_module.get_enrichment_service()
    assert svc._enabled is False
