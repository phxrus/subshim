"""Registry of provider candidates with load isolation (epic 2.1.2).

Tracks every candidate with its fields: name, id, source, declared
plugin-api version, status, reason, error text.
A failure during import or initialization does not break startup - the
candidate is given the status ``failed`` together with the error text.
"""

from __future__ import annotations

import importlib.metadata
import logging
from dataclasses import dataclass
from enum import Enum
from typing import Any

from subshim.core.metrics import get_metrics
from subshim.core.plugin_discovery import (
    classify_entry_point,
    ensure_plugins_dir_on_sys_path,
)
from subshim.core.provider import (
    CAPABILITY_METHOD_MAP,
    PLUGIN_API_VERSION,
    ProviderFeature,
)
from subshim.core.provider import (
    ProviderRegistry as CoreProviderRegistry,
)

logger = logging.getLogger(__name__)


class ProviderCandidateStatus(str, Enum):  # noqa: UP042 - keeps Enum.__str__
    PENDING = "pending"
    LOADED = "loaded"
    FAILED = "failed"
    SKIPPED = "skipped"


@dataclass
class ProviderCandidate:
    """A candidate for registration in the provider registry.

    name      - the provider's entry point name;
    id        - provider.id after successful instantiation (None before loading);
    source    - origin: ``<distribution name>#<entry point name>``;
    declared_plugin_api - the declared version from Provides-Extra (None for built-in);
    status    - pending / loaded / failed / skipped;
    reason    - the reason for skipping/failure (None on success);
    error     - the exception text for status failed (None otherwise).
    """

    name: str
    id: str | None = None
    source: str | None = None
    declared_plugin_api: str | None = None
    declared_capabilities: list[ProviderFeature] | None = None
    status: ProviderCandidateStatus = ProviderCandidateStatus.PENDING
    reason: str | None = None
    error: str | None = None


