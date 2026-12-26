"""Application metrics registry and facade (ADR-0030, B9a).

The registry is owned by Subshim rather than ``prometheus_client.REGISTRY``
so tests and multiple application instances get isolated state.  Exposition
keeps the default Python/process/GC collectors so existing dashboards and
scrapes continue to work, while application instrumentation goes through the
single :class:`Metrics` facade.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    GCCollector,
    Histogram,
    PlatformCollector,
    ProcessCollector,
    generate_latest,
)

from subshim.core.metadata_allowlist import SINGLEFLIGHT_OPERATIONS

logger = logging.getLogger("subshim.core.metrics")

METRICS_CONTENT_TYPE = CONTENT_TYPE_LATEST

# Closed enumerations from ADR-0030 and the B9a provider call sites.  Unknown
# values are mapped to a safe fixed label instead of creating new time series.
PROVIDER_OPERATIONS: frozenset[str] = frozenset(
    SINGLEFLIGHT_OPERATIONS
    | {
        "create_playlist",
        "delete_playlist",
        "get_cover",
        "open_stream",
        "scrobble",
        "set_rating",
        "star",
        "star_album",
        "star_artist",
        "unstar",
        "unstar_album",
        "unstar_artist",
        "update_playlist",
    }
)
PROVIDER_OUTCOMES: frozenset[str] = frozenset(
    {"success", "error", "timeout", "circuit_open", "cancelled"}
)
DOWNLOAD_RESULTS: frozenset[str] = frozenset(
    {"promoted", "failed", "refused_space", "validation_failed", "cancelled"}
)
DOWNLOAD_FAILURE_REASONS: frozenset[str] = frozenset(
    {
        "insufficient_space",
        "validation_empty",
        "validation_content_length_mismatch",
        "cancelled",
        "circuit_open",
        "timeout",
        "upstream_error",
        "io",
        "other",
    }
)
SWEEP_KINDS: frozenset[str] = frozenset({".part", ".tagging"})
HTTP_METHODS: frozenset[str] = frozenset(
    {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
)

HTTP_DURATION_BUCKETS = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
    30.0,
)
PROVIDER_DURATION_BUCKETS = (
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
    30.0,
    60.0,
)


def _normalize_provider(value: object) -> str:
    if isinstance(value, str):
        cleaned = value.strip()
        if cleaned:
            return cleaned
    return "unknown"


def _normalize_operation(value: object) -> str:
    if isinstance(value, str) and value in PROVIDER_OPERATIONS:
        return value
    return "other"


def _normalize_outcome(value: object) -> str:
    if isinstance(value, str) and value in PROVIDER_OUTCOMES:
        return value
    return "error"


def _normalize_method(value: object) -> str:
    if isinstance(value, str):
        method = value.upper()
        if method in HTTP_METHODS:
            return method
    return "OTHER"


def _normalize_route(value: object) -> str:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return "unmatched"


def _normalize_status(value: object) -> str:
    if isinstance(value, bool):
        return "other"
    if isinstance(value, int):
        code = value
    elif isinstance(value, str):
        try:
            code = int(value.strip())
        except ValueError:
            return "other"
    else:
        return "other"
    if 100 <= code <= 599:
        return str(code)
    return "other"


def _normalize_download_result(value: object) -> str:
    if isinstance(value, str) and value in DOWNLOAD_RESULTS:
        return value
    return "failed"


def _normalize_failure_reason(value: object) -> str:
    if isinstance(value, str) and value in DOWNLOAD_FAILURE_REASONS:
        return value
    return "other"


def _normalize_sweep_kind(value: object) -> str:
    if isinstance(value, str) and value in SWEEP_KINDS:
        return value
    return ".part"


class Metrics:
    """Prometheus registry plus a no-op facade when metrics are disabled."""

    def __init__(self, *, enabled: bool = True) -> None:
        self.enabled = enabled
        self.registry: CollectorRegistry | None = None
        self.http_requests: Counter | None = None
        self.http_request_duration: Histogram | None = None
        self.provider_requests: Counter | None = None
        self.provider_request_duration: Histogram | None = None
        self.downloads: Counter | None = None
        self.download_failures: Counter | None = None
        self.downloaded_bytes: Counter | None = None
        self.downloads_active: Gauge | None = None
        self.downloads_swept: Counter | None = None
        if not enabled:
            return
        try:
            self._register()
        except Exception:  # pragma: no cover - defensive registration guard
            logger.warning("metrics_registration_failed", exc_info=True)

    def _register(self) -> None:
        registry = CollectorRegistry()
        GCCollector(registry=registry)
        PlatformCollector(registry=registry)
        ProcessCollector(registry=registry)
        self.http_requests = Counter(
            "subshim_http_requests_total",
            "HTTP responses by method, matched route and status code.",
            ["method", "route", "status"],
            registry=registry,
        )
        self.http_request_duration = Histogram(
            "subshim_http_request_duration_seconds",
            "HTTP request duration in seconds.",
            ["method", "route"],
            buckets=HTTP_DURATION_BUCKETS,
            registry=registry,
        )
        self.provider_requests = Counter(
            "subshim_provider_requests_total",
            "Upstream provider calls by provider, operation and outcome.",
            ["provider", "operation", "outcome"],
            registry=registry,
        )
        self.provider_request_duration = Histogram(
            "subshim_provider_request_duration_seconds",
            "Upstream provider call duration in seconds.",
            ["provider", "operation"],
            buckets=PROVIDER_DURATION_BUCKETS,
            registry=registry,
        )
        self.downloads = Counter(
            "subshim_downloads_total",
            "Download terminal outcomes.",
            ["result"],
            registry=registry,
        )
        self.download_failures = Counter(
            "subshim_download_failures_total",
            "Download failures by bounded reason.",
            ["reason"],
            registry=registry,
        )
        self.downloaded_bytes = Counter(
            "subshim_downloaded_bytes_total",
            "Actual downloaded bytes by bounded result.",
            ["result"],
            registry=registry,
        )
        self.downloads_active = Gauge(
            "subshim_downloads_active",
            "Downloads currently in progress.",
            registry=registry,
        )
        self.downloads_swept = Counter(
            "subshim_downloads_swept_total",
            "Orphan temp files swept by kind.",
            ["kind"],
            registry=registry,
        )
        self.registry = registry

    def _safe(self, action: Callable[[], None]) -> None:
        if not self.enabled:
            return
        try:
            action()
        except Exception:
            logger.warning("metrics_update_failed", exc_info=True)

    def observe_http_request(
        self,
        *,
        method: object,
        route: object,
        status: object,
        duration_seconds: float,
    ) -> None:
        """Record one HTTP response and its duration."""
        if not self.enabled or self.http_requests is None:
            return
        method_label = _normalize_method(method)
        route_label = _normalize_route(route)
        status_label = _normalize_status(status)
        duration = max(0.0, float(duration_seconds))

        def update() -> None:
            self.http_requests.labels(  # type: ignore[union-attr]
                method=method_label,
                route=route_label,
                status=status_label,
            ).inc()
            if self.http_request_duration is not None:
                self.http_request_duration.labels(
                    method=method_label,
                    route=route_label,
                ).observe(duration)

        self._safe(update)

    def observe_provider_request(
        self,
        *,
        provider: object,
        operation: object,
        outcome: object,
        duration_seconds: float,
    ) -> None:
        """Record one upstream provider call."""
        if not self.enabled or self.provider_requests is None:
            return
        provider_label = _normalize_provider(provider)
        operation_label = _normalize_operation(operation)
        outcome_label = _normalize_outcome(outcome)
        duration = max(0.0, float(duration_seconds))

        def update() -> None:
            self.provider_requests.labels(  # type: ignore[union-attr]
                provider=provider_label,
                operation=operation_label,
                outcome=outcome_label,
            ).inc()
            if self.provider_request_duration is not None:
                self.provider_request_duration.labels(
                    provider=provider_label,
                    operation=operation_label,
                ).observe(duration)

        self._safe(update)

    def download_started(self) -> None:
        """Mark one download attempt as active."""
        if not self.enabled or self.downloads_active is None:
            return
        self._safe(self.downloads_active.inc)

    def download_finished(
        self,
        *,
        result: object,
        bytes_downloaded: int = 0,
        failure_reason: object | None = None,
    ) -> None:
        """Record one terminal download outcome and release the active gauge."""
        if not self.enabled:
            return
        result_label = _normalize_download_result(result)
        bytes_count = max(0, int(bytes_downloaded))
        reason_label = (
            _normalize_failure_reason(failure_reason)
            if failure_reason is not None
            else None
        )

        def update() -> None:
            if self.downloads_active is not None:
                self.downloads_active.dec()
            if self.downloads is not None:
                self.downloads.labels(result=result_label).inc()
            if self.downloaded_bytes is not None and bytes_count > 0:
                self.downloaded_bytes.labels(result=result_label).inc(bytes_count)
            if self.download_failures is not None and reason_label is not None:
                self.download_failures.labels(reason=reason_label).inc()

        self._safe(update)

    def download_swept(self, kind: object) -> None:
        """Record one successfully removed orphan temp file."""
        if not self.enabled or self.downloads_swept is None:
            return
        kind_label = _normalize_sweep_kind(kind)
        self._safe(lambda: self.downloads_swept.labels(kind=kind_label).inc())  # type: ignore[union-attr]

    def render(self) -> bytes:
        """Return the Prometheus text exposition for this instance."""
        if not self.enabled or self.registry is None:
            return b""
        try:
            return generate_latest(self.registry)
        except Exception:
            logger.warning("metrics_render_failed", exc_info=True)
            return b""


_metrics: Metrics | None = None
_active_metrics: ContextVar[Metrics | None] = ContextVar(
    "subshim_active_metrics", default=None
)
_metrics_lock = threading.Lock()


def get_metrics() -> Metrics:
    """Return the process-wide metrics facade, creating an enabled one lazily."""
    active = _active_metrics.get()
    if active is not None:
        return active
    global _metrics
    if _metrics is not None:
        return _metrics
    with _metrics_lock:
        if _metrics is None:
            enabled = True
            try:
                from subshim.core.config import get_settings

                enabled = bool(get_settings().observability.metrics_enabled)
            except Exception:
                enabled = True
            _metrics = Metrics(enabled=enabled)
    return _metrics


@contextmanager
def use_metrics(metrics: Metrics) -> Iterator[None]:
    """Bind ``metrics`` to the current execution context (request/app scope)."""
    token = _active_metrics.set(metrics)
    try:
        yield
    finally:
        _active_metrics.reset(token)


def configure_metrics(*, enabled: bool) -> Metrics:
    """Install a fresh metrics facade for a new application instance."""
    global _metrics
    with _metrics_lock:
        _metrics = Metrics(enabled=enabled)
        return _metrics


def reset_metrics() -> None:
    """Drop the process-wide facade so the next use starts fresh."""
    global _metrics
    with _metrics_lock:
        _metrics = None


__all__ = [
    "DOWNLOAD_FAILURE_REASONS",
    "DOWNLOAD_RESULTS",
    "HTTP_DURATION_BUCKETS",
    "HTTP_METHODS",
    "METRICS_CONTENT_TYPE",
    "PROVIDER_DURATION_BUCKETS",
    "PROVIDER_OPERATIONS",
    "PROVIDER_OUTCOMES",
    "SWEEP_KINDS",
    "Metrics",
    "configure_metrics",
    "get_metrics",
    "reset_metrics",
    "use_metrics",
]
