"""Pytest plugin for provider conformance testing (subshim-plugin-testkit).

Provides:

* ``--conformance`` option — turns the conformance suite on (skipped otherwise).
* ``provider_class`` fixture — resolves the provider class under test from the
  installed ``subshim.providers`` entry point.
* Conformance checks, each raising ``AssertionError`` with a message naming the
  provider and the concrete expectation.

testkit must import CAPABILITY_METHOD_MAP and ProviderFeature from
subshim.core.provider, never redefine them. New checks go in core first, then
testkit uses them. If a check needs a mapping core does not expose, stop and
report which one is missing instead of adding a local copy — a stale local copy
would validate against an outdated map and the tests would still pass, which is
worse than failing.
"""

from __future__ import annotations

import importlib.metadata
import json
import pathlib
from typing import Any, cast

import pytest

# testkit imports CAPABILITY_METHOD_MAP and ProviderFeature from core, never redefines them.
from subshim.core.provider import CAPABILITY_METHOD_MAP, MusicProvider, ProviderFeature
from subshim.core.models import Track

__all__ = [
    "check_capabilities",
    "check_cover_art",
    "check_get_track_idempotent",
    "check_manifest",
    "check_search",
    "check_stream",
    "provider_class",
]


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--conformance",
        action="store_true",
        default=False,
        help="Run conformance tests for providers (skipped otherwise)",
    )


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    if config.getoption("--conformance"):
        return
    skip_conformance = pytest.mark.skip(
        reason="need --conformance option to run conformance tests"
    )
    for item in items:
        if "conformance" in item.keywords:
            item.add_marker(skip_conformance)


def _resolve_provider_class(name: str | type[MusicProvider]) -> type[MusicProvider]:
    """Resolve a provider class from an entry point name or return a class directly."""
    if isinstance(name, type):
        return name
    eps = importlib.metadata.entry_points(group="subshim.providers")
    for ep in eps:
        if ep.name == name:
            return cast(type[MusicProvider], ep.load())
    raise pytest.fail(f"provider_class: no entry point {name!r} in subshim.providers")


@pytest.fixture
def provider_class(request: pytest.FixtureRequest) -> type[MusicProvider]:
    """Resolve the provider class under test from the installed entry point.

    When parametrized with a string, that string is treated as a
    ``subshim.providers`` entry point name. When parametrized with a class,
    the class is returned directly (useful for stub providers in tests of the
    testkit itself). Without a parameter, a single installed provider is used.
    """
    try:
        param = request.param
    except AttributeError:
        param = None
    if param is None:
        eps = list(importlib.metadata.entry_points(group="subshim.providers"))
        if len(eps) == 1:
            return cast(type[MusicProvider], eps[0].load())
        pytest.fail(
            "provider_class: no provider name specified and "
            f"{len(eps)} providers installed; "
            "use @pytest.mark.parametrize('provider_class', [...], indirect=True)"
        )
    return _resolve_provider_class(param)


def _provider_name(cls: type[MusicProvider]) -> str:
    return getattr(cls, "id", cls.__name__)


def _manifest_path(cls: type[MusicProvider]) -> pathlib.Path | None:
    """Locate the provider's manifest.json next to its module file."""
    module_name = getattr(cls, "__module__", None)
    if not module_name:
        return None
    try:
        module = __import__(module_name, fromlist=["_unused"])
    except ImportError:
        return None
    file_path = getattr(module, "__file__", None)
    if not file_path:
        return None
    return pathlib.Path(file_path).parent / "manifest.json"


def check_capabilities(cls: type[MusicProvider]) -> None:
    """The provider declares capabilities as frozenset[ProviderFeature] (or an
    empty set) and every declared capability maps to an implemented method via
    CAPABILITY_METHOD_MAP."""
    name = _provider_name(cls)
    capabilities = getattr(cls, "capabilities", None)
    if capabilities is None:
        raise AssertionError(
            f"{name}: provider does not declare 'capabilities' class attribute"
        )
    if not isinstance(capabilities, frozenset):
        raise AssertionError(
            f"{name}: 'capabilities' must be frozenset[ProviderFeature], "
            f"got {type(capabilities).__name__}"
        )
    for cap in capabilities:
        if not isinstance(cap, ProviderFeature):
            raise AssertionError(
                f"{name}: capability {cap!r} is not a ProviderFeature member"
            )
        method_name = CAPABILITY_METHOD_MAP.get(cap)
        if method_name is None:
            raise AssertionError(
                f"{name}: capability {cap.value} has no mapped method in CAPABILITY_METHOD_MAP"
            )
        if method_name not in cls.__dict__:
            raise AssertionError(
                f"{name}: declared capability {cap.value} requires method "
                f"{method_name!r}, but provider does not implement it"
            )


