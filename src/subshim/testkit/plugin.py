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

import asyncio
import copy
import importlib.metadata
import inspect
import json
import pathlib
from collections.abc import Awaitable, Callable
from typing import Any, cast

import pytest

from subshim.core.enricher import (
    ENRICHER_CAPABILITY_MAP,
    ENRICHER_FEATURES,
    ENRICHER_PATCH_KEYS,
    AudioSource,
    EnricherProvider,
    MetadataPatch,
    check_enricher_capabilities,
    select_enrichers_for_audio,
)
from subshim.core.models import Quality, Track

# testkit imports CAPABILITY_METHOD_MAP and ProviderFeature from core;
# it never redefines them.
from subshim.core.provider import CAPABILITY_METHOD_MAP, MusicProvider, ProviderFeature
from subshim.testkit.conformance_plugin import (
    pytest_addoption,
    pytest_collection_modifyitems,
)

# The six stage labels a manifest may carry. A manifest without `stage`
# defaults to "stable": the provider is actively maintained and bugs are
# fixed on a normal cadence.
MANIFEST_STAGE_LABELS = frozenset(
    {"stable", "beta", "experimental", "deprecated", "unmaintained", "internal"}
)
DEFAULT_MANIFEST_STAGE = "stable"

__all__ = [
    "CAPABILITY_METHOD_MAP",
    "ENRICHER_CAPABILITY_MAP",
    "ENRICHER_FEATURES",
    "check_capabilities",
    "check_capability_methods",
    "check_cover_art",
    "check_delete",
    "check_enricher_close",
    "check_enricher_contract",
    "check_enricher_enrich",
    "check_enricher_requires_audio",
    "check_get_track_idempotent",
    "check_lossless_fallback",
    "check_manifest",
    "check_search",
    "check_stream",
    "check_write",
    "enricher_class",
    "provider_class",
    "pytest_addoption",
    "pytest_collection_modifyitems",
]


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


def _resolve_enricher_class(
    name: str | type[EnricherProvider],
) -> type[EnricherProvider]:
    """Resolve an enricher class from an entry point name or return a class directly."""
    if isinstance(name, type):
        return name
    eps = importlib.metadata.entry_points(group="subshim.enrichers")
    for ep in eps:
        if ep.name == name:
            return cast(type[EnricherProvider], ep.load())
    raise pytest.fail(f"enricher_class: no entry point {name!r} in subshim.enrichers")


@pytest.fixture
def enricher_class(request: pytest.FixtureRequest) -> type[EnricherProvider]:
    """Resolve the enricher class under test from the installed entry point.

    When parametrized with a string, that string is treated as a
    ``subshim.enrichers`` entry point name. When parametrized with a class,
    the class is returned directly (useful for stub enrichers in tests of the
    testkit itself). Without a parameter, a single installed enricher is used.
    """
    try:
        param = request.param
    except AttributeError:
        param = None
    if param is None:
        eps = list(importlib.metadata.entry_points(group="subshim.enrichers"))
        if len(eps) == 1:
            return cast(type[EnricherProvider], eps[0].load())
        pytest.fail(
            "enricher_class: no enricher name specified and "
            f"{len(eps)} enrichers installed; "
            "use @pytest.mark.parametrize('enricher_class', [...], indirect=True)"
        )
    return _resolve_enricher_class(param)


def _provider_name(cls: type[MusicProvider]) -> str:
    return getattr(cls, "id", cls.__name__)


def _skip_when_transportless(
    name: str,
    method: str,
    cls: type[MusicProvider],
    instance: MusicProvider | None,
) -> None:
    """Skip the check when a real instance is used and the provider declares
    no transport (W2: remote providers are judged only through a fixture).

    When called without an instance (bare ``object.__new__``, as in the
    testkit's own tests) nothing is skipped: those stubs exercise the check
    logic directly and must not be transport-gated.
    """
    if instance is None:
        return
    if getattr(cls, "transport", None) is not None:
        return
    pytest.skip(
        f"{name}: {method} check skipped: {name} declares no transport; "
        "remote providers are judged only through a provider-supplied "
        "transport or recorded responses, so network checks skip rather "
        "than call the live service with an empty config (W2)"
    )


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
        method_names = CAPABILITY_METHOD_MAP.get(cap, [])
        if not method_names:
            raise AssertionError(
                f"{name}: capability {cap.value} has no mapped method "
                "in CAPABILITY_METHOD_MAP"
            )
        missing = [mn for mn in method_names if mn not in cls.__dict__]
        if missing:
            raise AssertionError(
                f"{name}: declared capability {cap.value} requires method(s) "
                f"{missing!r}, but provider does not implement them"
            )