class ProviderCandidateRegistry:
    """Registry of provider candidates with load isolation."""

    def __init__(self) -> None:
        self._candidates: dict[str, ProviderCandidate] = {}

    def candidates(self) -> list[ProviderCandidate]:
        """All candidates in registration order."""
        return list(self._candidates.values())

    def get(self, name: str) -> ProviderCandidate | None:
        """The candidate for an entry point name."""
        return self._candidates.get(name)

    def register_candidate(self, candidate: ProviderCandidate) -> None:
        """Register a candidate (overwrites by name)."""
        self._candidates[candidate.name] = candidate

    async def load_discovered(
        self,
        core_registry: CoreProviderRegistry,
        settings: Any,
    ) -> None:
        """Load all discovered candidates with error isolation.

        For every entry point of the ``subshim.providers`` group a
        ProviderCandidate is created with the fields name, id, source,
        declared plugin-api version, status, reason. Built-in candidates
        and those whose version passed the check are instantiated; an
        exception during import or initialization does not break startup -
        the candidate is given the status ``failed`` with the error text.
        """
        from subshim.api.main import canonical_provider_type

        ensure_plugins_dir_on_sys_path()
        for entry_point in importlib.metadata.entry_points(group="subshim.providers"):
            is_builtin_flag, declared, reason = classify_entry_point(entry_point)
            dist = entry_point.dist
            dist_name = dist.metadata.get("Name") if dist is not None else None
            source = f"{dist_name or 'unknown'}#{entry_point.name}"

            candidate = ProviderCandidate(
                name=entry_point.name,
                source=source,
                declared_plugin_api=declared,
                status=ProviderCandidateStatus.PENDING,
            )
            self.register_candidate(candidate)

            if reason is not None:
                candidate.status = ProviderCandidateStatus.SKIPPED
                candidate.reason = reason
                logger.warning(
                    "provider_skipped provider=%s reason=%s declared=%s expected=%s",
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

            try:
                provider_class = entry_point.load()
                upstream_config = next(
                    (
                        u
                        for u in settings.upstreams
                        if canonical_provider_type(u.type) == entry_point.name
                    ),
                    None,
                )
                if upstream_config is None:
                    candidate.status = ProviderCandidateStatus.SKIPPED
                    candidate.reason = "no_config"
                    # An installed provider without a matching upstream is
                    # normal (for example a built-in beside one configured
                    # upstream, or a defaults-only start). Keep it at debug so
                    # startup logs do not warn for every unconfigured provider.
                    logger.debug(
                        "provider_unconfigured provider=%s configured_types=%s",
                        entry_point.name,
                        [u.type for u in settings.upstreams],
                    )
                    continue

                provider = provider_class(upstream_config.model_dump())

                # Validate the capabilities the provider declares.
                declared_caps = getattr(provider_class, "capabilities", None) or set()
                declared_list: list[ProviderFeature] = []
                for cap in declared_caps:
                    if cap not in ProviderFeature:
                        candidate.status = ProviderCandidateStatus.FAILED
                        candidate.reason = f"unknown_capability:{cap}"
                        candidate.error = (
                            f"Provider {entry_point.name} declares unknown "
                            f"capability {cap!r}"
                        )
                        logger.error(
                            "provider_unknown_capability provider=%s capability=%s",
                            entry_point.name,
                            cap,
                        )
                        break
                    method_names = CAPABILITY_METHOD_MAP.get(cap, [])
                    if not method_names:
                        candidate.status = ProviderCandidateStatus.FAILED
                        candidate.reason = f"no_mapped_method:{cap.value}"
                        candidate.error = (
                            f"Provider {entry_point.name} declares capability "
                            f"{cap.value} but the map lists no methods for it"
                        )
                        logger.error(
                            "provider_no_mapped_method provider=%s capability=%s",
                            entry_point.name,
                            cap.value,
                        )
                        break
                    missing = [mn for mn in method_names if not hasattr(provider, mn)]
                    if missing:
                        candidate.status = ProviderCandidateStatus.FAILED
                        candidate.reason = f"missing_method:{cap.value}"
                        candidate.error = (
                            f"Provider {entry_point.name} declares capability "
                            f"{cap.value} but has no method(s) {missing!r}"
                        )
                        logger.error(
                            "provider_missing_capability_method provider=%s "
                            "capability=%s missing=%s",
                            entry_point.name,
                            cap.value,
                            missing,
                        )
                        break
                    declared_list.append(cap)
                else:
                    # All capabilities are valid - register the provider.
                    candidate.id = provider.id
                    candidate.declared_capabilities = declared_list or None
                    candidate.status = ProviderCandidateStatus.LOADED
                    from subshim.core.circuit_breaker import normalize_upstream_host

                    core_registry.register(
                        provider,
                        default=upstream_config.default,
                        search_target=upstream_config.search_target,
                        timeout=upstream_config.timeout,
                        upstream_host=normalize_upstream_host(upstream_config.url),
                    )
                    logger.info("provider_loaded provider=%s", entry_point.name)
                    try:
                        metrics = get_metrics()
                        if metrics.enabled:
                            metrics.record_plugin_load(group="provider", state="loaded")
                    except (
                        Exception
                    ):  # pragma: no cover - metrics never affect behavior
                        logger.debug("plugin_metrics_failed", exc_info=True)
                    continue

                # If we left through break, a capability is invalid: do not register.
                continue

            except Exception as exc:  # noqa: BLE001 - load isolation, no crash
                candidate.status = ProviderCandidateStatus.FAILED
                candidate.reason = "load_failed"
                candidate.error = str(exc)
                logger.error(
                    "provider_load_failed provider=%s error=%s",
                    entry_point.name,
                    exc,
                )
                try:
                    metrics = get_metrics()
                    if metrics.enabled:
                        metrics.record_plugin_load(group="provider", state="failed")
                except Exception:  # pragma: no cover - metrics never affect behavior
                    logger.debug("plugin_metrics_failed", exc_info=True)
