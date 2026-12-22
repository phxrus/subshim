"""Registry of enricher candidates with load isolation (ADR-0025, epic 1.2.0 E2).

Tracks every candidate with its fields: name, id, source, declared
plugin-api version, status, reason, error text.
A failure during import, instantiation, or capability validation does not
break startup - the candidate is given the status ``failed`` together with
the error text, and other enrichers (and providers) still load.
"""

from __future__ import annotations

import importlib.metadata
import logging
from dataclasses import dataclass
from enum import Enum

from subshim.core.enricher import (
    check_enricher_capabilities,
)
from subshim.core.plugin_discovery import classify_entry_point
from subshim.core.provider import ProviderFeature

logger = logging.getLogger(__name__)

_ENRICHER_GROUP = "subshim.enrichers"


class EnricherCandidateStatus(str, Enum):  # noqa: UP042 - keeps Enum.__str__
    PENDING = "pending"
    LOADED = "loaded"
    FAILED = "failed"
    SKIPPED = "skipped"


@dataclass
class EnricherCandidate:
    """A candidate for registration in the enricher registry.

    name      - the enricher's entry point name;
    id        - enricher.id after successful validation (None before loading);
    source    - origin: ``<distribution name>#<entry point name>``;
    declared_plugin_api - the declared version from Provides-Extra (None for built-in);
    declared_capabilities - the enricher's declared capabilities (None before loading);
    priority  - class default priority (100) before any E3 config override;
    status    - pending / loaded / failed / skipped;
    reason    - the reason for skipping/failure (None on success);
    error     - the exception text for status failed (None otherwise).
    """

    name: str
    id: str | None = None
    source: str | None = None
    declared_plugin_api: str | None = None
    declared_capabilities: list[ProviderFeature] | None = None
    priority: int | None = None
    status: EnricherCandidateStatus = EnricherCandidateStatus.PENDING
    reason: str | None = None
    error: str | None = None


class EnricherCandidateRegistry:
    """Registry of enricher candidates with load isolation."""

    def __init__(self) -> None:
        self._candidates: dict[str, EnricherCandidate] = {}

    def candidates(self) -> list[EnricherCandidate]:
        """All candidates in registration order."""
        return list(self._candidates.values())

    def get(self, name: str) -> EnricherCandidate | None:
        """The candidate for an entry point name."""
        return self._candidates.get(name)

    def register_candidate(self, candidate: EnricherCandidate) -> None:
        """Register a candidate (overwrites by name)."""
        self._candidates[candidate.name] = candidate

    async def load_discovered(self) -> None:
        """Load all discovered enricher candidates with error isolation.

        For every entry point of the ``subshim.enrichers`` group an
        EnricherCandidate is created with the fields name, id, source,
        declared plugin-api version, status, reason. An exception during
        import, instantiation, or capability validation does not break
        startup - the candidate is given the status ``failed`` with the
        error text. Enricher failures never affect providers.
        """
        seen_ids: set[str] = set()

        for entry_point in importlib.metadata.entry_points(group=_ENRICHER_GROUP):
            _builtin, declared, reason = classify_entry_point(entry_point)
            dist = entry_point.dist
            dist_name = dist.metadata.get("Name") if dist is not None else None
            source = f"{dist_name or 'unknown'}#{entry_point.name}"

            candidate = EnricherCandidate(
                name=entry_point.name,
                source=source,
                declared_plugin_api=declared,
                status=EnricherCandidateStatus.PENDING,
            )
            self.register_candidate(candidate)

            if reason is not None:
                candidate.status = EnricherCandidateStatus.SKIPPED
                candidate.reason = reason
                logger.warning(
                    "enricher_skipped enricher=%s reason=%s declared=%s expected=%s",
                    entry_point.name,
                    reason,
                    declared,
                    "1",
                )
                continue

            try:
                enricher_class = entry_point.load()

                # Validate the capabilities the enricher declares.
                check_enricher_capabilities(enricher_class)

                enricher_id = getattr(enricher_class, "id", None)
                if not enricher_id or enricher_id in seen_ids:
                    candidate.status = EnricherCandidateStatus.FAILED
                    candidate.reason = (
                        "missing_id" if not enricher_id else "duplicate_id"
                    )
                    candidate.error = (
                        f"Enricher id {enricher_id!r} is missing or already registered "
                        f"(entry point {entry_point.name})"
                    )
                    logger.error(
                        "enricher_%s enricher=%s id=%s",
                        candidate.reason,
                        entry_point.name,
                        enricher_id,
                    )
                    continue
                seen_ids.add(enricher_id)

                # Class default priority; E3 config override is a hook left for
                # the enrichment.enrichers config and is not implemented here.
                priority = getattr(enricher_class, "priority", 100)

                candidate.id = enricher_id
                candidate.declared_capabilities = list(
                    getattr(enricher_class, "capabilities", set()) or set()
                )
                candidate.priority = priority
                candidate.status = EnricherCandidateStatus.LOADED
                logger.info(
                    "enricher_loaded enricher=%s id=%s", entry_point.name, enricher_id
                )
                continue

            except Exception as exc:  # noqa: BLE001 - load isolation, no crash
                candidate.status = EnricherCandidateStatus.FAILED
                candidate.reason = "load_failed"
                candidate.error = str(exc)
                logger.error(
                    "enricher_load_failed enricher=%s error=%s",
                    entry_point.name,
                    exc,
                )
