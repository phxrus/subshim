"""Bounded TTL negative cache for definitive negative outcomes.

This module re-exports the generic ``NegativeTTLCache`` from
``subshim.core.negative_cache`` so existing imports keep working. The
canonical implementation lives in ``core/negative_cache.py`` and is shared by
the lyrics service (B3) and allowlisted metadata operations.
"""

from __future__ import annotations

from subshim.core.negative_cache import NegativeTTLCache

__all__ = ["NegativeTTLCache"]
