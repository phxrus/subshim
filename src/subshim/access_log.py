"""Persistent JSONL access log sink (ADR-0037).

The sink is opt-in via ``logging.access_log.enabled``. It records one JSON
object per completed HTTP request to daily UTC files, with query parameters
and URL credentials sanitized by the existing logging scrubber. All file I/O
runs in a background writer task offloaded with ``asyncio.to_thread``; the
request path only enqueues to a bounded queue and never fails a request.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import math
import os
import re
import threading
import time
import urllib.parse
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, BinaryIO

import structlog

from subshim.logging_setup import _is_secret_key, redact_text

logger = structlog.get_logger()

_MASK = "***"
_ACCESS_FILE_RE = re.compile(r"^requests-(\d{4})-(\d{2})-(\d{2})\.jsonl$")


def utc_now() -> dt.datetime:
    """Return the current timezone-aware UTC time."""
    return dt.datetime.now(dt.UTC)


def _as_utc(value: dt.datetime) -> dt.datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=dt.UTC)
    return value.astimezone(dt.UTC)


def format_timestamp(value: dt.datetime | None = None) -> str:
    """Format a UTC timestamp as ``YYYY-MM-DDTHH:MM:SS.mmmZ``."""
    timestamp = _as_utc(value if value is not None else utc_now())
    milliseconds = timestamp.microsecond // 1000
    return f"{timestamp.strftime('%Y-%m-%dT%H:%M:%S')}.{milliseconds:03d}Z"


def is_secret_key(key: str) -> bool:
    """Apply the logging scrubber's credential-name rules to a key."""
    return _is_secret_key(key)


def sanitize_text(value: str) -> str:
    """Scrub credentials and configured secret values from a log string."""
    return redact_text(str(value))


def sanitize_params(query_string: bytes | str) -> dict[str, str | list[str]]:
    """Parse and sanitize decoded query parameters, preserving repeats."""
    if isinstance(query_string, bytes):
        raw_query = query_string.decode("utf-8", errors="replace")
    else:
        raw_query = str(query_string)
    if not raw_query:
        return {}
    pairs = urllib.parse.parse_qsl(
        raw_query,
        keep_blank_values=True,
        strict_parsing=False,
        encoding="utf-8",
        errors="replace",
    )
    grouped: dict[str, list[str]] = {}
    for name, value in pairs:
        sanitized = _MASK if is_secret_key(name) else sanitize_text(value)
        grouped.setdefault(name, []).append(sanitized)
    params: dict[str, str | list[str]] = {}
    for name, values in grouped.items():
        params[name] = values[0] if len(values) == 1 else values
    return params


def _client_ip(scope: Mapping[str, Any]) -> str:
    client = scope.get("client")
    if isinstance(client, (tuple, list)) and client:
        host = client[0]
        if host:
            return sanitize_text(str(host))
    return ""


def _header_value(scope: Mapping[str, Any], header_name: bytes) -> str:
    headers = scope.get("headers")
    if not isinstance(headers, (list, tuple)):
        return ""
    for header in headers:
        if not isinstance(header, (list, tuple)) or len(header) != 2:
            continue
        raw_name, raw_value = header
        name = (
            raw_name
            if isinstance(raw_name, bytes)
            else str(raw_name).encode("utf-8", errors="replace")
        )
        if name.lower() != header_name:
            continue
        if isinstance(raw_value, bytes):
            return sanitize_text(raw_value.decode("latin-1"))
        return sanitize_text(str(raw_value))
    return ""


def build_access_record(
    scope: Mapping[str, Any],
    *,
    status: int,
    duration_ms: float,
    response_size: int,
    timestamp: dt.datetime | None = None,
) -> dict[str, Any]:
    """Build one sanitized access-log record from an HTTP ASGI scope."""
    timestamp_text = format_timestamp(timestamp)
    raw_query = scope.get("query_string", b"")
    query: bytes | str
    if isinstance(raw_query, bytes):
        query = raw_query
    elif isinstance(raw_query, str):
        query = raw_query
    else:
        query = b""

    duration = float(duration_ms)
    if not math.isfinite(duration) or duration < 0:
        duration = 0.0
    duration = round(duration, 3)
    size = int(response_size)
    if size < 0:
        size = 0

    return {
        "timestamp": timestamp_text,
        "client": _client_ip(scope),
        "method": sanitize_text(str(scope.get("method", ""))),
        "path": sanitize_text(str(scope.get("path", ""))),
        "params": sanitize_params(query),
        "status": int(status),
        "duration_ms": duration,
        "response_size": size,
        "user_agent": _header_value(scope, b"user-agent"),
    }


