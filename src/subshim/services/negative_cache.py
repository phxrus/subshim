"""Bounded TTL negative cache for lookups that returned nothing.

Stores only "this key missed" markers, never positive results. Used by the
lyrics service so a track without lyrics is not requested from LRCLIB on
every playback; the helper is deliberately generic so later negative-cache
users can share it.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Callable


class NegativeTTLCache:
    """Bounded in-memory set of keys that recently produced a miss.

    Entries expire after ``ttl_seconds``; ``ttl_seconds <= 0`` disables the
    cache (nothing is recorded, lookups always miss). When ``max_entries`` is
    reached the oldest recorded key is evicted.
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

    def is_negative(self, key: str) -> bool:
        """Return True when ``key`` missed and its TTL has not expired."""
        if self._ttl_seconds <= 0:
            return False
        expires_at = self._entries.get(key)
        if expires_at is None:
            return False
        if self._clock() >= expires_at:
            del self._entries[key]
            return False
        return True

    def record_miss(self, key: str) -> None:
        """Remember that ``key`` missed for ``ttl_seconds``."""
        if self._ttl_seconds <= 0 or self._max_entries <= 0:
            return
        self._entries.pop(key, None)
        while len(self._entries) >= self._max_entries:
            self._entries.popitem(last=False)
        self._entries[key] = self._clock() + self._ttl_seconds

    def clear(self) -> None:
        """Drop every cached miss."""
        self._entries.clear()

    def __len__(self) -> int:
        return len(self._entries)