def check_capability_methods(
    cls: type[MusicProvider],
    *,
    instance: MusicProvider | None = None,
) -> None:
    """Every declared capability maps to a method the provider implements.

    ``CAPABILITY_METHOD_MAP`` names the method a capability is probed through,
    so a declared capability whose entry is missing, does not resolve to a
    callable, or only reaches the ``MusicProvider`` base default is a
    conformance failure that names both, not a skip (deviation D3 in
    ``docs/provider-calibration.md``).
    """
    name = _provider_name(cls)
    provider = instance if instance is not None else object.__new__(cls)
    for cap in sorted(getattr(cls, "capabilities", None) or ()):
        method_names = CAPABILITY_METHOD_MAP.get(cap, [])
        if not method_names:
            raise AssertionError(
                f"{name}: capability {cap.value!r} maps to no method in "
                "CAPABILITY_METHOD_MAP"
            )
        for method_name in method_names:
            method = getattr(provider, method_name, None)
            if method is None:
                raise AssertionError(
                    f"{name}: capability {cap.value!r} maps to {method_name!r}, "
                    "which the provider does not have"
                )
            if not callable(method):
                raise AssertionError(
                    f"{name}: capability {cap.value!r} maps to {method_name!r}, "
                    "which is not callable on the provider"
                )
            if not any(
                method_name in base.__dict__
                for base in type(provider).__mro__
                if base is not MusicProvider
            ):
                raise AssertionError(
                    f"{name}: capability {cap.value!r} maps to {method_name!r}, "
                    "which only the MusicProvider base defines"
                )


def check_search(
    cls: type[MusicProvider],
    *,
    instance: MusicProvider | None = None,
    query: str = "test",
    limit: int = 1,
) -> None:
    """search returns a list of Track and every required Track field is
    present and non-empty where the contract requires it.

    ``instance`` is an optional constructed provider; without it the check
    runs against a bare ``object.__new__`` instance as before. ``query`` and
    ``limit`` override the sentinel call arguments.
    """
    name = _provider_name(cls)
    if not hasattr(cls, "search"):
        raise AssertionError(f"{name}: provider does not implement 'search' method")
    _skip_when_transportless(name, "search", cls, instance)
    provider = instance if instance is not None else object.__new__(cls)
    import asyncio

    async def _run() -> Any:
        return await provider.search(query, limit=limit)

    try:
        result = asyncio.run(_run())
    except Exception as exc:  # noqa: BLE001 - conformance harness must report, not crash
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
                    f"{name}: search() result[{i}] Track.{field_name} "
                    "is empty or missing"
                )


def check_get_track_idempotent(
    cls: type[MusicProvider],
    *,
    instance: MusicProvider | None = None,
    track_id: str = "test-id",
) -> None:
    """get_track is idempotent: two calls with the same id return equal results.

    ``instance`` is an optional constructed provider; without it the check
    runs against a bare ``object.__new__`` instance as before. ``track_id``
    overrides the sentinel id.
    """
    name = _provider_name(cls)
    if not hasattr(cls, "get_track"):
        raise AssertionError(f"{name}: provider does not implement 'get_track' method")
    _skip_when_transportless(name, "get_track", cls, instance)
    provider = instance if instance is not None else object.__new__(cls)
    import asyncio

    async def _run() -> Any:
        first = await provider.get_track(track_id)
        second = await provider.get_track(track_id)
        return first, second

    try:
        first, second = asyncio.run(_run())
    except Exception as exc:  # noqa: BLE001 - conformance harness must report, not crash
        raise AssertionError(
            f"{name}: get_track() raised {type(exc).__name__}: {exc}"
        ) from exc
    if first != second:
        raise AssertionError(
            f"{name}: get_track({track_id!r}) is not idempotent; "
            f"two calls returned different results: {first!r} != {second!r}"
        )


