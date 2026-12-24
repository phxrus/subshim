"""Tests for the per-upstream reachability state tracker (R5)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import cast

import pytest

from subshim.core.upstream_state import (
    UPSTREAM_RECOVERED,
    UPSTREAM_STILL_DOWN,
    UPSTREAM_UNREACHABLE,
    UpstreamState,
)


def _state(now_values: list[float]) -> tuple[UpstreamState, SimpleNamespace]:
    ns = SimpleNamespace(values=list(now_values))

    def now() -> float:
        return cast(float, ns.values.pop(0))

    return UpstreamState(now=now), ns


def test_first_failure_unreachable_then_suppressed_repeats() -> None:
    s, now = _state([0.0, 10.0, 20.0, 30.0, 40.0])
    assert s.record("p", "h:4533", False, interval=60.0) == (
        UPSTREAM_UNREACHABLE,
        0,
    )
    # Repeated failures within the interval are suppressed.
    assert s.record("p", "h:4533", False, interval=60.0) is None
    assert s.record("p", "h:4533", False, interval=60.0) is None
    assert s.record("p", "h:4533", False, interval=60.0) is None


def test_still_down_after_interval_logs_with_suppressed_count() -> None:
    s, now = _state([0.0, 10.0, 70.0, 130.0, 190.0])
    assert s.record("p", "h:4533", False, interval=60.0) == (
        UPSTREAM_UNREACHABLE,
        0,
    )
    assert s.record("p", "h:4533", False, interval=60.0) is None  # t=10, suppressed
    assert s.record("p", "h:4533", False, interval=60.0) == (
        UPSTREAM_STILL_DOWN,
        1,
    )  # t=70, one repeat suppressed (t=10)
    assert s.record("p", "h:4533", False, interval=60.0) == (
        UPSTREAM_STILL_DOWN,
        0,
    )  # t=130, no repeats suppressed since last log
    assert s.record("p", "h:4533", False, interval=60.0) == (
        UPSTREAM_STILL_DOWN,
        0,
    )  # t=190, no repeats suppressed since last log


def test_recovery_logged_once_after_failures() -> None:
    s, now = _state([0.0, 10.0, 70.0, 80.0])
    assert s.record("p", "h:4533", False, interval=60.0) == (
        UPSTREAM_UNREACHABLE,
        0,
    )
    assert s.record("p", "h:4533", False, interval=60.0) is None
    assert s.record("p", "h:4533", False, interval=60.0) == (
        UPSTREAM_STILL_DOWN,
        1,
    )  # t=70, one repeat suppressed at t=10
    assert s.record("p", "h:4533", True, interval=60.0) == (
        UPSTREAM_RECOVERED,
        0,
    )  # recovered at t=80, nothing suppressed since last log


def test_provider_and_host_are_independent_keys() -> None:
    s, now = _state([0.0, 0.0, 0.0])
    assert s.record("p1", "h1:4533", False, interval=60.0) == (
        UPSTREAM_UNREACHABLE,
        0,
    )
    # Same provider, different host -> independent.
    assert s.record("p1", "h2:4534", False, interval=60.0) == (
        UPSTREAM_UNREACHABLE,
        0,
    )
    # Different provider, same host -> independent.
    assert s.record("p2", "h1:4533", False, interval=60.0) == (
        UPSTREAM_UNREACHABLE,
        0,
    )


def test_recovery_resets_suppressed_count() -> None:
    s, now = _state([0.0, 10.0, 70.0, 80.0, 90.0, 100.0])
    assert s.record("p", "h:4533", False, interval=60.0) == (
        UPSTREAM_UNREACHABLE,
        0,
    )
    assert s.record("p", "h:4533", False, interval=60.0) is None
    assert s.record("p", "h:4533", False, interval=60.0) == (
        UPSTREAM_STILL_DOWN,
        1,
    )
    assert s.record("p", "h:4533", True, interval=60.0) == (
        UPSTREAM_RECOVERED,
        0,
    )  # recovered at t=80, nothing suppressed since last log
    # Fresh failure after recovery starts counting from zero again.
    assert s.record("p", "h:4533", False, interval=60.0) == (
        UPSTREAM_UNREACHABLE,
        0,
    )
    assert s.record("p", "h:4533", False, interval=60.0) is None


def test_interval_zero_disables_still_down() -> None:
    s, now = _state([0.0, 10.0, 20.0])
    assert s.record("p", "h:4533", False, interval=0.0) == (
        UPSTREAM_UNREACHABLE,
        0,
    )
    assert s.record("p", "h:4533", False, interval=0.0) is None
    assert s.record("p", "h:4533", False, interval=0.0) is None


def test_healthy_never_logs() -> None:
    s, now = _state([0.0, 10.0, 20.0])
    assert s.record("p", "h:4533", True, interval=60.0) is None
    assert s.record("p", "h:4533", True, interval=60.0) is None
    assert s.record("p", "h:4533", True, interval=60.0) is None


def test_thread_safety() -> None:
    import threading

    s = UpstreamState()
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            for i in range(200):
                s.record("p", f"h{i % 10}:4533", i % 2 == 0, interval=60.0)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors


def test_recovery_reports_failure_count_and_downtime() -> None:
    s, now = _state([0.0, 10.0, 70.0, 80.0])
    assert s.record("p", "h:4533", False, interval=60.0) == (
        UPSTREAM_UNREACHABLE,
        0,
    )
    assert s.record("p", "h:4533", False, interval=60.0) is None  # t=10 suppressed
    assert s.record("p", "h:4533", False, interval=60.0) == (  # t=70 still_down
        UPSTREAM_STILL_DOWN,
        1,
    )
    assert s.record("p", "h:4533", True, interval=60.0) == (  # t=80 recovered
        UPSTREAM_RECOVERED,
        0,
    )
    snap = s.snapshot()
    state = snap[("p", "h:4533")]
    assert state["last_failure_count"] == 3
    assert state["down_time"] == pytest.approx(80.0)
    assert state["failure_count"] == 0
    assert state["down_since"] is None