class AccessLogSink:
    """Background JSONL writer with daily rotation and retention cleanup."""

    def __init__(
        self,
        directory: Path | str,
        *,
        retention_days: int = 14,
        queue_maxsize: int = 1024,
        clock: Callable[[], dt.datetime] | None = None,
        warning_interval_seconds: float = 60.0,
    ) -> None:
        self.directory = Path(directory)
        self.retention_days = retention_days
        self.queue_maxsize = queue_maxsize
        self._clock = clock
        self._warning_interval_seconds = warning_interval_seconds
        self._queue: asyncio.Queue[dict[str, Any] | None] | None = None
        self._task: asyncio.Task[None] | None = None
        self._closing = False
        self._open_date: dt.date | None = None
        self._handle: BinaryIO | None = None
        self._last_cleanup_date: dt.date | None = None
        self._io_lock = threading.Lock()
        self._warning_lock = threading.Lock()
        self._last_warning_at: dict[str, float] = {}

    def _current_time(self) -> dt.datetime:
        if self._clock is not None:
            return self._clock()
        return utc_now()

    def _warn(self, event: str, exc: BaseException | None) -> None:
        now = time.monotonic()
        with self._warning_lock:
            last = self._last_warning_at.get(event)
            if last is not None and now - last < self._warning_interval_seconds:
                return
            self._last_warning_at[event] = now
        if exc is None:
            logger.warning(event)
        else:
            logger.warning(
                event,
                error=str(exc) or type(exc).__name__,
                error_type=type(exc).__name__,
            )

    async def start(self) -> None:
        """Create the directory, clean old files and start the writer task."""
        if self._task is not None:
            return
        self._closing = False
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(
            maxsize=self.queue_maxsize
        )
        self._queue = queue
        try:
            await asyncio.to_thread(self._startup_sync)
        except Exception as exc:
            self._warn("access_log_startup_failed", exc)
        self._task = asyncio.create_task(self._run(queue), name="access-log-writer")

    def _startup_sync(self) -> None:
        with self._io_lock:
            self.directory.mkdir(parents=True, exist_ok=True)
            today = _as_utc(self._current_time()).date()
            self._enforce_retention_locked(today)
            self._last_cleanup_date = today

    def enqueue(self, record: Mapping[str, Any]) -> bool:
        """Non-blocking enqueue; never raises and drops when full or stopped."""
        queue = self._queue
        if queue is None or self._closing:
            return False
        try:
            queue.put_nowait(dict(record))
        except asyncio.QueueFull:
            self._warn("access_log_queue_full", None)
            return False
        except Exception as exc:
            self._warn("access_log_enqueue_failed", exc)
            return False
        return True

    def log_request(
        self,
        scope: Mapping[str, Any],
        *,
        status: int,
        duration_ms: float,
        response_size: int,
    ) -> None:
        """Build and enqueue one record safely; never raises."""
        try:
            record = build_access_record(
                scope,
                status=status,
                duration_ms=duration_ms,
                response_size=response_size,
                timestamp=self._current_time(),
            )
        except Exception as exc:
            self._warn("access_log_record_failed", exc)
            return
        self.enqueue(record)

    async def _run(self, queue: asyncio.Queue[dict[str, Any] | None]) -> None:
        try:
            while True:
                item = await queue.get()
                try:
                    if item is None:
                        return
                    try:
                        await asyncio.to_thread(self._write_record_sync, item)
                    except Exception as exc:
                        self._warn("access_log_write_failed", exc)
                finally:
                    queue.task_done()
        finally:
            await self._close_handle_async()

    async def stop(self) -> None:
        """Flush queued records and close the writer and file handle."""
        task = self._task
        queue = self._queue
        self._closing = True
        try:
            if task is None or queue is None:
                return
            if not task.done():
                try:
                    await queue.put(None)
                except asyncio.CancelledError:
                    task.cancel()
                    raise
            try:
                await task
            except asyncio.CancelledError:
                task.cancel()
                raise
        finally:
            self._closing = False
            if self._task is task:
                self._task = None
                self._queue = None
            if task is None:
                await self._close_handle_async()

    async def _close_handle_async(self) -> None:
        try:
            await asyncio.to_thread(self._close_handle_sync)
        except Exception as exc:
            self._warn("access_log_close_failed", exc)

    def _close_handle_sync(self) -> None:
        with self._io_lock:
            self._close_handle_locked()

    def _close_handle_locked(self) -> None:
        handle = self._handle
        self._handle = None
        self._open_date = None
        if handle is None:
            return
        try:
            handle.close()
        except OSError as exc:
            self._warn("access_log_close_failed", exc)

    def _write_record_sync(self, record: dict[str, Any]) -> None:
        timestamp = record.get("timestamp")
        if not isinstance(timestamp, str) or len(timestamp) < 10:
            raise ValueError("access log record has invalid timestamp")
        record_date = dt.date.fromisoformat(timestamp[:10])
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        payload = line.encode("utf-8")
        with self._io_lock:
            try:
                if self._handle is None or self._open_date != record_date:
                    self._close_handle_locked()
                    self.directory.mkdir(parents=True, exist_ok=True)
                    path = self.directory / f"requests-{record_date.isoformat()}.jsonl"
                    self._handle = path.open("ab")
                    self._open_date = record_date
                    if self._last_cleanup_date != record_date:
                        self._enforce_retention_locked(record_date)
                        self._last_cleanup_date = record_date
                handle = self._handle
                if handle is None:
                    raise RuntimeError("access log file handle is not open")
                handle.write(payload)
                handle.flush()
            except Exception:
                self._close_handle_locked()
                raise

    def _enforce_retention_locked(self, today: dt.date) -> None:
        try:
            entries = list(os.scandir(self.directory))
        except OSError as exc:
            self._warn("access_log_cleanup_failed", exc)
            return
        for entry in entries:
            match = _ACCESS_FILE_RE.fullmatch(entry.name)
            if match is None:
                continue
            try:
                file_date = dt.date(
                    int(match.group(1)),
                    int(match.group(2)),
                    int(match.group(3)),
                )
            except ValueError:
                continue
            if (today - file_date).days < self.retention_days:
                continue
            try:
                if entry.is_symlink():
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                os.unlink(entry.path)
            except OSError as exc:
                self._warn("access_log_cleanup_failed", exc)
