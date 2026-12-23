"""Stream resume: a broken upstream stream is completed via Range requests."""

from __future__ import annotations

import logging
from typing import Any

import httpx
import pytest

from subshim.providers.subsonic.api import SubsonicAPI

DATA = bytes(range(256)) * 4096


class BreakStream(httpx.AsyncByteStream):
    """Yields a first chunk, then closes the connection."""

    def __init__(self, data: bytes, n: int) -> None:
        self.data, self.n = data, n

    async def __aiter__(self) -> Any:
        yield self.data[: self.n]
        raise httpx.RemoteProtocolError("peer closed")

    async def aclose(self) -> None:
        pass


class FullStream(httpx.AsyncByteStream):
    """Yields the entire payload in a single chunk."""

    def __init__(self, data: bytes) -> None:
        self.data = data

    async def __aiter__(self) -> Any:
        yield self.data

    async def aclose(self) -> None:
        pass


calls: list[str | None] = []


def handler(request: httpx.Request) -> httpx.Response:
    rng = request.headers.get("Range")
    calls.append(rng)
    if rng is None:
        # First request: no Range, stream breaks mid-way.
        return httpx.Response(
            200,
            headers={
                "content-type": "audio/mpeg",
                "content-length": str(len(DATA)),
            },
            stream=BreakStream(DATA, 100_000),
        )
    # Range request: return the requested slice as 206.
    a, b = (int(x) for x in rng.split("=")[1].split("-"))
    chunk = DATA[a : b + 1]
    return httpx.Response(
        206,
        headers={
            "content-type": "audio/mpeg",
            "content-length": str(len(chunk)),
            "content-range": f"bytes {a}-{b}/{len(DATA)}",
        },
        stream=FullStream(chunk),
    )


@pytest.mark.asyncio
async def test_stream_resume_delivers_all_bytes(caplog: Any) -> None:
    """A broken stream is resumed with Range requests; all bytes arrive."""
    calls.clear()
    api = SubsonicAPI("http://x")
    api._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://x"
    )
    caplog.set_level(logging.DEBUG, logger="subshim.providers.subsonic.api")

    handle = await api.stream("tid")
    out = b""
    async for chunk in handle:
        out += chunk

    assert out == DATA, f"expected {len(DATA)} bytes, got {len(out)}"

    # Initial request has no Range; at least one Range resume follows.
    assert calls[0] is None
    assert any(rng is not None and rng.startswith("bytes=") for rng in calls[1:])

    # The debug event upstream_stream_resume is emitted on resume.
    resume_events = [
        rec for rec in caplog.records if rec.getMessage() == "upstream_stream_resume"
    ]
    assert len(resume_events) >= 1
    for rec in resume_events:
        assert rec.levelno == logging.DEBUG
        assert "offset" in rec.__dict__
        assert "attempt" in rec.__dict__

    # Range requests stay within the response window.
    for rng in calls[1:]:
        assert rng is not None
        start, end = rng.split("=")[1].split("-")
        assert int(start) >= 0
        assert int(end) < len(DATA)


@pytest.mark.asyncio
async def test_stream_resume_respects_client_range_header() -> None:
    """A client Range request is forwarded unchanged (preserved behaviour)."""
    calls.clear()
    api = SubsonicAPI("http://x")
    api._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://x"
    )

    handle = await api.stream("tid", range_header="bytes=0-999")
    out = b""
    async for chunk in handle:
        out += chunk

    # The client's Range header was forwarded to the upstream.
    assert calls[0] == "bytes=0-999"
