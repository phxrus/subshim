"""Discover providers through entry_points with a plugin API version check.

Reads ``Provides-Extra`` from the provider package metadata **before importing
its code**, compares the declared plugin version with ``PLUGIN_API_VERSION`` and
skips incompatible providers with a warning instead of failing.

Built-in providers (shipped together with core) are not compared by version -
they are compatible by definition.
"""

from __future__ import annotations

import importlib.metadata
import logging
import os
import sys

from subshim.core.metrics import get_metrics
from subshim.core.provider import PLUGIN_API_VERSION

logger = logging.getLogger("subshim.core.plugin_discovery")

logger = logging.getLogger(__name__)

_CORE_DIST_NAME = "subshim"
_PLUGIN_API_PREFIX = "subshim-plugin-api-"
_PLUGINS_DIR_ENV = "SUBSHIM_PLUGINS_DIR"


def ensure_plugins_dir_on_sys_path() -> None:
    """Append ``SUBSHIM_PLUGINS_DIR`` to the end of ``sys.path`` when set.

    Unset or empty/whitespace values disable the plugins directory loader and
    leave ``sys.path`` untouched. The directory is appended (never prepended)
    so core, venv and site-packages keep import precedence, and it is added at
    most once even if it is already on ``sys.path``. A missing directory is
    tolerated: the import machinery simply ignores it.
    """
    value = os.environ.get(_PLUGINS_DIR_ENV, "").strip()
    if not value:
        return
    if value not in sys.path:
        sys.path.append(value)


def is_builtin(entry_point: importlib.metadata.EntryPoint) -> bool:
    """True if the provider ships with the core package (no version check)."""
    dist = entry_point.dist
    if dist is None:
        return False
    return dist.metadata.get("Name", "") == _CORE_DIST_NAME


def declared_plugin_api(
    entry_point: importlib.metadata.EntryPoint,
) -> str | None:
    """Read the declared plugin version from ``Provides-Extra`` without an import.

    Returns the version when exactly one extra with the ``subshim-plugin-api-``
    prefix is declared. Returns ``None`` for zero or more than one such extra -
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
    """Classify a provider entry point.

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
    """Return the provider entry points that passed the compatibility check.

    Built-in providers pass without a version check. Community providers must
    declare exactly one extra ``subshim-plugin-api-<PLUGIN_API_VERSION>``.
    When the version does not match or the extra is missing, the provider is
    skipped with a warning.
    """
    ensure_plugins_dir_on_sys_path()
    discovered: list[importlib.metadata.EntryPoint] = []
    for entry_point in importlib.metadata.entry_points(group="subshim.providers"):
        _builtin, declared, reason = classify_entry_point(entry_point)
        if reason is not None:
            logger.warning(
                "plugin_api_skipped provider=%s reason=%s declared=%s expected=%s",
                entry_point.name,
                reason,
                declared,
                PLUGIN_API_VERSION,
            )
            try:
                metrics = get_metrics()
                if metrics.enabled:
                    metrics.record_plugin_load(group="provider", state="skipped")
            except Exception:  # pragma: no cover - metrics never affect behavior
                logger.debug("plugin_metrics_failed", exc_info=True)
            continue
        discovered.append(entry_point)
        try:
            metrics = get_metrics()
            if metrics.enabled:
                metrics.record_plugin_load(group="provider", state="loaded")
        except Exception:  # pragma: no cover - metrics never affect behavior
            logger.debug("plugin_metrics_failed", exc_info=True)
        logger.info(
            "provider_discovered provider=%s declared=%s",
            entry_point.name,
            declared,
        )
    return discovered


def discover_enricher_entry_points() -> list[importlib.metadata.EntryPoint]:
    """Return the enricher entry points that passed the compatibility check.

    Built-in enrichers pass without a version check. Community enrichers must
    declare exactly one extra ``subshim-plugin-api-<PLUGIN_API_VERSION>``.
    When the version does not match or the extra is missing, the enricher is
    skipped with a warning.
    """
    ensure_plugins_dir_on_sys_path()
    discovered: list[importlib.metadata.EntryPoint] = []
    for entry_point in importlib.metadata.entry_points(group="subshim.enrichers"):
        _builtin, declared, reason = classify_entry_point(entry_point)
        if reason is not None:
            logger.warning(
                "plugin_api_skipped enricher=%s reason=%s declared=%s expected=%s",
                entry_point.name,
                reason,
                declared,
                PLUGIN_API_VERSION,
            )
            try:
                metrics = get_metrics()
                if metrics.enabled:
                    metrics.record_plugin_load(group="enricher", state="skipped")
            except Exception:  # pragma: no cover - metrics never affect behavior
                logger.debug("plugin_metrics_failed", exc_info=True)
            continue
        discovered.append(entry_point)
        try:
            metrics = get_metrics()
            if metrics.enabled:
                metrics.record_plugin_load(group="enricher", state="loaded")
        except Exception:  # pragma: no cover - metrics never affect behavior
            logger.debug("plugin_metrics_failed", exc_info=True)
        logger.info(
            "enricher_discovered enricher=%s declared=%s",
            entry_point.name,
            declared,
        )
    return discovered
