"""Deprecation shims for plugin_api v1.0 methods.

A deprecated method keeps working through a shim for at least one minor
release after deprecation is announced, and may be removed only in the next
minor (see docs/plugin-api/deprecation.md).

Public API:

    deprecated_since(since, removal, replacement=None)
        Decorator. Marks the decorated callable as deprecated since ``since``
        and removable in ``removal``. Calling it emits a ``DeprecationWarning``
        naming ``since`` and ``removal`` and forwards the call to ``replacement``
        (or to the decorated callable itself when ``replacement`` is None), so
        behaviour and signature are preserved.

    shim(old, new, since, removal)
        Helper. Wraps ``old`` as a deprecated alias for ``new``: calling ``old``
        emits the warning and forwards to ``new``.

Both are stdlib-only (warnings, functools, inspect, typing).
"""

from __future__ import annotations

import functools
import inspect
import warnings
from collections.abc import Callable
from typing import Any, TypeVar

__all__ = ["deprecated_since", "shim"]

F = TypeVar("F", bound=Callable[..., object])


def deprecated_since(
    since: str,
    removal: str,
    replacement: Callable[..., object] | None = None,
) -> Callable[[F], F]:
    """Decorator marking a callable as deprecated since ``since``.

    ``removal`` names the minor version the deprecated callable may be removed
    in (one minor after ``since`` per the policy in
    docs/plugin-api/deprecation.md). Calling the decorated callable emits a
    ``DeprecationWarning`` naming ``since`` and ``removal`` and forwards to
    ``replacement`` when given, otherwise to itself. The wrapped callable keeps
    its signature, name, docstring and module metadata (``functools.wraps``).
    """

    def decorator(func: F) -> F:
        target = replacement if replacement is not None else func
        sig = inspect.signature(func)

        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            warnings.warn(
                f"{func.__qualname__} is deprecated since {since} and may be "
                f"removed in {removal}; use {target.__qualname__} instead.",
                DeprecationWarning,
                stacklevel=2,
            )
            return target(*args, **kwargs)

        wrapper.__signature__ = sig  # type: ignore[attr-defined]
        return wrapper  # type: ignore[return-value]

    return decorator


def shim(
    old: Callable[..., object],
    new: Callable[..., object],
    since: str,
    removal: str,
) -> Callable[..., object]:
    """Wrap ``old`` as a deprecated alias for ``new``.

    Calling ``old`` emits a ``DeprecationWarning`` naming ``since`` and
    ``removal`` and forwards to ``new``, preserving behaviour. ``old`` keeps
    its own name, docstring and signature metadata.
    """

    @functools.wraps(old)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        warnings.warn(
            f"{old.__qualname__} is deprecated since {since} and may be "
            f"removed in {removal}; use {new.__qualname__} instead.",
            DeprecationWarning,
            stacklevel=2,
        )
        return new(*args, **kwargs)

    wrapper.__signature__ = inspect.signature(old)  # type: ignore[attr-defined]
    return wrapper
