"""Coalesce concurrent identical read-only provider metadata calls.

The singleflight group holds only in-flight calls: results and failures are
never cached after completion, so every later call starts a fresh provider
request. Waiters are shielded from each other's cancellation and timeouts.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Hashable, Mapping
from collections.abc import Set as AbstractSet
from functools import partial
from typing import TYPE_CHECKING, Any, TypeVar, cast

from subshim.core.circuit_breaker import call_provider
from subshim.core.metadata_allowlist import SINGLEFLIGHT_OPERATIONS

if TYPE_CHECKING:
    from subshim.core.provider import MusicProvider

_T = TypeVar("_T")
_Key = tuple[str, str, Hashable, Hashable]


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


class Singleflight:
    """In-flight coalescing for allowlisted metadata operations.

    ``on_join`` is an optional hook used by later metrics work: it is called
    with the operation name whenever a caller joins an existing in-flight call
    (never for the leading caller or for uncoalesced operations).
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

    @property
    def inflight_count(self) -> int:
        """Number of provider calls currently in flight."""
        return len(self._inflight)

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
        elif self.on_join is not None:
            self.on_join(operation)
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
    """Metadata call with a provider-level timeout inside breaker admission."""
    singleflight = _singleflight_for(registry)
    if singleflight is None:
        return await call_provider(
            registry, provider, operation, *args, timeout=timeout, **kwargs
        )
    return await singleflight.run(
        operation,
        provider_id=str(getattr(provider, "id", "")),
        args=args,
        kwargs=kwargs,
        call=lambda: call_provider(
            registry, provider, operation, *args, timeout=timeout, **kwargs
        ),
    )
