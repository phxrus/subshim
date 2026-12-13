"""Conformance tests for the built-in providers.

The contract comes from the testkit (``subshim.testkit.plugin``): the
``provider_class`` fixture resolves the provider from its entry point and the
``check_*`` functions own the assertions, including the capability map, which
lives in core and is imported, never reimplemented here. This file wires real
construction: the provider is built the way the service builds it (a config
dict), and the checks run against the live instance with real ids.

Run with ``uv run pytest -m conformance`` (or ``--conformance``).
"""

from __future__ import annotations

import asyncio
import inspect
import pathlib
from collections.abc import Awaitable
from dataclasses import dataclass, field
from typing import Any

import pytest

from subshim.core.provider import ProviderFeature
from subshim.testkit.plugin import (
    CAPABILITY_METHOD_MAP,
    check_capabilities,
    provider_class,
)

pytestmark = pytest.mark.conformance

# Parametrize by the testkit fixture's name; importing the fixture registers it
# with pytest, which then resolves the name at runtime.
_PROVIDER_CLASS_FIXTURE = provider_class.__name__

_BUILTIN_PROVIDERS = ["local"]

# Every declared capability is classified once. A _MUST_ANSWER capability must
# answer for the data this file provides (real ids, a sentinel query the fixture
# contains) -- the Yandex get_album case. A _MAY_BE_EMPTY one may legitimately
# answer None or []: cover art missing from a release, no playlists.
_MUST_ANSWER: frozenset[ProviderFeature] = frozenset(
    {
        ProviderFeature.SEARCH,
        ProviderFeature.GET_TRACK,
        ProviderFeature.GET_ALBUM,
        ProviderFeature.GET_ARTIST,
        ProviderFeature.STREAM,
        ProviderFeature.LIBRARY_TRACKS,
    }
)

_MAY_BE_EMPTY: frozenset[ProviderFeature] = frozenset(
    {ProviderFeature.COVER_ART, ProviderFeature.PLAYLISTS}
)


def _answers(value: Any) -> bool:
    """True when the answer carries data; False for a stub's empty answer."""
    if value is None:
        return False
    if isinstance(value, (list, tuple, set, dict)):
        return bool(value)
    return True


async def _resolve(awaitable: Awaitable[Any]) -> Any:
    """Drive an awaitable to completion so a broken method surfaces here."""
    return await awaitable


@dataclass
class _ProviderUnderTest:
    """A constructed provider plus the sample arguments its methods accept."""

    provider_class: Any
    provider: Any
    # Sample arguments per method name, keyed the way CAPABILITY_METHOD_MAP keys
    # methods: the map itself still comes from the testkit.
    method_args: dict[str, tuple[Any, ...]] = field(default_factory=dict)


# --- Real construction -----------------------------------------------------


def _make_local_provider(provider_class: Any, root: pathlib.Path) -> Any:
    (root / "Artist" / "Album").mkdir(parents=True)
    (root / "Artist" / "Album2").mkdir(parents=True)
    (root / "Artist" / "Album" / "01 Track A.mp3").write_bytes(b"\x00" * 1024)
    (root / "Artist" / "Album" / "02 Track B.mp3").write_bytes(b"\x01" * 512)
    (root / "Artist" / "Album2" / "03 Track C.flac").write_bytes(b"\x02" * 256)
    (root / "Artist" / "Album" / "cover.jpg").write_bytes(b"cover-bytes")
    return provider_class({"url": str(root)})


@pytest.fixture
def provider(provider_class: Any, tmp_path: pathlib.Path) -> Any:
    """Construct the provider under test with real configuration."""
    if provider_class.id == "local":
        return _ProviderUnderTest(
            provider_class=provider_class,
            provider=_make_local_provider(provider_class, tmp_path / "music"),
            method_args={
                "search": ("Track",),
                "get_track": ("Artist/Album/02 Track B.mp3",),
                "get_album": ("Artist/Album",),
                "get_artist": ("Artist",),
                "open_stream": ("Artist/Album/01 Track A.mp3",),
                "get_cover": ("Artist/Album",),
                "get_all_artists": (),
            },
        )
    pytest.fail(f"provider fixture has no wiring for {provider_class.id!r}")


# --- The contract checks ---------------------------------------------------


@pytest.mark.parametrize(_PROVIDER_CLASS_FIXTURE, _BUILTIN_PROVIDERS, indirect=True)
def test_conformance_capabilities(provider_class: Any) -> None:
    """capabilities is a frozenset and every declared capability maps to a method
    defined on the provider class."""
    check_capabilities(provider_class)


@pytest.mark.parametrize(_PROVIDER_CLASS_FIXTURE, _BUILTIN_PROVIDERS, indirect=True)
def test_conformance_declared_capabilities(
    provider_class: Any, provider: _ProviderUnderTest
) -> None:
    """Every declared capability is served by its mapped method on the live
    instance, with the data this file provides."""
    capabilities = provider.provider.capabilities
    unclassified = capabilities - _MUST_ANSWER - _MAY_BE_EMPTY
    assert not unclassified, (
        f"{provider_class.id}: unclassified capabilities "
        f"{sorted(capability.value for capability in unclassified)}"
    )
    for capability in sorted(capabilities, key=lambda item: item.value):
        method_name = CAPABILITY_METHOD_MAP[capability]
        assert method_name is not None, capability.value
        method = getattr(provider.provider, method_name)
        try:
            result = method(*provider.method_args.get(method_name, ()))
            if inspect.isawaitable(result):
                value: Any = asyncio.run(_resolve(result))
            else:
                value = result
        except Exception as exc:
            pytest.fail(
                f"{provider_class.id}: declared capability {capability.value} "
                f"raised {type(exc).__name__} through mapped method "
                f"{method_name!r}: {exc}"
            )
        if capability in _MUST_ANSWER:
            assert _answers(value), (
                f"{provider_class.id}: declares capability {capability.value} "
                f"but the mapped method {method_name!r} answered {value!r} for a "
                f"real id or query, which is a stub, not an empty result"
            )