def check_stream(
    cls: type[MusicProvider],
    *,
    instance: MusicProvider | None = None,
    track_id: str = "test-id",
) -> None:
    """stream returns an async iterator.

    ``instance`` is an optional constructed provider; without it the check
    runs against a bare ``object.__new__`` instance as before. ``track_id``
    overrides the sentinel id.
    """
    name = _provider_name(cls)
    if not hasattr(cls, "open_stream"):
        raise AssertionError(
            f"{name}: provider does not implement 'open_stream' method"
        )
    _skip_when_transportless(name, "open_stream", cls, instance)
    provider = instance if instance is not None else object.__new__(cls)
    import asyncio

    async def _run() -> Any:
        return await provider.open_stream(track_id)

    try:
        result = asyncio.run(_run())
    except Exception as exc:  # noqa: BLE001 - conformance harness must report, not crash
        raise AssertionError(
            f"{name}: open_stream() raised {type(exc).__name__}: {exc}"
        ) from exc
    if not (hasattr(result, "__aiter__") and hasattr(result, "__anext__")):
        raise AssertionError(
            f"{name}: open_stream() must return an async iterator "
            f"(__aiter__/__anext__), got {type(result).__name__}"
        )


def check_lossless_fallback(
    cls: type[MusicProvider],
    *,
    instance: MusicProvider | None = None,
    track_id: str = "test-id",
) -> None:
    """Quality.LOSSLESS is a request, not a mandate.

    The provider calls ``open_stream(track_id, quality=Quality.LOSSLESS)`` and
    must return a handle whose ``content_type`` is a non-empty string without
    raising. A provider with a lossless stream signals it via ``content_type``
    (e.g. ``audio/flac``); a provider without one falls back to the best
    available stream instead of raising ``UnsupportedOperation`` /
    ``NotImplementedError``.
    """
    name = _provider_name(cls)
    if not hasattr(cls, "open_stream"):
        raise AssertionError(
            f"{name}: provider does not implement 'open_stream' method"
        )
    _skip_when_transportless(name, "open_stream", cls, instance)
    provider = instance if instance is not None else object.__new__(cls)
    import asyncio

    async def _run() -> Any:
        handle = await provider.open_stream(track_id, quality=Quality.LOSSLESS)
        close = getattr(handle, "close", None)
        if callable(close):
            await close()
        return handle

    try:
        handle = asyncio.run(_run())
    except Exception as exc:  # noqa: BLE001 - conformance harness must report, not crash
        raise AssertionError(
            f"{name}: open_stream(quality=LOSSLESS) raised {type(exc).__name__}: {exc}"
        ) from exc
    content_type = getattr(handle, "content_type", None)
    if not isinstance(content_type, str) or not content_type:
        raise AssertionError(
            f"{name}: open_stream(quality=LOSSLESS) returned content_type "
            f"{content_type!r}; expected a non-empty string"
        )


def check_cover_art(
    cls: type[MusicProvider],
    *,
    instance: MusicProvider | None = None,
    cover_id: str = "test-id",
) -> None:
    """cover_art returns bytes | None.

    ``instance`` is an optional constructed provider; without it the check
    runs against a bare ``object.__new__`` instance as before. ``cover_id``
    overrides the sentinel id.
    """
    name = _provider_name(cls)
    if not hasattr(cls, "get_cover"):
        raise AssertionError(f"{name}: provider does not implement 'get_cover' method")
    _skip_when_transportless(name, "get_cover", cls, instance)
    provider = instance if instance is not None else object.__new__(cls)
    import asyncio

    async def _run() -> Any:
        return await provider.get_cover(cover_id)

    try:
        result = asyncio.run(_run())
    except Exception as exc:  # noqa: BLE001 - conformance harness must report, not crash
        raise AssertionError(
            f"{name}: get_cover() raised {type(exc).__name__}: {exc}"
        ) from exc
    if result is not None and not isinstance(result, (bytes, bytearray, memoryview)):
        raise AssertionError(
            f"{name}: get_cover() must return bytes | None, got {type(result).__name__}"
        )


