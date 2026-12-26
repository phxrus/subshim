"""Per-upstream circuit breaker for provider and relay calls (ADR-0029).

State is in-memory and keyed by ``(provider_id, upstream_host)``.  The host is
derived only from configured provider/relay URLs, never from redirects or
per-request values.  The breaker is intentionally independent of the provider
API: provider methods keep their frozen signatures and callers wrap upstream
calls through :func:`call_provider`.
"""

from __future__ import annotations

import asyncio
import errno
import inspect
import logging
import socket
import threading
import time
from collections.abc import Callable
from enum import Enum
from typing import Any
from urllib.parse import urlsplit

from subshim.core.config import get_settings
from subshim.core.metrics import get_metrics

logger = logging.getLogger("subshim.core.circuit_breaker")

DEFAULT_FAILURE_THRESHOLD = 5
DEFAULT_COOLDOWN_SECONDS = 30.0
DEFAULT_OPEN_MESSAGE = "Upstream temporarily unavailable"
DEFAULT_RELAY_OPEN_MESSAGE = "Upstream service unavailable"


class CircuitState(str, Enum):  # noqa: UP042 - keeps stable string values
    """Breaker states from ADR-0029."""

    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class Outcome(str, Enum):  # noqa: UP042 - keeps stable string values
    """Outcome of one counted operation."""

    COUNTED_FAILURE = "counted_failure"
    COUNTED_SUCCESS = "counted_success"
    NEUTRAL = "neutral"
    FAILURE = "counted_failure"
    SUCCESS = "counted_success"


class CircuitOpenError(Exception):
    """Fail-fast error raised when the breaker refuses admission.

    Carries the generic upstream-failure Subsonic envelope fields so existing
    API error handlers preserve HTTP 200 and code 0 without a new error type.
    """

    def __init__(
        self,
        message: str = DEFAULT_OPEN_MESSAGE,
        *,
        provider: str = "",
        host: str = "",
    ) -> None:
        self.code = 0
        self.message = message
        self.provider = provider
        self.host = host
        super().__init__(message)


def normalize_upstream_host(url: str | None) -> str:
    """Normalize the upstream host part of a configured URL.

    Rules (ADR-0029 §4): lowercase hostname, strip trailing dots, bracket IPv6,
    omit the scheme default port (http 80 / https 443), and retain non-default
    ports.  Non-HTTP(S) values (for example local filesystem provider paths)
    return ``""`` and therefore use an empty-host breaker that never opens.
    """
    if not url or not isinstance(url, str):
        return ""
    raw = url.strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
    except ValueError:
        return ""
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"}:
        return ""
    hostname = parts.hostname
    if not hostname:
        return ""
    host = hostname.lower().rstrip(".")
    if not host:
        return ""
    try:
        port = parts.port
    except ValueError:
        return ""
    host_part = f"[{host}]" if ":" in host else host
    default_port = 80 if scheme == "http" else 443
    if port is not None and port != default_port:
        return f"{host_part}:{port}"
    return host_part


def canonical_upstream_provider_id(upstream_type: str) -> str:
    """Map a configured upstream type to the provider id used for breaker keys.

    The built-in Subsonic provider's configured ``type`` is historically
    ``subsonic`` while its entry point (and provider id) is
    ``subsonic_upstream``.  Relay and gateway-auth calls share the configured
    upstream provider's breaker key.
    """
    if upstream_type in {"subsonic", "subsonic_upstream"}:
        return "subsonic_upstream"
    return upstream_type


_NETWORK_TRANSPORT_NAMES = frozenset(
    {
        "TransportError",
        "TimeoutException",
        "ConnectError",
        "ConnectTimeout",
        "ReadError",
        "ReadTimeout",
        "WriteError",
        "WriteTimeout",
        "PoolTimeout",
        "NetworkError",
        "RemoteProtocolError",
        "LocalProtocolError",
        "ProxyError",
        "UnsupportedProtocol",
        "ProtocolError",
    }
)

_LOCAL_OS_ERRNOS = frozenset(
    {
        errno.ENOSPC,
        errno.EDQUOT,
        errno.EACCES,
        errno.EPERM,
        errno.EROFS,
        errno.ENOENT,
        errno.EEXIST,
        errno.ENOTDIR,
        errno.EISDIR,
        errno.EIO,
    }
)


