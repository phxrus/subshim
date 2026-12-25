"""Unit tests for the per-upstream circuit breaker (ADR-0029).

Covers: host normalization, state machine transitions with a mock clock,
outcome classification, logging vocabulary, transition/fast-fail hooks,
config-driven defaults and registry lifecycle.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, cast

import pytest

from subshim.core.circuit_breaker import (
    DEFAULT_COOLDOWN_SECONDS,
    DEFAULT_FAILURE_THRESHOLD,
    DEFAULT_OPEN_MESSAGE,
    CircuitBreaker,
    CircuitBreakerRegistry,
    CircuitOpenError,
    CircuitState,
    Outcome,
    call_provider,
    canonical_upstream_provider_id,
    classify_exception,
    classify_http_status,
    get_circuit_breaker_registry,
    normalize_upstream_host,
    reset_circuit_breakers,
    set_fast_fail_hook,
    set_transition_hook,
)
from subshim.core.provider import MusicProvider, ProviderRegistry


class FakeClock:
    """Deterministic monotonic clock for mock-clock tests."""

    def __init__(self, value: float = 0.0) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


class FailOnCall(ConnectionError):
    """Raised by a fake provider operation to simulate an upstream failure."""


def _make_registry(
    clock: FakeClock | None = None,
    enabled: bool = True,
    failure_threshold: int = DEFAULT_FAILURE_THRESHOLD,
    cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS,
) -> CircuitBreakerRegistry:
    return CircuitBreakerRegistry(
        enabled=enabled,
        failure_threshold=failure_threshold,
        cooldown_seconds=cooldown_seconds,
        clock=clock or FakeClock(),
    )


# ---------------------------------------------------------------------------
# Host normalization (ADR-0029 §4)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url,expected",
    [
        ("http://Example.Com:80/", "example.com"),
        ("https://Example.Com:443/", "example.com"),
        ("http://Example.Com:8080/", "example.com:8080"),
        ("https://Example.Com:8443/", "example.com:8443"),
        ("http://host.example.com./", "host.example.com"),
        ("http://[::1]/", "[::1]"),
        ("http://[::1]:8080/", "[::1]:8080"),
        # https default port 443 omitted; http port 443 is non-default and kept.
        ("https://[2001:db8::1]:443/", "[2001:db8::1]"),
        ("http://[2001:db8::1]:443/", "[2001:db8::1]:443"),
        ("HTTP://Upper.Host/", "upper.host"),
        ("file:///srv/music", ""),
        ("", ""),
        (None, ""),
        ("not-a-url", ""),
    ],
)
def test_normalize_upstream_host(url: str | None, expected: str) -> None:
    assert normalize_upstream_host(url) == expected


def test_canonical_upstream_provider_id_maps_subsonic_aliases() -> None:
    assert canonical_upstream_provider_id("subsonic") == "subsonic_upstream"
    assert canonical_upstream_provider_id("subsonic_upstream") == "subsonic_upstream"
    assert canonical_upstream_provider_id("yandex") == "yandex"
    assert canonical_upstream_provider_id("local") == "local"


# ---------------------------------------------------------------------------
# Outcome classification
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "status,expected",
    [
        (200, Outcome.COUNTED_SUCCESS),
        (206, Outcome.COUNTED_SUCCESS),
        (400, Outcome.COUNTED_SUCCESS),
        (404, Outcome.COUNTED_SUCCESS),
        (429, Outcome.COUNTED_SUCCESS),
        (499, Outcome.COUNTED_SUCCESS),
        (500, Outcome.COUNTED_FAILURE),
        (502, Outcome.COUNTED_FAILURE),
        (599, Outcome.COUNTED_FAILURE),
    ],
)
def test_classify_http_status(status: int, expected: Outcome) -> None:
    assert classify_http_status(status) == expected


def test_classify_exception_transport_and_timeout_are_failures() -> None:
    assert classify_exception(ConnectionError("refused")) is Outcome.COUNTED_FAILURE
    assert classify_exception(TimeoutError("timed out")) is Outcome.COUNTED_FAILURE
    assert classify_exception(asyncio.CancelledError()) is Outcome.NEUTRAL


def test_classify_exception_http_status_wins() -> None:
    class HttpError(Exception):
        def __init__(self, status: int) -> None:
            self.response = type("R", (), {"status_code": status})()
            self.status_code = status

    assert classify_exception(HttpError(502)) is Outcome.COUNTED_FAILURE
    assert classify_exception(HttpError(404)) is Outcome.COUNTED_SUCCESS
    assert classify_exception(HttpError(429)) is Outcome.COUNTED_SUCCESS


def test_classify_exception_local_errors_are_neutral() -> None:
    assert classify_exception(FileNotFoundError("nope")) is Outcome.NEUTRAL
    assert classify_exception(PermissionError("denied")) is Outcome.NEUTRAL
    assert classify_exception(ValueError("bad config")) is Outcome.NEUTRAL


# ---------------------------------------------------------------------------
# State machine transitions with mock clock (CircuitBreaker directly)
# ---------------------------------------------------------------------------


def _breaker(
    clock: FakeClock,
    failure_threshold: int = DEFAULT_FAILURE_THRESHOLD,
    cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS,
) -> CircuitBreaker:
    return CircuitBreaker(
        provider="p",
        host="h.example.com",
        failure_threshold=failure_threshold,
        cooldown_seconds=cooldown_seconds,
        clock=clock,
    )


def test_below_threshold_stays_closed_and_resets_on_success() -> None:
    clock = FakeClock()
    breaker = _breaker(clock, failure_threshold=3)
    assert breaker.state is CircuitState.CLOSED

    for _ in range(2):
        lease, _ = breaker.admit()
        breaker.record(lease, Outcome.COUNTED_FAILURE)
    assert breaker.failure_count == 2
    assert breaker.state is CircuitState.CLOSED

    lease, _ = breaker.admit()
    event, _ = breaker.record(lease, Outcome.COUNTED_SUCCESS)
    assert event is None
    assert breaker.failure_count == 0
    assert breaker.state is CircuitState.CLOSED


def test_threshold_opens_breaker_once_and_emits_open_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = FakeClock()
    reg = _make_registry(clock=clock, failure_threshold=2)

    with caplog.at_level(logging.WARNING, logger="subshim.core.circuit_breaker"):
        for _i in range(2):
            lease = reg.admit("p", "h.example.com")
            assert lease is not None
            reg.record(lease, Outcome.COUNTED_FAILURE)

    assert reg.state_of("p", "h.example.com") is CircuitState.OPEN
    open_logs = [
        r
        for r in caplog.records
        if r.levelname == "WARNING" and r.getMessage() == "circuit_open"
    ]
    assert len(open_logs) == 1
    record = open_logs[0]
    assert cast(Any, record).provider == "p"
    assert cast(Any, record).host == "h.example.com"
    assert cast(Any, record).failure_count == 2
    assert cast(Any, record).cooldown_seconds == DEFAULT_COOLDOWN_SECONDS
    assert cast(Any, record).retry_after_seconds == DEFAULT_COOLDOWN_SECONDS


def test_open_breaker_fails_fast_without_network() -> None:
    clock = FakeClock()
    breaker = _breaker(clock, failure_threshold=1)

    lease, _ = breaker.admit()
    breaker.record(lease, Outcome.COUNTED_FAILURE)
    assert breaker.state is CircuitState.OPEN

    with pytest.raises(CircuitOpenError) as exc_info:
        breaker.admit()
    err = exc_info.value
    assert err.code == 0
    assert err.message == DEFAULT_OPEN_MESSAGE
    assert err.provider == "p"
    assert err.host == "h.example.com"


def test_open_breaker_becomes_half_open_after_cooldown() -> None:
    clock = FakeClock()
    breaker = _breaker(clock, failure_threshold=1, cooldown_seconds=30.0)

    lease, _ = breaker.admit()
    breaker.record(lease, Outcome.COUNTED_FAILURE)
    assert breaker.state is CircuitState.OPEN

    with pytest.raises(CircuitOpenError):
        breaker.admit()

    clock.advance(30.0)
    lease, event = breaker.admit()
    assert event is not None
    assert event == {
        "from": "open",
        "to": "half_open",
        "provider": "p",
        "host": "h.example.com",
    }
    state = cast(CircuitState, breaker.state)
    assert state is CircuitState.HALF_OPEN
    assert lease.is_probe is True


def test_half_open_single_probe_concurrent_fail_fast() -> None:
    clock = FakeClock()
    breaker = _breaker(clock, failure_threshold=1, cooldown_seconds=30.0)

    lease, _ = breaker.admit()
    breaker.record(lease, Outcome.COUNTED_FAILURE)
    clock.advance(30.0)
    probe, _ = breaker.admit()  # opens the probe slot
    state = breaker.state
    assert state is CircuitState.HALF_OPEN
    assert breaker.probe_in_flight is True

    # Concurrent caller while probe in flight fails fast.
    with pytest.raises(CircuitOpenError):
        breaker.admit()


def test_probe_success_closes_and_resets() -> None:
    clock = FakeClock()
    breaker = _breaker(clock, failure_threshold=1, cooldown_seconds=30.0)

    lease, _ = breaker.admit()
    breaker.record(lease, Outcome.COUNTED_FAILURE)
    clock.advance(30.0)
    probe, event = breaker.admit()
    assert event is not None
    assert event["to"] == "half_open"

    event, log_event = breaker.record(probe, Outcome.COUNTED_SUCCESS)
    assert event is not None
    assert event == {
        "from": "half_open",
        "to": "closed",
        "provider": "p",
        "host": "h.example.com",
    }
    assert breaker.state is CircuitState.CLOSED
    assert breaker.failure_count == 0
    assert breaker.probe_in_flight is False


def test_probe_failure_reopens_for_full_cooldown() -> None:
    clock = FakeClock()
    breaker = _breaker(clock, failure_threshold=1, cooldown_seconds=30.0)

    lease, _ = breaker.admit()
    breaker.record(lease, Outcome.COUNTED_FAILURE)
    clock.advance(30.0)
    probe, _ = breaker.admit()

    event, log_event = breaker.record(probe, Outcome.COUNTED_FAILURE)
    assert event is not None
    assert event == {
        "from": "half_open",
        "to": "open",
        "provider": "p",
        "host": "h.example.com",
    }
    assert breaker.state is CircuitState.OPEN
    assert breaker.opened_at == 30.0


def test_probe_cancelled_stays_half_open_neutral() -> None:
    clock = FakeClock()
    breaker = _breaker(clock, failure_threshold=1, cooldown_seconds=30.0)

    lease, _ = breaker.admit()
    breaker.record(lease, Outcome.COUNTED_FAILURE)
    clock.advance(30.0)
    probe, _ = breaker.admit()
    state = breaker.state
    assert state is CircuitState.HALF_OPEN

    event, _ = breaker.record(probe, Outcome.NEUTRAL)
    assert event is None
    state = breaker.state
    assert state is CircuitState.HALF_OPEN
    assert breaker.probe_in_flight is False

    probe2, _ = breaker.admit()
    assert probe2.is_probe is True


def test_late_completion_after_open_is_neutral() -> None:
    clock = FakeClock()
    breaker = _breaker(clock, failure_threshold=1)

    early, _ = breaker.admit()
    lease2, _ = breaker.admit()
    breaker.record(lease2, Outcome.COUNTED_FAILURE)
    assert breaker.state is CircuitState.OPEN

    event, _ = breaker.record(early, Outcome.COUNTED_SUCCESS)
    assert event is None
    assert breaker.state is CircuitState.OPEN  # unchanged


def test_neutral_outcomes_do_not_change_counter() -> None:
    clock = FakeClock()
    breaker = _breaker(clock, failure_threshold=2)

    lease, _ = breaker.admit()
    breaker.record(lease, Outcome.NEUTRAL)
    assert breaker.failure_count == 0
    assert breaker.state is CircuitState.CLOSED


# ---------------------------------------------------------------------------
# Registry lifecycle
# ---------------------------------------------------------------------------


def test_disabled_breaker_creates_no_state_and_bypasses() -> None:
    clock = FakeClock()
    reg = _make_registry(clock=clock, enabled=False)

    lease = reg.admit("p", "h.example.com")
    assert lease is None
    assert reg.breaker_for("p", "h.example.com") is None
    assert reg.fast_fail_count == 0
    assert len(reg._breakers) == 0


def test_empty_host_never_opens() -> None:
    clock = FakeClock()
    reg = _make_registry(clock=clock)
    # Empty host -> local-only provider, bypasses breaker entirely.
    lease = reg.admit("local-provider", "")
    assert lease is None


def test_same_host_two_provider_ids_independent() -> None:
    clock = FakeClock()
    reg = _make_registry(clock=clock, failure_threshold=1)

    b1 = reg.breaker_for("p1", "h.example.com")
    assert b1 is not None
    b2 = reg.breaker_for("p2", "h.example.com")
    assert b2 is not None
    assert b1 is not b2

    lease, _ = b1.admit()
    b1.record(lease, Outcome.COUNTED_FAILURE)
    assert b1.state is CircuitState.OPEN
    assert b2.state is CircuitState.CLOSED


def test_registry_drop_provider_resets() -> None:
    clock = FakeClock()
    reg = _make_registry(clock=clock, failure_threshold=1)
    lease = reg.admit("p", "h.example.com")
    assert lease is not None
    reg.record(lease, Outcome.COUNTED_FAILURE)
    assert reg.state_of("p", "h.example.com") is CircuitState.OPEN

    reg.drop_provider("p")
    assert len(reg.breakers()) == 0


def test_reset_clears_state() -> None:
    clock = FakeClock()
    reg = _make_registry(clock=clock, failure_threshold=1)
    breaker = reg.breaker_for("p", "h.example.com")
    assert breaker is not None
    lease, _ = breaker.admit()
    breaker.record(lease, Outcome.COUNTED_FAILURE)
    assert breaker.state is CircuitState.OPEN

    reg.reset()
    breaker2 = reg.breaker_for("p", "h.example.com")
    assert breaker2 is not None
    assert breaker2.state is CircuitState.CLOSED


# ---------------------------------------------------------------------------
# call_provider wiring
# ---------------------------------------------------------------------------


class FakeProvider:
    def __init__(self, provider_id: str, base_url: str, fail: bool = False) -> None:
        self.id = provider_id
        self.base_url = base_url
        self.fail = fail
        self.calls = 0

    async def get_track(self, track_id: str) -> str:
        self.calls += 1
        if self.fail:
            raise FailOnCall("upstream down")
        return track_id


@pytest.mark.asyncio
async def test_call_provider_counts_failures_and_opens() -> None:
    clock = FakeClock()
    breaker_registry = CircuitBreakerRegistry(clock=clock, failure_threshold=2)
    registry = ProviderRegistry(breaker_registry=breaker_registry)
    provider = FakeProvider("p", "http://h.example.com", fail=True)
    registry.register(
        cast(MusicProvider, provider),
        upstream_host="h.example.com",
        search_target=True,
    )

    # First failure counted; second opens the breaker.
    with pytest.raises(FailOnCall):
        await call_provider(registry, provider, "get_track", "t1")
    assert provider.calls == 1
    breaker = breaker_registry.breaker_for("p", "h.example.com")
    assert breaker is not None
    assert breaker.failure_count == 1

    with pytest.raises(FailOnCall):
        await call_provider(registry, provider, "get_track", "t2")
    breaker = breaker_registry.breaker_for("p", "h.example.com")
    assert breaker is not None
    assert breaker.state is CircuitState.OPEN
    # failure_count resets to 0 when the breaker opens.
    assert breaker.failure_count == 0

    # While open, CircuitOpenError is raised without calling upstream.
    with pytest.raises(CircuitOpenError):
        await call_provider(registry, provider, "get_track", "t3")
    assert provider.calls == 2


@pytest.mark.asyncio
async def test_call_provider_empty_host_bypasses_breaker() -> None:
    breaker_registry = CircuitBreakerRegistry()
    registry = ProviderRegistry(breaker_registry=breaker_registry)
    provider = FakeProvider("local", "", fail=True)
    registry.register(
        cast(MusicProvider, provider),
        upstream_host="",
        search_target=True,
    )

    with pytest.raises(FailOnCall):
        await call_provider(registry, provider, "get_track", "t1")
    assert provider.calls == 1


# ---------------------------------------------------------------------------
# Hooks (registry level)
# ---------------------------------------------------------------------------


def test_transition_hook_called_once_per_transition() -> None:
    clock = FakeClock()
    reg = _make_registry(clock=clock, failure_threshold=1, cooldown_seconds=30.0)

    events: list[dict[str, str]] = []
    reg.add_transition_hook(lambda **kw: events.append(dict(kw)))

    # Use Registry.admit() so hooks fire (breaker.admit() does not notify).
    lease = reg.admit("p", "h.example.com")
    assert lease is not None
    reg.record(lease, Outcome.COUNTED_FAILURE)
    assert len(events) == 1
    assert events[0] == {
        "from": "closed",
        "to": "open",
        "provider": "p",
        "host": "h.example.com",
    }

    clock.advance(30.0)
    probe = reg.admit("p", "h.example.com")
    assert probe is not None and probe.is_probe is True
    assert len(events) == 2
    assert events[1] == {
        "from": "open",
        "to": "half_open",
        "provider": "p",
        "host": "h.example.com",
    }

    reg.record(probe, Outcome.COUNTED_SUCCESS)
    assert len(events) == 3
    assert events[2] == {
        "from": "half_open",
        "to": "closed",
        "provider": "p",
        "host": "h.example.com",
    }


def test_fast_fail_hook_and_counter() -> None:
    clock = FakeClock()
    reg = _make_registry(clock=clock, failure_threshold=1)

    calls: list[dict[str, str]] = []
    reg.add_fast_fail_hook(lambda **kw: calls.append(dict(kw)))

    lease = reg.admit("p", "h.example.com")
    assert lease is not None
    reg.record(lease, Outcome.COUNTED_FAILURE)

    for _ in range(3):
        with pytest.raises(CircuitOpenError):
            reg.admit("p", "h.example.com")

    assert reg.fast_fail_count == 3
    assert len(calls) == 3
    for call in calls:
        assert call == {"provider": "p", "host": "h.example.com"}


def test_set_transition_hook_and_set_fast_fail_hook_global() -> None:
    reset_circuit_breakers(clear_hooks=True)
    try:
        set_transition_hook(lambda event: None)
        set_fast_fail_hook(lambda event: None)

        reg = get_circuit_breaker_registry()
        assert reg.on_transition is not None
        assert reg.on_fast_fail is not None
    finally:
        reset_circuit_breakers(clear_hooks=True)


# ---------------------------------------------------------------------------
# Log fields contain no credentials/secret URLs
# ---------------------------------------------------------------------------


def test_open_log_excludes_secrets(caplog: pytest.LogCaptureFixture) -> None:
    clock = FakeClock()
    reg = _make_registry(clock=clock, failure_threshold=1)

    with caplog.at_level(logging.WARNING, logger="subshim.core.circuit_breaker"):
        lease = reg.admit("p", "h.example.com")
        assert lease is not None
        reg.record(lease, Outcome.COUNTED_FAILURE)

    assert reg.state_of("p", "h.example.com") is CircuitState.OPEN
    open_records = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(open_records) == 1
    record = open_records[0]
    assert cast(Any, record).provider == "p"
    assert cast(Any, record).host == "h.example.com"
    assert cast(Any, record).failure_count == 1
    assert cast(Any, record).cooldown_seconds == DEFAULT_COOLDOWN_SECONDS
    assert cast(Any, record).retry_after_seconds == DEFAULT_COOLDOWN_SECONDS
    # No secret-bearing fields.
    assert not hasattr(record, "password")
    assert "secret" not in record.getMessage().lower()
