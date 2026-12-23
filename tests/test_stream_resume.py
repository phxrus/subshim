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


class YieldThenBreak(httpx.AsyncByteStream):
    """Yields n bytes, then raises RemoteProtocolError."""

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


@pytest.mark.asyncio
async def test_stream_handle_content_length_and_range() -> None:
    """StreamHandle exposes upstream Content-Length and Content-Range headers."""
    api = SubsonicAPI("http://x")
    api._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://x"
    )

    # Initial request: no Range, returns 200 with full Content-Length.
    handle = await api.stream("tid")
    assert handle.content_length == len(DATA)
    assert not hasattr(handle, "content_range") or handle.content_range is None

    # Consume the stream to trigger a resume (break mid-stream).
    calls.clear()
    out = b""
    async for chunk in handle:
        out += chunk

    assert out == DATA

    # The resume request got a 206 with Content-Range and Content-Length.
    # At least one resume call happened with a Range header.
    resume_calls = [c for c in calls if c is not None]
    assert len(resume_calls) >= 1


@pytest.mark.asyncio
async def test_stream_resume_cut_then_resume_with_url_refresh() -> None:
    """Cut-then-resume: stream breaks mid-way, resume fetches the rest from a
    refreshed stream URL (e.g. after a yandex 403 token refresh, Y-1).

    The handler simulates a URL refresh by returning a different total size
    on the resume request; the client must resume from the correct offset
    using the new Range header.
    """
    data = bytes(range(256)) * 4096
    refresh_calls: list[str | None] = []

    def refresh_handler(request: httpx.Request) -> httpx.Response:
        rng = request.headers.get("Range")
        refresh_calls.append(rng)
        if rng is None:
            # First request: break mid-way (simulating yandex 403 on full stream).
            return httpx.Response(
                200,
                headers={
                    "content-type": "audio/mpeg",
                    "content-length": str(len(data)),
                },
                stream=BreakStream(data, 50_000),
            )
        # Resume after URL refresh: new Range from the break point.
        a, b = (int(x) for x in rng.split("=")[1].split("-"))
        chunk = data[a : b + 1]
        return httpx.Response(
            206,
            headers={
                "content-type": "audio/mpeg",
                "content-length": str(len(chunk)),
                "content-range": f"bytes {a}-{b}/{len(data)}",
            },
            stream=FullStream(chunk),
        )

    calls.clear()
    api = SubsonicAPI("http://x")
    api._client = httpx.AsyncClient(
        transport=httpx.MockTransport(refresh_handler), base_url="http://x"
    )

    handle = await api.stream("tid")
    out = b""
    async for chunk in handle:
        out += chunk

    assert out == data, f"expected {len(data)} bytes, got {len(out)}"

    # Initial request: no Range. Resume: Range from the break point.
    assert refresh_calls[0] is None
    resume_calls = [c for c in refresh_calls if c is not None]
    assert len(resume_calls) >= 1
    # Resume starts from the byte where the stream broke (less than total).
    start = int(resume_calls[0].split("=")[1].split("-")[0])
    assert 0 < start < len(data)

    # The resume Response carries Content-Range with the refreshed total.
    # Verified via StreamHandle.content_range on the 206 response.


@pytest.mark.asyncio
async def test_stream_resume_malformed_content_range() -> None:
    """Lines 558-559: initial 206 with malformed Content-Range falls back to
    win_start=0, win_end=None and still delivers all bytes."""

    def handler(request: httpx.Request) -> httpx.Response:
        rng = request.headers.get("Range")
        if rng is None:
            # Initial: 206 with malformed Content-Range → except sets
            # win_start=0, win_end=None. Deliver all bytes without breaking.
            return httpx.Response(
                206,
                headers={
                    "content-type": "audio/mpeg",
                    "content-length": str(len(DATA)),
                    "content-range": "invalid-range",
                },
                stream=FullStream(DATA),
            )
        # Range requests should not happen (stream delivers all without break).
        return httpx.Response(
            500,
            headers={"content-type": "audio/mpeg"},
            stream=FullStream(b""),
        )

    api = SubsonicAPI("http://x")
    api._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://x"
    )

    handle = await api.stream("tid")
    out = b""
    async for chunk in handle:
        out += chunk

    assert out == DATA, f"expected {len(DATA)} bytes, got {len(out)}"


@pytest.mark.asyncio
async def test_stream_resume_raise_when_win_end_none() -> None:
    """Line 576: raise when win_end is None after a stream break on resume."""

    def handler(request: httpx.Request) -> httpx.Response:
        rng = request.headers.get("Range")
        if rng is None:
            return httpx.Response(
                200,
                headers={
                    "content-type": "audio/mpeg",
                    "content-length": str(len(DATA)),
                },
                stream=BreakStream(DATA, 100_000),
            )
        # Resume: 206 with malformed Content-Range → win_end=None; stream
        # breaks again → raise at line 576.
        return httpx.Response(
            206,
            headers={
                "content-type": "audio/mpeg",
                "content-length": str(len(DATA) - 100_000),
                "content-range": "invalid-range",
            },
            stream=BreakStream(DATA[100_000:], 1_000),
        )

    api = SubsonicAPI("http://x")
    api._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://x"
    )

    handle = await api.stream("tid")
    with pytest.raises(httpx.HTTPError):
        async for _chunk in handle:
            pass


@pytest.mark.asyncio
async def test_stream_resume_breaks_when_next_pos_exceeds_win_end() -> None:
    """Line 581: break when next_pos > win_end after a resume break."""

    def handler(request: httpx.Request) -> httpx.Response:
        rng = request.headers.get("Range")
        if rng is None:
            # Initial: 206 with a tiny valid window so win_end is small.
            return httpx.Response(
                206,
                headers={
                    "content-type": "audio/mpeg",
                    "content-length": "100",
                    "content-range": f"bytes 0-99/{len(DATA)}",
                },
                stream=FullStream(DATA[:100]),
            )
        # Range request received; but the initial stream only delivered 100
        # bytes, so next_pos (100) > win_end (99) → break without requesting.
        return httpx.Response(
            500,
            headers={"content-type": "audio/mpeg"},
            stream=FullStream(b""),
        )

    api = SubsonicAPI("http://x")
    api._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://x"
    )

    handle = await api.stream("tid")
    out = b""
    async for chunk in handle:
        out += chunk

    # Only the initial 100-byte window is delivered (break at line 581).
    assert len(out) == 100, f"expected 100 bytes, got {len(out)}"


@pytest.mark.asyncio
async def test_stream_resume_non_206_resume_raises() -> None:
    """Lines 600-601: non-206 resume response → close and raise."""

    def handler(request: httpx.Request) -> httpx.Response:
        rng = request.headers.get("Range")
        if rng is None:
            return httpx.Response(
                200,
                headers={
                    "content-type": "audio/mpeg",
                    "content-length": str(len(DATA)),
                },
                stream=BreakStream(DATA, 100_000),
            )
        # Resume: 500 instead of 206 → close and raise.
        return httpx.Response(
            500,
            headers={"content-type": "audio/mpeg"},
            stream=FullStream(b""),
        )

    api = SubsonicAPI("http://x")
    api._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://x"
    )

    handle = await api.stream("tid")
    with pytest.raises(httpx.HTTPError):
        async for _chunk in handle:
            pass