def check_write(
    cls: type[MusicProvider],
    *,
    instance: MusicProvider,
    track_id: str,
    data: bytes = b"conformance-write",
) -> None:
    """WRITE replaces a track's bytes: read them back and compare (ADR-0014)."""
    name = _provider_name(cls)
    _skip_when_transportless(name, "write", cls, instance)
    import asyncio

    async def _run() -> bytes:
        await instance.write_track(track_id, data)
        handle = await instance.open_stream(track_id)
        return b"".join([chunk async for chunk in handle])

    try:
        read_back = asyncio.run(_run())
    except Exception as exc:  # noqa: BLE001 - report, do not crash the harness
        raise AssertionError(
            f"{name}: WRITE raised {type(exc).__name__}: {exc}"
        ) from exc
    if read_back != data:
        raise AssertionError(
            f"{name}: WRITE did not replace {track_id!r}: wrote {len(data)} "
            f"byte(s), read {len(read_back)} byte(s)"
        )


def check_delete(
    cls: type[MusicProvider],
    *,
    instance: MusicProvider,
    track_id: str,
    list_tracks: Callable[[], Awaitable[list[Track]]],
) -> None:
    """DELETE removes a track from the provider's listing, idempotently.

    ``list_tracks`` is the provider's own listing; a second delete must not
    raise (ADR-0014).
    """
    name = _provider_name(cls)
    _skip_when_transportless(name, "delete", cls, instance)
    import asyncio

    async def _run() -> list[Track]:
        await instance.delete_track(track_id)
        after = await list_tracks()
        await instance.delete_track(track_id)  # a second delete must not raise
        return after

    try:
        after = asyncio.run(_run())
    except Exception as exc:  # noqa: BLE001 - report, do not crash the harness
        raise AssertionError(
            f"{name}: DELETE raised {type(exc).__name__}: {exc}"
        ) from exc
    if any(t.id == track_id or t.id.endswith(":" + track_id) for t in after):
        raise AssertionError(f"{name}: DELETE did not remove {track_id!r}")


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
            f"{name}: manifest.json must contain a JSON object, "
            f"got {type(data).__name__}"
        )
    if "capabilities" in data:
        raise AssertionError(
            f"{name}: manifest.json must not contain a 'capabilities' key "
            f"(capabilities are declared as a class attribute per ADR 0012)"
        )
    if "stage" in data:
        stage = data["stage"]
        if not isinstance(stage, str) or stage not in MANIFEST_STAGE_LABELS:
            allowed = ", ".join(sorted(MANIFEST_STAGE_LABELS))
            raise AssertionError(
                f"{name}: manifest.json 'stage' is {stage!r}; must be one of {allowed}"
            )
    # A manifest without 'stage' defaults to DEFAULT_MANIFEST_STAGE
    # ("stable"): the provider is actively maintained and bugs are fixed
    # on a normal cadence.


# --- Enricher conformance checks ------------------------------------------ #


def _enricher_name(cls: type[EnricherProvider]) -> str:
    return str(getattr(cls, "id", getattr(cls, "__name__", repr(cls))))


def _require_enricher_class(cls: type[EnricherProvider]) -> None:
    if not isinstance(cls, type) or not issubclass(cls, EnricherProvider):
        raise AssertionError(
            f"{cls!r}: entry point must resolve to an EnricherProvider subclass"
        )


def _enricher_instance(cls: type[EnricherProvider]) -> EnricherProvider:
    name = _enricher_name(cls)
    try:
        return cls()
    except Exception as exc:  # noqa: BLE001 - conformance harness reports, not crashes
        raise AssertionError(
            f"{name}: enricher must be constructible with no arguments; "
            f"{cls.__name__}() raised {type(exc).__name__}: {exc}"
        ) from exc


