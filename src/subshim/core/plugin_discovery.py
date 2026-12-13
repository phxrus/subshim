"""Provider discovery through entry_points with plugin API version checks.

Reads ``Provides-Extra`` from the provider package metadata **before importing
its code**, compares the declared plugin version against ``PLUGIN_API_VERSION``
and skips incompatible providers with a warning instead of crashing.

Built-in providers (shipped with core) are not version-checked — they are
compatible by definition.
"""

from __future__ import annotations

import importlib.metadata

import structlog

from subshim.core.provider import PLUGIN_API_VERSION

logger = structlog.get_logger()

_CORE_DIST_NAME = "subshim"
_PLUGIN_API_PREFIX = "subshim-plugin-api-"


def is_builtin(entry_point: importlib.metadata.EntryPoint) -> bool:
    """True if the provider is built into the core package (no version check needed)."""
    dist = entry_point.dist
    if dist is None:
        return False
    return dist.metadata.get("Name", "") == _CORE_DIST_NAME


def declared_plugin_api(
    entry_point: importlib.metadata.EntryPoint,
) -> str | None:
    """Reads the declared plugin version from ``Provides-Extra`` without importing.

    Returns the version when exactly one extra with the ``subshim-plugin-api-``
    prefix is declared. Returns ``None`` for zero or more than one such extra —
    in both cases the provider is skipped.
    """
    dist = entry_point.dist
    if dist is None:
        return None
    versions: list[str] = []
    for extra in dist.metadata.get_all("Provides-Extra") or []:
        if extra.startswith(_PLUGIN_API_PREFIX):
            versions.append(extra[len(_PLUGIN_API_PREFIX) :])
    if len(versions) == 1:
        return versions[0]
    return None


def classify_entry_point(
    entry_point: importlib.metadata.EntryPoint,
) -> tuple[bool, str | None, str | None]:
    """Classifies a provider entry point.

    Returns ``(is_builtin, declared_plugin_api, skip_reason)``.
    ``skip_reason`` is ``None`` when the provider passes the check;
    otherwise it is one of ``no_plugin_api_extra``, ``multiple_plugin_api_extra``,
    ``version_mismatch``.
    """
    if is_builtin(entry_point):
        return True, None, None
    declared = declared_plugin_api(entry_point)
    if declared is None:
        dist = entry_point.dist
        extras = (
            dist.metadata.get_all("Provides-Extra") or [] if dist is not None else []
        )
        version_extras = [e for e in extras if e.startswith(_PLUGIN_API_PREFIX)]
        reason: str
        if len(version_extras) == 0:
            reason = "no_plugin_api_extra"
        else:
            reason = "multiple_plugin_api_extra"
        return False, None, reason
    if declared != PLUGIN_API_VERSION:
        return False, declared, "version_mismatch"
    return False, declared, None


def discover_entry_points() -> list[importlib.metadata.EntryPoint]:
    """Returns provider entry points that pass the compatibility check.

    Built-in providers pass without a version check. Community providers
    must declare exactly one extra ``subshim-plugin-api-<PLUGIN_API_VERSION>``.
    On a mismatch or a missing extra the provider is skipped with a warning.
    """
    discovered: list[importlib.metadata.EntryPoint] = []
    for entry_point in importlib.metadata.entry_points(group="subshim.providers"):
        _builtin, declared, reason = classify_entry_point(entry_point)
        if reason is not None:
            logger.warning(
                "plugin_api_skipped",
                provider=entry_point.name,
                reason=reason,
                declared=declared,
                expected=PLUGIN_API_VERSION,
            )
            continue
        discovered.append(entry_point)
    return discovered
