"""Generic bounded TTL negative cache for definitive negative outcomes.

Stores only "this key missed" markers, never positive results. The cache is
bounded by ``max_entries`` with LRU-style eviction (oldest recorded key is
evicted first) and is safe for concurrent access from asyncio event loops and
worker threads. ``ttl_seconds <= 0`` disables the cache entirely: no reads
or writes are recorded.

Keyed uniquely by operation + provider identity + relevant parameters so
different operations, providers, and parameter sets never collide. Secrets
must never appear in cache keys — callers pass already-hashed/normalized
values rather than raw credentials or tokens.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable

from subshim.core.metrics import get_metrics

logger = logging.getLogger("subshim.core.negative_cache")


class NegativeTTLCache:
    """Bounded TTL set of keys that recently produced a definitive miss.

    Entries expire after ``ttl_seconds``; ``ttl_seconds <= 0`` disables the
    cache (nothing is recorded, lookups always miss). When ``max_entries`` is
    reached the oldest recorded key is evicted (LRU-style eviction on
    re-record). All public methods are guarded by a lock so the cache is safe
    for concurrent asyncio and threaded callers.
    """

    def __init__(
        self,
        *,
        ttl_seconds: float,
        max_entries: int = 1024,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl_seconds = float(ttl_seconds)
        self._max_entries = int(max_entries)
        self._clock = clock
        self._entries: OrderedDict[str, float] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: str) -> bool:
        """Return ``True`` when ``key`` missed and its TTL has not expired.

        Expired entries are removed on read. Returns ``False`` for unknown
        keys, expired entries, and when the cache is disabled.
        """
        if self._ttl_seconds <= 0:
            return False
        now = self._clock()
        with self._lock:
            expires_at = self._entries.get(key)
            if expires_at is None:
                return False
            if now >= expires_at:
                del self._entries[key]
                try:
                    metrics = get_metrics()
                    if metrics.enabled:
                        metrics.set_negative_cache_entries(count=len(self._entries))
                except Exception:  # pragma: no cover - metrics never affect behavior
                    logger.debug("negative_cache_metrics_failed", exc_info=True)
                return False
            return True

    def set(self, key: str) -> None:
        """Remember that ``key`` missed for ``ttl_seconds``.

        No-op when the cache is disabled (``ttl_seconds <= 0``) or
        ``max_entries <= 0``. Re-recording an existing key refreshes its TTL
        and moves it to the end of the LRU order.
        """
        if self._ttl_seconds <= 0 or self._max_entries <= 0:
            return
        expires_at = self._clock() + self._ttl_seconds
        with self._lock:
            self._entries.pop(key, None)
            while len(self._entries) >= self._max_entries:
                self._entries.popitem(last=False)
            self._entries[key] = expires_at
        try:
            metrics = get_metrics()
            if metrics.enabled:
                metrics.set_negative_cache_entries(count=len(self._entries))
        except Exception:  # pragma: no cover - metrics never affect behavior
            logger.debug("negative_cache_metrics_failed", exc_info=True)

    # --- Backward-compatible aliases for the A3 lyrics cache API ---
    def is_negative(self, key: str) -> bool:
        """Return ``True`` when ``key`` has a cached miss within TTL.

        Alias for :meth:`get`, kept for existing callers.
        """
        return self.get(key)

    def record_miss(self, key: str) -> None:
        """Remember that ``key`` missed (alias for :meth:`set`)."""
        self.set(key)

    def invalidate(self, key: str) -> None:
        """Drop a single cached miss, if present. No-op when absent."""
        with self._lock:
            self._entries.pop(key, None)
        try:
            metrics = get_metrics()
            if metrics.enabled:
                metrics.set_negative_cache_entries(count=len(self._entries))
        except Exception:  # pragma: no cover - metrics never affect behavior
            logger.debug("negative_cache_metrics_failed", exc_info=True)

    def clear(self) -> None:
        """Drop every cached miss."""
        with self._lock:
            self._entries.clear()
        try:
            metrics = get_metrics()
            if metrics.enabled:
                metrics.set_negative_cache_entries(count=len(self._entries))
        except Exception:  # pragma: no cover - metrics never affect behavior
            logger.debug("negative_cache_metrics_failed", exc_info=True)

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)
