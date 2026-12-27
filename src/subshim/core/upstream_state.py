"""Per-upstream reachability state (R5).

Tracks whether each upstream is currently reachable and when it was last
logged, so failures are reported once and then only every
``logging.upstream_interval`` seconds while the upstream stays down. Recovery
is reported once. Thread-safe with an injectable clock for tests.

The state key is a ``(provider, host)`` pair so different providers (or the
same provider talking to different hosts) are tracked independently.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import TypedDict


class _UpstreamStateData(TypedDict):
    reachable: bool
    logged_at: float | None
    suppressed: int
    down_since: float | None
    failure_count: int
    down_time: float | None
    last_failure_count: int | None


#: Events returned by :meth:`UpstreamState.record`.
UPSTREAM_UNREACHABLE = "upstream_unreachable"
UPSTREAM_RECOVERED = "upstream_recovered"
UPSTREAM_STILL_DOWN = "upstream_still_down"


class UpstreamState:
    """Thread-safe per-upstream reachability tracker.

    ``record`` is called with the observed reachability for a
    ``(provider, host)`` pair. It returns ``(event_name, suppressed_count)``
    when a log is warranted, or ``None`` when the observation should be
    suppressed:

    * ``upstream_unreachable`` — first time the upstream is observed down
    * ``upstream_recovered`` — the upstream is back up after being down
    * ``upstream_still_down`` — still down and ``interval`` seconds have
      elapsed since the last log for this upstream (disabled when
      ``interval <= 0``)
    """

    def __init__(self, *, now: Callable[[], float] | None = None) -> None:
        self._now = now or time.monotonic
        self._lock = threading.Lock()
        # (provider, host) -> state dict
        self._states: dict[tuple[str, str], _UpstreamStateData] = {}

    def record(
        self,
        provider: str,
        host: str | None,
        reachable: bool,
        *,
        interval: float,
    ) -> tuple[str, int] | None:
        """Record a reachability observation for ``(provider, host)``.

        Returns ``(event_name, suppressed_count)`` when a log is warranted,
        or ``None`` when the observation should be suppressed:

        * ``upstream_unreachable`` — first time the upstream is observed down
        * ``upstream_recovered`` — the upstream is back up after being down
        * ``upstream_still_down`` — still down and ``interval`` seconds have
          elapsed since the last log for this upstream (disabled when
          ``interval <= 0``)

        On recovery the returned suppressed count is the number of failure
        observations that were suppressed while the upstream was down, and the
        failure count / downtime are available via :meth:`snapshot` under the
        keys ``failure_count`` and ``down_time`` (cleared after recovery).
        """
        now = self._now()
        key = (provider, host or "")
        with self._lock:
            state = self._states.get(key)
            if state is None:
                state = _UpstreamStateData(
                    reachable=True,
                    logged_at=None,
                    suppressed=0,
                    down_since=None,
                    failure_count=0,
                    down_time=None,
                    last_failure_count=None,
                )
                self._states[key] = state

            was_reachable = bool(state["reachable"])
            state["reachable"] = reachable

            if reachable and not was_reachable:
                # Recovered: report downtime and failure count before resetting.
                down_since = state["down_since"]
                failure_count = state["failure_count"]
                down_time = (now - down_since) if down_since is not None else None
                state["logged_at"] = now
                suppressed = state["suppressed"]
                state["suppressed"] = 0
                state["down_since"] = None
                state["failure_count"] = 0
                state["down_time"] = down_time
                state["last_failure_count"] = failure_count
                return (UPSTREAM_RECOVERED, suppressed)

            if not reachable:
                state["failure_count"] = state["failure_count"] + 1
                logged_at = state["logged_at"]
                if logged_at is None or was_reachable:
                    # First failure ever, or a failure after recovery.
                    state["logged_at"] = now
                    state["down_since"] = now
                    return (UPSTREAM_UNREACHABLE, 0)
                # Still down: decide whether this call itself logs.
                if interval <= 0:
                    # Still-down periodic logging disabled.
                    return None
                if (now - logged_at) >= interval:
                    state["logged_at"] = now
                    suppressed = state["suppressed"]
                    state["suppressed"] = 0
                    down_since = state["down_since"]
                    if down_since is not None:
                        state["down_time"] = now - down_since
                    return (UPSTREAM_STILL_DOWN, suppressed)
                state["suppressed"] = state["suppressed"] + 1
                return None

            return None

    def snapshot(self) -> dict[tuple[str, str], dict[str, object]]:
        """Return a copy of the current per-upstream state (for tests)."""
        with self._lock:
            return {key: dict(state) for key, state in self._states.items()}