def check_search(cls: type[MusicProvider]) -> None:
    """search returns a list of Track and every required Track field is
    present and non-empty where the contract requires it."""
    name = _provider_name(cls)
    if not hasattr(cls, "search"):
        raise AssertionError(f"{name}: provider does not implement 'search' method")
    import asyncio

    async def _run() -> Any:
        instance = object.__new__(cls)
        return await instance.search("test", limit=1)

    try:
        result = asyncio.run(_run())
    except Exception as exc:  # noqa: BLE001
        raise AssertionError(
            f"{name}: search() raised {type(exc).__name__}: {exc}"
        ) from exc
    if not isinstance(result, list):
        raise AssertionError(
            f"{name}: search() must return a list[Track], got {type(result).__name__}"
        )
    for i, track in enumerate(result):
        if not isinstance(track, Track):
            raise AssertionError(
                f"{name}: search() result[{i}] is not a Track, "
                f"got {type(track).__name__}"
            )
        for field_name in ("id", "provider"):
            value = getattr(track, field_name, None)
            if not value:
                raise AssertionError(
                    f"{name}: search() result[{i}] Track.{field_name} is empty or missing"
                )


def check_get_track_idempotent(cls: type[MusicProvider]) -> None:
    """get_track is idempotent: two calls with the same id return equal results."""
    name = _provider_name(cls)
    if not hasattr(cls, "get_track"):
        raise AssertionError(f"{name}: provider does not implement 'get_track' method")
    import asyncio

    async def _run() -> Any:
        instance = object.__new__(cls)
        first = await instance.get_track("test-id")
        second = await instance.get_track("test-id")
        return first, second

    try:
        first, second = asyncio.run(_run())
    except Exception as exc:  # noqa: BLE001
        raise AssertionError(
            f"{name}: get_track() raised {type(exc).__name__}: {exc}"
        ) from exc
    if first != second:
        raise AssertionError(
            f"{name}: get_track('test-id') is not idempotent; "
            f"two calls returned different results: {first!r} != {second!r}"
        )


def check_stream(cls: type[MusicProvider]) -> None:
    """stream returns an async iterator."""
    name = _provider_name(cls)
    if not hasattr(cls, "open_stream"):
        raise AssertionError(
            f"{name}: provider does not implement 'open_stream' method"
        )
    import asyncio

    async def _run() -> Any:
        instance = object.__new__(cls)
        return await instance.open_stream("test-id")

    try:
        result = asyncio.run(_run())
    except Exception as exc:  # noqa: BLE001
        raise AssertionError(
            f"{name}: open_stream() raised {type(exc).__name__}: {exc}"
        ) from exc
    if not (hasattr(result, "__aiter__") and hasattr(result, "__anext__")):
        raise AssertionError(
            f"{name}: open_stream() must return an async iterator "
            f"(__aiter__/__anext__), got {type(result).__name__}"
        )


def check_cover_art(cls: type[MusicProvider]) -> None:
    """cover_art returns bytes | None."""
    name = _provider_name(cls)
    if not hasattr(cls, "get_cover"):
        raise AssertionError(f"{name}: provider does not implement 'get_cover' method")
    import asyncio

    async def _run() -> Any:
        instance = object.__new__(cls)
        return await instance.get_cover("test-id")

    try:
        result = asyncio.run(_run())
    except Exception as exc:  # noqa: BLE001
        raise AssertionError(
            f"{name}: get_cover() raised {type(exc).__name__}: {exc}"
        ) from exc
    if result is not None and not isinstance(result, (bytes, bytearray, memoryview)):
        raise AssertionError(
            f"{name}: get_cover() must return bytes | None, got {type(result).__name__}"
        )


def check_manifest(cls: type[MusicProvider]) -> None:
    """The provider's manifest.json carries static metadata only (id, name,
    version, requirements) and no capabilities key — the ADR 0012 rule."""
    name = _provider_name(cls)
    manifest_path = _manifest_path(cls)
    if manifest_path is None or not manifest_path.exists():
        return  # No manifest: nothing to check
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise AssertionError(
            f"{name}: manifest.json at {manifest_path} is not valid JSON: {exc}"
        ) from exc
    if not isinstance(data, dict):
        raise AssertionError(
            f"{name}: manifest.json must contain a JSON object, got {type(data).__name__}"
        )
    if "capabilities" in data:
        raise AssertionError(
            f"{name}: manifest.json must not contain a 'capabilities' key "
            f"(capabilities are declared as a class attribute per ADR 0012)"
        )