def _status_from_exception(exc: BaseException) -> int | None:
    """Extract an upstream HTTP status from known exception shapes."""
    http_status = getattr(exc, "http_status", None)
    if isinstance(http_status, int) and not isinstance(http_status, bool):
        return http_status
    response = getattr(exc, "response", None)
    response_status = getattr(response, "status_code", None)
    if isinstance(response_status, int) and not isinstance(response_status, bool):
        return response_status
    status_code = getattr(exc, "status_code", None)
    if isinstance(status_code, int) and not isinstance(status_code, bool):
        return status_code
    return None


def classify_http_status(status_code: int) -> Outcome:
    """Classify an upstream HTTP status observed at response headers."""
    if status_code >= 500:
        return Outcome.COUNTED_FAILURE
    return Outcome.COUNTED_SUCCESS


def classify_exception(exc: BaseException) -> Outcome:
    """Classify an exception raised by an upstream provider call.

    Headers/status established before a later error wins (4xx is success,
    5xx failure).  Transport/timeout errors before headers are counted
    failures; client cancellation and local/validation errors are neutral.
    """
    if isinstance(exc, (asyncio.CancelledError, CircuitOpenError)):
        return Outcome.NEUTRAL
    status = _status_from_exception(exc)
    if status is not None and 100 <= status <= 599:
        return classify_http_status(status)
    if isinstance(exc, (TimeoutError, ConnectionError, socket.gaierror)):
        return Outcome.COUNTED_FAILURE
    names = {cls.__name__ for cls in type(exc).__mro__}
    if names & _NETWORK_TRANSPORT_NAMES:
        if isinstance(exc, FileNotFoundError):
            return Outcome.NEUTRAL
        return Outcome.COUNTED_FAILURE
    if isinstance(exc, OSError):
        if getattr(exc, "errno", None) in _LOCAL_OS_ERRNOS:
            return Outcome.NEUTRAL
        if isinstance(
            exc,
            (
                PermissionError,
                FileNotFoundError,
                IsADirectoryError,
                NotADirectoryError,
                BlockingIOError,
            ),
        ):
            return Outcome.NEUTRAL
        # Remaining bare OSErrors usually represent socket/transport failures.
        return Outcome.COUNTED_FAILURE
    return Outcome.NEUTRAL


def _normalize_outcome(outcome: Outcome | str) -> Outcome:
    if isinstance(outcome, Outcome):
        return outcome
    value = str(outcome).lower()
    if value in {"failure", "failed", "counted_failure"}:
        return Outcome.COUNTED_FAILURE
    if value in {"success", "ok", "counted_success"}:
        return Outcome.COUNTED_SUCCESS
    return Outcome.NEUTRAL


class CircuitLease:
    """One admission ticket; its outcome is recorded at most once."""

    __slots__ = ("provider", "host", "epoch", "is_probe", "recorded")

    def __init__(
        self,
        *,
        provider: str,
        host: str,
        epoch: int,
        is_probe: bool,
    ) -> None:
        self.provider = provider
        self.host = host
        self.epoch = epoch
        self.is_probe = is_probe
        self.recorded = False


TransitionEvent = dict[str, str]
LogEvent = dict[str, object]
Hook = Callable[..., object]


def _invoke_hook(hook: Hook | None, event: TransitionEvent) -> None:
    if hook is None:
        return
    try:
        try:
            signature = inspect.signature(hook)
        except (TypeError, ValueError):
            hook(event)
            return
        params = list(signature.parameters.values())
        accepts_var_kw = any(
            param.kind is inspect.Parameter.VAR_KEYWORD for param in params
        )
        if accepts_var_kw or all(name in signature.parameters for name in event):
            hook(**event)
            return
        positional = [
            param
            for param in params
            if param.kind
            in {
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
            }
        ]
        if len(positional) >= 4 and "from" in event and "to" in event:
            hook(
                event["from"],
                event["to"],
                event["provider"],
                event["host"],
            )
            return
        hook(event)
    except Exception:
        logger.exception("circuit_breaker_hook_failed")