def check_enricher_contract(cls: type[EnricherProvider]) -> None:
    """Validate the class-level ``EnricherProvider`` contract.

    Covers: ``EnricherProvider`` subclass, non-empty ``id``/``name``, int
    ``priority``, bool ``requires_audio``, bool ``rate_limited``, positive
    number ``refresh_interval_seconds``, and capabilities drawn from
    ``ENRICHER_FEATURES`` with every mapped method present on the class.
    """
    _require_enricher_class(cls)
    name = _enricher_name(cls)
    enricher_id = getattr(cls, "id", None)
    if not isinstance(enricher_id, str) or not enricher_id.strip():
        raise AssertionError(
            f"{name}: enricher 'id' must be a non-empty string, got {enricher_id!r}"
        )
    enricher_display_name = getattr(cls, "name", None)
    if not isinstance(enricher_display_name, str) or not enricher_display_name.strip():
        raise AssertionError(
            f"{name}: enricher 'name' must be a non-empty string, "
            f"got {enricher_display_name!r}"
        )
    priority = getattr(cls, "priority", None)
    if not isinstance(priority, int) or isinstance(priority, bool):
        raise AssertionError(
            f"{name}: enricher 'priority' must be an int, got {priority!r}"
        )
    requires_audio = getattr(cls, "requires_audio", None)
    if not isinstance(requires_audio, bool):
        raise AssertionError(
            f"{name}: enricher 'requires_audio' must be a bool, got {requires_audio!r}"
        )
    rate_limited = getattr(cls, "rate_limited", None)
    if not isinstance(rate_limited, bool):
        raise AssertionError(
            f"{name}: enricher 'rate_limited' must be a bool, got {rate_limited!r}"
        )
    refresh_interval = getattr(cls, "refresh_interval_seconds", None)
    if (
        isinstance(refresh_interval, bool)
        or not isinstance(refresh_interval, (int, float))
        or refresh_interval <= 0
    ):
        raise AssertionError(
            f"{name}: enricher 'refresh_interval_seconds' must be a positive "
            f"number, got {refresh_interval!r}"
        )
    # Core owns capability validation (subset of ENRICHER_FEATURES and mapped
    # methods from ENRICHER_CAPABILITY_MAP); the testkit imports, never
    # reimplements it.
    check_enricher_capabilities(cls)


def check_enricher_enrich(cls: type[EnricherProvider]) -> None:
    """``enrich(track, audio=...)`` returns a ``MetadataPatch``.

    The call must not mutate the input ``Track``/``AudioSource``, and the
    returned patch may populate only patch keys mapped to the enricher's
    declared capabilities (``ENRICHER_PATCH_KEYS``). A
    ``requires_audio=False`` enricher must also accept ``audio=None``.
    """
    _require_enricher_class(cls)
    name = _enricher_name(cls)
    enricher = _enricher_instance(cls)
    track = Track(
        id="conformance:track-1",
        provider="conformance",
        title="Conformance Track",
        artist="Conformance Artist",
    )
    audio = AudioSource()
    audio.track_id = track.id
    audio.local_path = None
    audio.content_type = None

    snapshots: list[tuple[str, Track, Track, dict[str, Any], dict[str, Any]]] = []

    async def _run() -> tuple[Any, Any, bool]:
        track_before = track.model_copy(deep=True)
        audio_before = _audio_snapshot(audio)
        with_audio = await enricher.enrich(track, audio=audio)
        snapshots.append(
            (
                "enrich(track, audio=...)",
                track_before,
                track.model_copy(deep=True),
                audio_before,
                _audio_snapshot(audio),
            )
        )
        called_without_audio = not getattr(cls, "requires_audio", False)
        without_audio = None
        if called_without_audio:
            track_before = track.model_copy(deep=True)
            audio_before = _audio_snapshot(audio)
            without_audio = await enricher.enrich(track, audio=None)
            snapshots.append(
                (
                    "enrich(track, audio=None)",
                    track_before,
                    track.model_copy(deep=True),
                    audio_before,
                    _audio_snapshot(audio),
                )
            )
        return with_audio, without_audio, called_without_audio

    try:
        with_audio, without_audio, called_without_audio = asyncio.run(_run())
    except Exception as exc:  # noqa: BLE001 - conformance harness reports, not crashes
        raise AssertionError(
            f"{name}: enrich(track, audio=...) raised {type(exc).__name__}: {exc}"
        ) from exc
    if not isinstance(with_audio, MetadataPatch):
        raise AssertionError(
            f"{name}: enrich(track, audio=...) must return MetadataPatch, "
            f"got {type(with_audio).__name__}"
        )
    if called_without_audio and not isinstance(without_audio, MetadataPatch):
        raise AssertionError(
            f"{name}: enrich(track, audio=None) must return MetadataPatch, "
            f"got {type(without_audio).__name__}"
        )
    for label, track_before, track_after, audio_before, audio_after in snapshots:
        if track_after != track_before:
            raise AssertionError(f"{name}: {label} must not mutate the input Track")
        if audio_after != audio_before:
            raise AssertionError(
                f"{name}: {label} must not mutate the input AudioSource"
            )
    _check_enricher_patch_keys(cls, name, with_audio, "enrich(track, audio=...)")
    if called_without_audio:
        _check_enricher_patch_keys(
            cls, name, without_audio, "enrich(track, audio=None)"
        )


