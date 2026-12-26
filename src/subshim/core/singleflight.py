"""Coalesce concurrent identical read-only provider metadata calls.

The singleflight group holds only in-flight calls: results and failures are
never cached after completion, so every later call starts a fresh provider
request. Waiters are shielded from each other's cancellation and timeouts.

The negative TTL cache (B3) is consulted before each allowlisted metadata
call: a cached definitive miss short-circuits the provider call entirely.
Definitive misses (``None`` or empty collection) are recorded after a
successful call; transient errors (timeouts, 5xx, 429, 401/403,
cancellations, circuit-breaker fail-fast) propagate and are never cached.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable, Hashable, Mapping
from collections.abc import Set as AbstractSet
from functools import partial
from typing import TYPE_CHECKING, Any, TypeVar, cast

from subshim.core.circuit_breaker import CircuitOpenError, call_provider
from subshim.core.metadata_allowlist import (
    NEGATIVE_CACHE_OPERATIONS,
    SINGLEFLIGHT_OPERATIONS,
)
from subshim.core.metrics import get_metrics
from subshim.core.negative_cache import NegativeTTLCache

logger = logging.getLogger("subshim.core.singleflight")

if TYPE_CHECKING:
    from subshim.core.provider import MusicProvider

_T = TypeVar("_T")
_Key = tuple[str, str, Hashable, Hashable]

#: Shared metadata negative cache, resolved lazily from settings.
_negative_cache: NegativeTTLCache | None = None

#: Operations whose "definitive miss" is ``None``.
_SCALAR_MISS_OPS = frozenset(
    {
        "get_track",
        "get_album",
        "get_artist",
        "get_playlist",
        "get_lyrics",
        "get_library_last_modified",
    }
)

#: Operations whose "definitive miss" is an empty collection/list result.
_EMPTY_MISS_OPS = frozenset(
    {
        "search",
        "search_all",
        "search_page",
        "get_all_artists",
        "get_album_list",
        "get_album_list_by_year",
        "get_random_songs",
        "get_songs_by_genre",
        "get_similar_songs",
        "get_playlists",
        "get_starred",
        "get_starred_all",
    }
)


def _empty_miss_result(operation: str) -> Any:
    """Return the empty-result sentinel for a list-valued operation.

    Used so a cached miss is indistinguishable from a real empty result
    without the caller having to distinguish cached vs. fresh.
    """
    if operation == "search_page":
        from subshim.core.provider import SearchResult

        return SearchResult()
    if operation in {"get_starred", "get_starred_all"}:
        from subshim.core.provider import SearchResult

        return SearchResult()
    return []


def _is_definitive_miss(operation: str, result: Any) -> bool:
    """Decide whether a provider result is a definitive negative outcome.

    Scalar-returning operations miss with ``None``; list-returning operations
    miss with an empty collection. Anything else (a non-empty list, a
    populated SearchResult, etc.) is a positive result and must not be cached
    as a miss.
    """
    if operation in _SCALAR_MISS_OPS:
        return result is None
    if operation in _EMPTY_MISS_OPS:
        if operation == "search_page":
            from subshim.core.provider import SearchResult

            if isinstance(result, SearchResult):
                return not result.tracks and not result.artists and not result.albums
            return False
        if operation in {"get_starred", "get_starred_all"}:
            from subshim.core.provider import SearchResult

            if isinstance(result, SearchResult):
                return not result.tracks and not result.artists and not result.albums
            return False
        if isinstance(result, (list, tuple)):
            return len(result) == 0
        return False
    return False


def _freeze(value: object) -> Hashable:
    """Turn a call argument into a deterministic, hashable key component."""
    if value is None or isinstance(value, (str, bytes, int, float, bool)):
        return ("scalar", type(value).__name__, cast(Hashable, value))
    if isinstance(value, Mapping):
        items = sorted(
            ((_freeze(key), _freeze(item)) for key, item in value.items()),
            key=lambda pair: repr(pair[0]),
        )
        return ("mapping", tuple(items))
    if isinstance(value, (list, tuple)):
        return ("sequence", tuple(_freeze(item) for item in value))
    if isinstance(value, (set, frozenset)):
        return ("set", frozenset(_freeze(item) for item in value))
    try:
        hash(value)
    except TypeError:
        return ("repr", repr(value))
    return ("value", value)


def _cache_key(operation: str, provider_id: str, args: tuple[object, ...]) -> str:
    """Build a deterministic cache key from operation + provider + positional args.

    Only positional args are hashed into the key; keyword args are excluded to
    avoid leaking secrets/credentials through the cache key (a parameter named
    like ``token``/``password``/``secret`` would otherwise appear verbatim in
    the key). Provider identity and operation name are included verbatim so
    misses are isolated across providers and operations.
    """
    digest = hashlib.sha256(repr(tuple(_freeze(a) for a in args)).encode()).hexdigest()[
        :24
    ]
    return f"metadata:{operation}:{provider_id}:{digest}"


def _resolve_negative_cache() -> NegativeTTLCache | None:
    """Lazily resolve the shared negative cache from settings."""
    global _negative_cache
    if _negative_cache is not None:
        return _negative_cache
    try:
        from subshim.core.config import get_settings

        settings = get_settings()
    except RuntimeError:
        return None
    nc = settings.negative_cache
    if nc.ttl_seconds <= 0:
        return None
    _negative_cache = NegativeTTLCache(
        ttl_seconds=nc.ttl_seconds,
        max_entries=nc.max_entries,
    )
    return _negative_cache


class Singleflight:
    """In-flight coalescing for allowlisted metadata operations.

    ``on_join`` is an optional hook: it is called with the operation name
    whenever a caller joins an existing in-flight call (never for the leading
    caller or for uncoalesced operations). Coalesced followers also increment
    ``subshim_singleflight_coalesced_total`` regardless of whether the hook is
    set, so a default ``ProviderRegistry``-owned group records them too.
    """

    def __init__(
        self,
        *,
        operations: AbstractSet[str] | None = None,
        on_join: Callable[[str], None] | None = None,
    ) -> None:
        self._operations = (
            SINGLEFLIGHT_OPERATIONS if operations is None else frozenset(operations)
        )
        self.on_join = on_join
        self._inflight: dict[_Key, asyncio.Future[Any]] = {}
        self._shutting_down: bool = False

    @property
    def inflight_count(self) -> int:
        """Number of provider calls currently in flight."""
        return len(self._inflight)

    def shutdown(self) -> None:
        """Mark singleflight as shut down and cancel all in-flight calls.

        After this, ``run()`` rejects new calls. Cancelled in-flight futures
        are removed from the registry; their awaiters will receive
        ``asyncio.CancelledError``.
        """
        self._shutting_down = True
        for future in list(self._inflight.values()):
            if not future.done():
                future.cancel()
        self._inflight.clear()

    async def run(
        self,
        operation: str,
        *,
        provider_id: str,
        args: tuple[object, ...] = (),
        kwargs: Mapping[str, object] | None = None,
        call: Callable[[], Awaitable[_T]],
    ) -> _T:
        """Await one call, sharing an existing identical in-flight call."""
        if self._shutting_down:
            raise asyncio.CancelledError("singleflight is shut down")
        if operation not in self._operations:
            return await call()
        key: _Key = (
            operation,
            provider_id,
            _freeze(args),
            _freeze(dict(kwargs) if kwargs is not None else {}),
        )
        future = self._inflight.get(key)
        if future is None or future.done():
            future = asyncio.ensure_future(call())
            self._inflight[key] = future
            future.add_done_callback(partial(self._cleanup, key))
        else:
            if self.on_join is not None:
                self.on_join(operation)
            try:
                metrics = get_metrics()
                if metrics.enabled:
                    metrics.record_singleflight_coalesced(operation=operation)
            except Exception:  # pragma: no cover - metrics never affect behavior
                logger.debug("singleflight_metrics_failed", exc_info=True)
        return cast(_T, await asyncio.shield(future))

    def _cleanup(self, key: _Key, future: asyncio.Future[Any]) -> None:
        if self._inflight.get(key) is future:
            del self._inflight[key]
        if not future.cancelled():
            # Retrieve the exception so a failed shared call does not produce
            # an "exception was never retrieved" warning after waiters handled it.
            _ = future.exception()


def _singleflight_for(registry: object | None) -> Singleflight | None:
    if registry is None:
        return None
    candidate = getattr(registry, "singleflight", None)
    return candidate if isinstance(candidate, Singleflight) else None


async def call_metadata(
    registry: object | None,
    provider: MusicProvider,
    operation: str,
    *args: object,
    **kwargs: object,
) -> Any:
    """Call a provider metadata operation through singleflight and breaker.

    Falls back to a direct call when the registry has no real Singleflight
    instance (for example a mocked registry in legacy tests).  Breaker
    admission runs inside the shared leader call so one coalesced call does at
    most one admission and followers never touch breaker state.

    A cached definitive miss short-circuits the provider call entirely.
    """
    return await call_metadata_timed(
        registry, provider, operation, *args, timeout=None, **kwargs
    )


async def call_metadata_timed(
    registry: object | None,
    provider: MusicProvider,
    operation: str,
    *args: object,
    timeout: float | None,
    **kwargs: object,
) -> Any:
    """Metadata call with a provider-level timeout inside breaker admission.

    Consults the negative cache before the provider call and records
    definitive misses afterward. Only allowlisted operations (from
    ``NEGATIVE_CACHE_OPERATIONS``) are cached; anything else passes straight
    through to the breaker/provider.
    """
    singleflight = _singleflight_for(registry)

    def _call() -> Awaitable[Any]:
        if singleflight is None:
            return call_provider(
                registry, provider, operation, *args, timeout=timeout, **kwargs
            )
        return singleflight.run(
            operation,
            provider_id=str(getattr(provider, "id", "")),
            args=args,
            kwargs=kwargs,
            call=lambda: call_provider(
                registry, provider, operation, *args, timeout=timeout, **kwargs
            ),
        )

    if operation not in NEGATIVE_CACHE_OPERATIONS:
        return await _call()

    cache = _resolve_negative_cache()
    if cache is None:
        return await _call()

    provider_id = str(getattr(provider, "id", ""))
    key = _cache_key(operation, provider_id, args)
    if cache.get(key):
        # Cached definitive miss: short-circuit without touching the provider.
        try:
            metrics = get_metrics()
            if metrics.enabled:
                metrics.record_cache_hit(cache="negative", operation=operation)
        except Exception:  # pragma: no cover - metrics never affect behavior
            logger.debug("cache_hit_metrics_failed", exc_info=True)
        return None if operation in _SCALAR_MISS_OPS else _empty_miss_result(operation)

    try:
        metrics = get_metrics()
        if metrics.enabled:
            metrics.record_cache_miss(cache="negative", operation=operation)
    except Exception:  # pragma: no cover - metrics never affect behavior
        logger.debug("cache_miss_metrics_failed", exc_info=True)

    try:
        result = await _call()
    except CircuitOpenError:
        # B5 fail-fast path: never populate the negative cache, re-raise.
        raise
    except Exception:
        # Transient/uncertain failure: never populate the negative cache.
        raise

    if _is_definitive_miss(operation, result):
        cache.set(key)
    return result