def _emit_transition_log(log_event: LogEvent) -> None:
    event = str(log_event["event"])
    fields = {key: value for key, value in log_event.items() if key != "event"}
    if event == "circuit_open":
        logger.warning(event, extra=fields)
    else:
        logger.info(event, extra=fields)


def _log_fields(
    *,
    provider: str,
    host: str,
    failure_count: int,
    cooldown_seconds: float,
    retry_after_seconds: float,
) -> dict[str, object]:
    return {
        "provider": provider,
        "host": host,
        "failure_count": failure_count,
        "cooldown_seconds": cooldown_seconds,
        "retry_after_seconds": retry_after_seconds,
    }


class CircuitBreaker:
    """State machine for one ``(provider, host)`` key."""

    def __init__(
        self,
        *,
        provider: str,
        host: str,
        failure_threshold: int,
        cooldown_seconds: float,
        clock: Callable[[], float],
    ) -> None:
        self.provider = provider
        self.host = host
        self.failure_threshold = failure_threshold
        self.cooldown_seconds = cooldown_seconds
        self._clock = clock
        self._lock = threading.RLock()
        self.state = CircuitState.CLOSED
        self.failure_count = 0
        self.fast_fail_count = 0
        self.epoch = 0
        self.opened_at = 0.0
        self.probe_in_flight = False
        self.last_transition: TransitionEvent | None = None

    def _now(self) -> float:
        return float(self._clock())

    def _transition(self, new_state: CircuitState) -> TransitionEvent:
        old = self.state
        self.state = new_state
        self.epoch += 1
        event: TransitionEvent = {
            "from": old.value,
            "to": new_state.value,
            "provider": self.provider,
            "host": self.host,
        }
        self.last_transition = event
        return event

    def _open_log(self, failure_count: int) -> LogEvent:
        fields = _log_fields(
            provider=self.provider,
            host=self.host,
            failure_count=failure_count,
            cooldown_seconds=self.cooldown_seconds,
            retry_after_seconds=self.cooldown_seconds,
        )
        return {"event": "circuit_open", **fields}

    def _recovered_log(self) -> LogEvent:
        fields = _log_fields(
            provider=self.provider,
            host=self.host,
            failure_count=0,
            cooldown_seconds=self.cooldown_seconds,
            retry_after_seconds=0.0,
        )
        return {"event": "circuit_recovered", **fields}

    def admit(self) -> tuple[CircuitLease, TransitionEvent | None]:
        """Admit one call or raise :class:`CircuitOpenError` immediately."""
        with self._lock:
            now = self._now()
            if self.state is CircuitState.OPEN:
                if now - self.opened_at >= self.cooldown_seconds:
                    event = self._transition(CircuitState.HALF_OPEN)
                    self.probe_in_flight = True
                    lease = CircuitLease(
                        provider=self.provider,
                        host=self.host,
                        epoch=self.epoch,
                        is_probe=True,
                    )
                    return lease, event
                self.fast_fail_count += 1
                raise CircuitOpenError(
                    DEFAULT_OPEN_MESSAGE,
                    provider=self.provider,
                    host=self.host,
                )
            if self.state is CircuitState.HALF_OPEN:
                if self.probe_in_flight:
                    self.fast_fail_count += 1
                    raise CircuitOpenError(
                        DEFAULT_OPEN_MESSAGE,
                        provider=self.provider,
                        host=self.host,
                    )
                self.probe_in_flight = True
                lease = CircuitLease(
                    provider=self.provider,
                    host=self.host,
                    epoch=self.epoch,
                    is_probe=True,
                )
                return lease, None
            lease = CircuitLease(
                provider=self.provider,
                host=self.host,
                epoch=self.epoch,
                is_probe=False,
            )
            return lease, None

    def record(
        self, lease: CircuitLease, outcome: Outcome
    ) -> tuple[TransitionEvent | None, LogEvent | None]:
        with self._lock:
            if lease.recorded:
                return None, None
            lease.recorded = True
            if lease.epoch != self.epoch:
                # Late completion admitted before a state transition: neutral.
                return None, None
            if outcome is Outcome.NEUTRAL:
                if lease.is_probe and self.state is CircuitState.HALF_OPEN:
                    self.probe_in_flight = False
                return None, None
            if self.state is CircuitState.CLOSED:
                if lease.is_probe:
                    return None, None
                if outcome is Outcome.COUNTED_SUCCESS:
                    self.failure_count = 0
                    return None, None
                self.failure_count += 1
                if self.failure_count < self.failure_threshold:
                    return None, None
                trigger_count = self.failure_count
                self.failure_count = 0
                self.opened_at = self._now()
                event = self._transition(CircuitState.OPEN)
                return event, self._open_log(trigger_count)
            if self.state is CircuitState.HALF_OPEN:
                if not lease.is_probe:
                    return None, None
                self.probe_in_flight = False
                if outcome is Outcome.COUNTED_FAILURE:
                    self.failure_count = 0
                    self.opened_at = self._now()
                    event = self._transition(CircuitState.OPEN)
                    return event, self._open_log(1)
                if outcome is Outcome.COUNTED_SUCCESS:
                    self.failure_count = 0
                    event = self._transition(CircuitState.CLOSED)
                    return event, self._recovered_log()
            return None, None


