"""Registry of enricher candidates with load isolation (ADR-0025, epic 1.2.0 E2).

Tracks every candidate with its fields: name, id, source, declared
plugin-api version, status, reason, error text.
A failure during import, instantiation, or capability validation does not
break startup - the candidate is given the status ``failed`` together with
the error text, and other enrichers (and providers) still load.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import logging
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from functools import partial
from typing import Any

from subshim.core.enricher import EnricherProvider, check_enricher_capabilities
from subshim.core.metrics import get_metrics
from subshim.core.plugin_discovery import (
    classify_entry_point,
    ensure_plugins_dir_on_sys_path,
)
from subshim.core.provider import PLUGIN_API_VERSION, ProviderFeature

logger = logging.getLogger(__name__)

_ENRICHER_GROUP = "subshim.enrichers"

# Built-in enrichers shipped with core, registered explicitly rather than via
# the ``subshim.enrichers`` entry-point group so plugin discovery/conformance
# only sees externally installed enrichers. Source uses the core distribution
# name (``subshim#<name>``) matching built-in provider entries.
_BUILTIN_ENRICHERS: tuple[tuple[str, str], ...] = (
    ("musicbrainz", "subshim.enrichers.musicbrainz:MusicBrainzEnricher"),
)


class EnricherCandidateStatus(str, Enum):  # noqa: UP042 - keeps Enum.__str__
    PENDING = "pending"
    LOADED = "loaded"
    SKIPPED = "skipped"
    FAILED = "failed"


@dataclass
class EnricherCandidate:
    name: str
    id: str | None = None
    source: str | None = None
    declared_plugin_api: str | None = None
    declared_capabilities: list[ProviderFeature] | None = None
    priority: int | None = None
    enabled: bool = True
    status: EnricherCandidateStatus = EnricherCandidateStatus.PENDING
    reason: str | None = None
    error: str | None = None


class EnricherCandidateRegistry:
    """Load-enriched candidates with per-candidate error isolation."""

    def __init__(self) -> None:
        self._candidates: dict[str, EnricherCandidate] = {}
        self._instances: dict[str, EnricherProvider] = {}

    def register_candidate(self, candidate: EnricherCandidate) -> None:
        # Overwrite by entry-point name so re-registration replaces the old one.
        self._candidates[candidate.name] = candidate
        self._instances.pop(candidate.name, None)

    def candidates(self) -> list[EnricherCandidate]:
        return list(self._candidates.values())

    def get(self, name: str) -> EnricherCandidate | None:
        """The candidate registered for an entry point name."""
        return self._candidates.get(name)

    def instance_for(self, name: str) -> EnricherProvider | None:
        """The instantiated enricher for a LOADED entry point name, if any."""
        return self._instances.get(name)

    async def load_discovered(
        self,
        settings: Any = None,
    ) -> None:
        """Load all discovered enricher candidates with error isolation.

        For every entry point of the ``subshim.enrichers`` group an
        EnricherCandidate is created with the fields name, id, source,
        declared plugin-api version, status, reason. A valid candidate is
        instantiated before it is marked LOADED; the instance is kept for
        :meth:`instance_for`. An exception during import, instantiation, or
        capability validation does not break startup - the candidate is
        given the status ``failed`` with the error text and no instance is
        registered. Enricher failures never affect providers.

        Config resolution (ADR-0025 Configuration): once an enricher is
        loaded, the E3 ``enrichment.enrichers.<id>`` overrides are applied:

        * an id in config that matches no loaded (installed) enricher is
          logged as a warning and ignored;
        * per-enricher ``enabled`` (default true) overrides the enabled
          state;
        * per-enricher ``priority`` overrides the class default priority;
        * the global ``enrichment.enabled`` master switch is unchanged by
          this registry (it is evaluated by the merge/scheduler stage).
        """
        seen_ids: set[str] = set()

        ensure_plugins_dir_on_sys_path()
        for name, target in _BUILTIN_ENRICHERS:
            self._load_candidate(
                name=name,
                source=f"subshim#{name}",
                declared=None,
                loader=partial(_load_builtin_enricher, target),
                seen_ids=seen_ids,
            )

        for entry_point in importlib.metadata.entry_points(group=_ENRICHER_GROUP):
            _builtin, declared, reason = classify_entry_point(entry_point)
            dist = entry_point.dist
            dist_name = dist.metadata.get("Name") if dist is not None else None
            source = f"{dist_name or 'unknown'}#{entry_point.name}"

            if reason is not None:
                candidate = EnricherCandidate(
                    name=entry_point.name,
                    source=source,
                    declared_plugin_api=declared,
                    status=EnricherCandidateStatus.SKIPPED,
                    reason=reason,
                )
                self.register_candidate(candidate)
                logger.warning(
                    "enricher_skipped enricher=%s reason=%s declared=%s expected=%s",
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

            self._load_candidate(
                name=entry_point.name,
                source=source,
                declared=declared,
                loader=entry_point.load,
                seen_ids=seen_ids,
            )

        # Config resolution: apply per-enricher enabled/priority overrides from
        # enrichment.enrichers.<id> to loaded enrichers, and warn about config
        # ids that match no installed enricher.
        self._apply_config_overrides(settings)

    def _load_candidate(
        self,
        *,
        name: str,
        source: str,
        declared: str | None,
        loader: Callable[[], Any],
        seen_ids: set[str],
    ) -> None:
        """Load, validate, and instantiate one enricher candidate."""
        candidate = EnricherCandidate(
            name=name,
            source=source,
            declared_plugin_api=declared,
            status=EnricherCandidateStatus.PENDING,
        )
        self.register_candidate(candidate)
        try:
            enricher_class = loader()

            # Validate the capabilities the enricher declares.
            check_enricher_capabilities(enricher_class)

            enricher_id = getattr(enricher_class, "id", None)
            if not enricher_id or enricher_id in seen_ids:
                candidate.status = EnricherCandidateStatus.FAILED
                candidate.reason = "missing_id" if not enricher_id else "duplicate_id"
                candidate.error = (
                    f"Enricher id {enricher_id!r} is missing or already registered "
                    f"(entry point {name})"
                )
                logger.error(
                    "enricher_%s enricher=%s id=%s",
                    candidate.reason,
                    name,
                    enricher_id,
                )
                return
            instance: EnricherProvider = enricher_class()
            seen_ids.add(enricher_id)

            # Class default priority; E3 config override applied below.
            priority = getattr(enricher_class, "priority", 100)
            enabled = True

            candidate.id = enricher_id
            candidate.declared_capabilities = list(
                getattr(enricher_class, "capabilities", set()) or set()
            )
            candidate.priority = priority
            candidate.enabled = enabled
            candidate.status = EnricherCandidateStatus.LOADED
            self._instances[candidate.name] = instance
            logger.info("enricher_loaded enricher=%s id=%s", name, enricher_id)
            try:
                metrics = get_metrics()
                if metrics.enabled:
                    metrics.record_plugin_load(group="enricher", state="loaded")
            except Exception:  # pragma: no cover - metrics never affect behavior
                logger.debug("plugin_metrics_failed", exc_info=True)

        except Exception as exc:  # noqa: BLE001 - load isolation, no crash
            candidate.status = EnricherCandidateStatus.FAILED
            candidate.reason = "load_failed"
            candidate.error = str(exc)
            logger.error(
                "enricher_load_failed enricher=%s error=%s",
                name,
                exc,
            )

    def _apply_config_overrides(self, settings: Any = None) -> None:
        """Apply E3 per-enricher config overrides to loaded enrichers.

        Unknown config ids (no installed enricher with that id) are logged as
        a warning and ignored. Per-enricher ``enabled`` defaults true; an
        explicit ``priority`` overrides the class default.
        """
        enricher_configs: dict[str, Any] = {}
        if settings is not None:
            enrichment = getattr(settings, "enrichment", None)
            if enrichment is not None:
                raw = getattr(enrichment, "enrichers", {}) or {}
                if isinstance(raw, dict):
                    enricher_configs = raw

        loaded_by_id: dict[str, EnricherCandidate] = {}
        for candidate in self.candidates():
            if (
                candidate.id is not None
                and candidate.status == EnricherCandidateStatus.LOADED
            ):
                loaded_by_id[candidate.id] = candidate

        configured_ids = set(enricher_configs.keys())
        for enricher_id in configured_ids - set(loaded_by_id.keys()):
            logger.warning(
                "enricher_config_unknown id=%s reason=not_installed",
                enricher_id,
            )

        for enricher_id, enricher_cfg in enricher_configs.items():
            loaded_candidate: EnricherCandidate | None = loaded_by_id.get(enricher_id)
            if loaded_candidate is None:
                # Not installed - warned above, ignored.
                continue
            enabled = getattr(enricher_cfg, "enabled", True)
            if enabled is not None:
                loaded_candidate.enabled = bool(enabled)
            priority = getattr(enricher_cfg, "priority", None)
            if priority is not None:
                loaded_candidate.priority = priority


def _load_builtin_enricher(target: str) -> Any:
    """Resolve a built-in ``module:attribute`` target."""
    module_name, _, attribute = target.partition(":")
    module = importlib.import_module(module_name)
    return getattr(module, attribute)