def _audio_snapshot(audio: AudioSource) -> dict[str, Any]:
    """Return a deep snapshot of an AudioSource's public fields and state."""
    snapshot: dict[str, Any] = {
        "track_id": copy.deepcopy(getattr(audio, "track_id", None)),
        "local_path": copy.deepcopy(getattr(audio, "local_path", None)),
        "content_type": copy.deepcopy(getattr(audio, "content_type", None)),
    }
    state = getattr(audio, "__dict__", None)
    if isinstance(state, dict):
        snapshot["__dict__"] = copy.deepcopy(state)
    return snapshot


def _check_enricher_patch_keys(
    cls: type[EnricherProvider],
    name: str,
    patch: MetadataPatch,
    call: str,
) -> None:
    """Reject a patch populating keys outside the declared capabilities."""
    capabilities = getattr(cls, "capabilities", None)
    if not isinstance(capabilities, (frozenset, set, list, tuple)):
        capabilities = frozenset()
    allowed: set[str] = set()
    for capability in capabilities:
        allowed.update(ENRICHER_PATCH_KEYS.get(capability, frozenset()))
    used = set(patch.model_dump(exclude_none=True, exclude={"extra"}))
    unexpected = sorted(used - allowed)
    if unexpected:
        declared = sorted(
            str(getattr(capability, "value", capability)) for capability in capabilities
        )
        raise AssertionError(
            f"{name}: {call} returned MetadataPatch key(s) {unexpected!r} "
            f"outside declared capabilities {declared!r}; allowed patch keys "
            f"are {sorted(allowed)!r}"
        )


def check_enricher_requires_audio(cls: type[EnricherProvider]) -> None:
    """``requires_audio=True`` enrichers are skipped by core without audio."""
    _require_enricher_class(cls)
    name = _enricher_name(cls)
    requires_audio = getattr(cls, "requires_audio", None)
    if not isinstance(requires_audio, bool):
        raise AssertionError(
            f"{name}: enricher 'requires_audio' must be a bool, got {requires_audio!r}"
        )
    enricher = _enricher_instance(cls)
    selected_without_audio = select_enrichers_for_audio([enricher], None)
    expected_kept = not requires_audio
    if (enricher in selected_without_audio) != expected_kept:
        raise AssertionError(
            f"{name}: core selection without AudioSource was "
            f"{'kept' if enricher in selected_without_audio else 'skipped'}; "
            f"requires_audio={requires_audio} expects "
            f"{'kept' if expected_kept else 'skipped'}"
        )
    audio = AudioSource()
    audio.track_id = "conformance:track-1"
    audio.local_path = None
    audio.content_type = None
    if enricher not in select_enrichers_for_audio([enricher], audio):
        raise AssertionError(
            f"{name}: core drops the enricher even when an AudioSource is available"
        )


def check_enricher_close(cls: type[EnricherProvider]) -> None:
    """``close()`` is optional and idempotent: calling it twice never raises."""
    _require_enricher_class(cls)
    name = _enricher_name(cls)
    enricher = _enricher_instance(cls)
    close = getattr(enricher, "close", None)
    if not callable(close):
        raise AssertionError(
            f"{name}: optional close() hook must be callable when present"
        )

    async def _run() -> None:
        first = close()
        if inspect.isawaitable(first):
            await first
        second = close()
        if inspect.isawaitable(second):
            await second

    try:
        asyncio.run(_run())
    except Exception as exc:  # noqa: BLE001 - conformance harness reports, not crashes
        raise AssertionError(
            f"{name}: close() must be optional and idempotent; calling it "
            f"twice raised {type(exc).__name__}: {exc}"
        ) from exc