def _default_config() -> tuple[bool, int, float]:
    try:
        settings = get_settings()
    except RuntimeError:
        return True, DEFAULT_FAILURE_THRESHOLD, DEFAULT_COOLDOWN_SECONDS
    cfg = settings.circuit_breaker
    return bool(cfg.enabled), int(cfg.failure_threshold), float(cfg.cooldown_seconds)


class CircuitBreakerRegistry:
    """Lazy, bounded process-local map of circuit breakers."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        failure_threshold: int = DEFAULT_FAILURE_THRESHOLD,
        cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS,
        clock: Callable[[], float] | None = None,
        on_transition: Hook | None = None,
        on_fast_fail: Hook | None = None,
    ) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be >= 1")
        if cooldown_seconds <= 0:
            raise ValueError("cooldown_seconds must be > 0")
        self.enabled = enabled
        self.failure_threshold = failure_threshold
        self.cooldown_seconds = float(cooldown_seconds)
        self.clock = clock if clock is not None else time.monotonic
        self.on_transition = on_transition
        self.on_fast_fail = on_fast_fail
        self._transition_hooks: list[Hook] = []
        self._fast_fail_hooks: list[Hook] = []
        self._lock = threading.RLock()
        self._breakers: dict[tuple[str, str], CircuitBreaker] = {}
        self.fast_fail_count = 0

    def add_transition_hook(self, hook: Hook) -> None:
        self._transition_hooks.append(hook)

    def add_fast_fail_hook(self, hook: Hook) -> None:
        self._fast_fail_hooks.append(hook)

    def set_transition_hook(self, hook: Hook | None) -> None:
        self.on_transition = hook

    def set_fast_fail_hook(self, hook: Hook | None) -> None:
        self.on_fast_fail = hook

    def breaker_for(self, provider_id: str, host: str) -> CircuitBreaker | None:
        if not self.enabled or not host:
            return None
        key = (provider_id, host)
        with self._lock:
            existing = self._breakers.get(key)
            if existing is not None:
                return existing
            breaker = CircuitBreaker(
                provider=provider_id,
                host=host,
                failure_threshold=self.failure_threshold,
                cooldown_seconds=self.cooldown_seconds,
                clock=self.clock,
            )
            self._breakers[key] = breaker
            return breaker

    # Alias used by diagnostics/tests.
    get_breaker = breaker_for

    def breakers(self) -> dict[tuple[str, str], CircuitBreaker]:
        with self._lock:
            return dict(self._breakers)

    def state_of(self, provider_id: str, host: str) -> CircuitState:
        breaker = self.breaker_for(provider_id, host)
        return CircuitState.CLOSED if breaker is None else breaker.state

    def admit(self, provider_id: str, host: str) -> CircuitLease | None:
        if not self.enabled or not host:
            return None
        breaker = self.breaker_for(provider_id, host)
        if breaker is None:
            return None
        try:
            lease, event = breaker.admit()
        except CircuitOpenError:
            with self._lock:
                self.fast_fail_count += 1
            self._notify_fast_fail(provider_id, host)
            raise
        if event is not None:
            self._notify_transition(event)
        return lease

    def record(self, lease: CircuitLease | None, outcome: Outcome | str) -> None:
        if lease is None or not self.enabled or not lease.host:
            if lease is not None:
                lease.recorded = True
            return
        with self._lock:
            breaker = self._breakers.get((lease.provider, lease.host))
        if breaker is None:
            lease.recorded = True
            return
        event, log_event = breaker.record(lease, _normalize_outcome(outcome))
        if event is not None:
            self._notify_transition(event)
        if log_event is not None:
            _emit_transition_log(log_event)

    def _notify_transition(self, event: TransitionEvent) -> None:
        if self.on_transition is not None:
            _invoke_hook(self.on_transition, event)
        for hook in list(self._transition_hooks):
            _invoke_hook(hook, event)
        # B9b metrics: record transitions, maintain state gauge, derive upstream
        # availability from breaker state. Never change breaker behavior.
        try:
            metrics = get_metrics()
            if metrics.enabled:
                provider = event.get("provider", "")
                host = event.get("host", "")
                from_state = event.get("from", "")
                to_state = event.get("to", "")
                metrics.record_circuit_breaker_transition(
                    provider=provider,
                    upstream_host=host,
                    from_state=from_state,
                    to_state=to_state,
                )
                metrics.set_circuit_breaker_state(
                    provider=provider,
                    upstream_host=host,
                    state=to_state,
                )
                # Upstream availability derived from breaker state:
                # closed/half_open = available (1), open = unavailable (0).
                metrics.set_upstream_state(
                    provider=provider,
                    upstream_host=host,
                    available=(to_state != "open"),
                )
        except Exception:  # pragma: no cover - metrics must never affect behavior
            logger.exception("circuit_breaker_metrics_failed")

    def _notify_fast_fail(self, provider_id: str, host: str) -> None:
        event: TransitionEvent = {
            "provider": provider_id,
            "host": host,
        }
        if self.on_fast_fail is not None:
            _invoke_hook(self.on_fast_fail, event)
        for hook in list(self._fast_fail_hooks):
            _invoke_hook(hook, event)

    def drop_provider(self, provider_id: str) -> None:
        with self._lock:
            for key in [key for key in self._breakers if key[0] == provider_id]:
                del self._breakers[key]

    def drop_providers(self, provider_ids: list[str] | set[str]) -> None:
        with self._lock:
            drop = set(provider_ids)
            for key in [key for key in self._breakers if key[0] in drop]:
                del self._breakers[key]

    def reset(self) -> None:
        with self._lock:
            self._breakers.clear()
            self.fast_fail_count = 0


_registry: CircuitBreakerRegistry | None = None
_default_transition_hook: Hook | None = None
_default_fast_fail_hook: Hook | None = None
_registry_lock = threading.Lock()


def get_circuit_breaker_registry() -> CircuitBreakerRegistry:
    """Return the process circuit breaker registry (created lazily)."""
    global _registry
    with _registry_lock:
        if _registry is None:
            enabled, threshold, cooldown = _default_config()
            _registry = CircuitBreakerRegistry(
                enabled=enabled,
                failure_threshold=threshold,
                cooldown_seconds=cooldown,
                on_transition=_default_transition_hook,
                on_fast_fail=_default_fast_fail_hook,
            )
        return _registry


def set_transition_hook(hook: Hook | None) -> None:
    """Install the B9 transition hook on the current/default registry."""
    global _default_transition_hook
    _default_transition_hook = hook
    if _registry is not None:
        _registry.set_transition_hook(hook)


def set_fast_fail_hook(hook: Hook | None) -> None:
    """Install the B9 fast-fail hook on the current/default registry."""
    global _default_fast_fail_hook
    _default_fast_fail_hook = hook
    if _registry is not None:
        _registry.set_fast_fail_hook(hook)


def reset_circuit_breakers(*, clear_hooks: bool = False) -> None:
    """Drop all in-memory breaker state (called on config reload)."""
    global _registry, _default_transition_hook, _default_fast_fail_hook
    with _registry_lock:
        _registry = None
        if clear_hooks:
            _default_transition_hook = None
            _default_fast_fail_hook = None


def provider_base_url(provider: object) -> str:
    """Derive the configured base URL from a provider without changing its ABC."""
    explicit = getattr(provider, "base_url", None)
    if isinstance(explicit, str) and explicit:
        return explicit
    upstream_host = getattr(provider, "upstream_host", None)
    if isinstance(upstream_host, str) and upstream_host:
        return upstream_host
    api = getattr(provider, "_api", None)
    if api is not None:
        base_url = getattr(api, "base_url", None)
        if isinstance(base_url, str) and base_url:
            return base_url
    return ""


def _resolve_breaker_call(
    registry: object | None, provider: object
) -> tuple[CircuitBreakerRegistry, str, str]:
    provider_id = str(getattr(provider, "id", ""))
    host = ""
    if registry is not None:
        resolver = getattr(registry, "upstream_host_for", None)
        if callable(resolver):
            resolved = resolver(provider_id)
            if isinstance(resolved, str):
                host = resolved
        else:
            hosts = getattr(registry, "_upstream_hosts", None)
            if isinstance(hosts, dict):
                candidate = hosts.get(provider_id)
                if isinstance(candidate, str):
                    host = candidate
    if not host:
        host = normalize_upstream_host(provider_base_url(provider))
    breaker_registry: CircuitBreakerRegistry | None = None
    if registry is not None:
        candidate_breaker = getattr(registry, "breaker_registry", None)
        if isinstance(candidate_breaker, CircuitBreakerRegistry):
            breaker_registry = candidate_breaker
    if breaker_registry is None:
        breaker_registry = get_circuit_breaker_registry()
    return breaker_registry, provider_id, host


async def call_provider(
    registry: object | None,
    provider: object,
    operation: str,
    *args: object,
    timeout: float | None = None,
    **kwargs: object,
) -> Any:
    """Call a provider operation through circuit breaker admission.

    Admission happens before any provider/network call.  A breaker open error
    propagates as :class:`CircuitOpenError`; disabled or local-only (empty
    host) providers bypass all state.  The outcome is recorded exactly once.
    """
    started = time.monotonic()
    metrics = get_metrics()
    provider_label = str(getattr(provider, "id", ""))
    metric_outcome = "error"
    try:
        breaker_registry, provider_id, host = _resolve_breaker_call(registry, provider)
        if provider_id:
            provider_label = provider_id
        try:
            lease = breaker_registry.admit(provider_id, host)
        except CircuitOpenError:
            metric_outcome = "circuit_open"
            raise
        try:
            operation_callable = getattr(provider, operation)
            coroutine = operation_callable(*args, **kwargs)
            if timeout is not None:
                result = await asyncio.wait_for(coroutine, timeout=timeout)
            else:
                result = await coroutine
        except asyncio.CancelledError:
            metric_outcome = "cancelled"
            breaker_registry.record(lease, Outcome.NEUTRAL)
            raise
        except Exception as exc:
            metric_outcome = "timeout" if _is_timeout_exception(exc) else "error"
            breaker_registry.record(lease, classify_exception(exc))
            raise
        except BaseException:
            breaker_registry.record(lease, Outcome.NEUTRAL)
            raise
        metric_outcome = "success"
        breaker_registry.record(lease, Outcome.COUNTED_SUCCESS)
        return result
    finally:
        metrics.observe_provider_request(
            provider=provider_label,
            operation=operation,
            outcome=metric_outcome,
            duration_seconds=time.monotonic() - started,
        )


def _is_timeout_exception(exc: BaseException) -> bool:
    """Return whether a provider exception represents a timeout."""
    if isinstance(exc, TimeoutError):
        return True
    return any("timeout" in cls.__name__.lower() for cls in type(exc).__mro__)


__all__ = [
    "CircuitBreaker",
    "CircuitBreakerRegistry",
    "CircuitLease",
    "CircuitOpenError",
    "CircuitState",
    "DEFAULT_COOLDOWN_SECONDS",
    "DEFAULT_FAILURE_THRESHOLD",
    "DEFAULT_OPEN_MESSAGE",
    "DEFAULT_RELAY_OPEN_MESSAGE",
    "Outcome",
    "call_provider",
    "canonical_upstream_provider_id",
    "classify_exception",
    "classify_http_status",
    "get_circuit_breaker_registry",
    "normalize_upstream_host",
    "reset_circuit_breakers",
    "set_fast_fail_hook",
    "set_transition_hook",
]
