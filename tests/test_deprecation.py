"""Tests for the deprecation shim helper.

Uses a stand-in example (no real v1.0 plugin_api method is deprecated).
Proves the deprecated name still works, warns with since/removal, and stays
callable within the one-minor window.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable

import pytest

from subshim.core.deprecation import deprecated_since, shim

SINCE = "0.4.0"
REMOVAL = "0.5.0"


# --- stand-in example (not a real v1.0 plugin_api method) ---


def resolve_track_new(track_id: str) -> str:
    """New implementation: resolve a track id."""
    return f"resolved:{track_id}"


def _resolve_track_old_impl(track_id: str) -> str:
    """Old deprecated alias body."""
    return f"legacy:{track_id}"


resolve_track_old: Callable[..., object] = shim(
    _resolve_track_old_impl, resolve_track_new, since=SINCE, removal=REMOVAL
)


@deprecated_since(since=SINCE, removal=REMOVAL, replacement=resolve_track_new)
def lookup_track_old(track_id: str) -> str:
    """Old deprecated alias (decorator form)."""
    return f"legacy:{track_id}"


def test_old_name_forwards_to_new_implementation() -> None:
    """The deprecated old name still resolves through the new implementation."""
    assert resolve_track_old("track-1") == "resolved:track-1"
    assert resolve_track_old("track-2") == "resolved:track-2"


def test_old_name_emits_deprecation_warning_naming_since_and_removal() -> None:
    """Calling the deprecated name emits DeprecationWarning with since/removal."""
    with pytest.warns(DeprecationWarning) as recorded:
        resolve_track_old("track-1")
    expected_parts = [f"since {SINCE}", f"removed in {REMOVAL}"]
    actual = [str(w.message) for w in recorded]
    assert any(all(part in msg for part in expected_parts) for msg in actual), (
        f"expected warning naming {expected_parts}, got: {actual}"
    )


def test_deprecated_name_still_works_within_the_window() -> None:
    """Within the one-minor window the deprecated name is still callable.

    Not removed: calling it forwards to the new implementation and only
    warns (DeprecationWarning), never raises a removal error.
    """
    assert callable(resolve_track_old)
    assert resolve_track_old("track-1") == "resolved:track-1"
    with pytest.warns(DeprecationWarning):
        resolve_track_old("track-2")


def test_deprecated_since_decorator_forwards_to_replacement() -> None:
    """The decorator form forwards to the replacement implementation."""
    assert lookup_track_old("track-3") == "resolved:track-3"


def test_deprecated_since_decorator_emits_warning() -> None:
    """The decorator form emits DeprecationWarning naming since/removal."""
    with pytest.warns(DeprecationWarning) as recorded:
        lookup_track_old("track-3")
    assert any(
        f"since {SINCE}" in str(w.message) and f"removed in {REMOVAL}" in str(w.message)
        for w in recorded
    )


def test_shim_preserves_old_name_and_signature() -> None:
    """The shim wrapper keeps the old name and signature metadata."""
    assert resolve_track_old.__name__ == "_resolve_track_old_impl"
    sig = inspect.signature(resolve_track_old)
    assert list(sig.parameters) == ["track_id"]


def test_deprecated_since_without_replacement_warns_then_runs_original() -> None:
    """deprecated_since with replacement=None warns then runs the original body."""

    @deprecated_since(since=SINCE, removal=REMOVAL)
    def plain_old(value: int) -> int:
        return value * 2

    with pytest.warns(DeprecationWarning) as recorded:
        assert plain_old(21) == 42
    assert any(f"since {SINCE}" in str(w.message) for w in recorded)
