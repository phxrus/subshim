"""Provider candidate registry with load isolation (epic 2.1.2).

Tracks each candidate with the fields: name, id, source,
declared plugin-api version, status, reason, error text.
A failure at import or initialization does not abort startup —
the candidate gets the ``failed`` status with the error text.
"""

from __future__ import annotations

import importlib.metadata
from dataclasses import dataclass
from enum import Enum
from typing import Any

import structlog

from subshim.core.plugin_discovery import classify_entry_point
from subshim.core.provider import (
    CAPABILITY_METHOD_MAP,
    PLUGIN_API_VERSION,
    ProviderFeature,
)
from subshim.core.provider import (
    ProviderRegistry as CoreProviderRegistry,
)

logger = structlog.get_logger()


class ProviderCandidateStatus(str, Enum):  # noqa: UP042 - keeps Enum.__str__
    PENDING = "pending"
    LOADED = "loaded"
    FAILED = "failed"
    SKIPPED = "skipped"


@dataclass
class ProviderCandidate:
    """A candidate for registration in the provider registry.

    name      — provider entry point name;
    id        — provider.id after successful instantiation (None before loading);
    source    — source: ``<distribution name>#<entry point name>``;
    declared_plugin_api — declared version from Provides-Extra (None for built-in);
    status    — pending / loaded / failed / skipped;
    reason    — skip/failure reason (None on success);
    error     — exception text when the status is failed (None otherwise).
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
    """Provider candidate registry with load isolation."""

    def __init__(self) -> None:
        self._candidates: dict[str, ProviderCandidate] = {}

    def candidates(self) -> list[ProviderCandidate]:
        """All candidates in registration order."""
        return list(self._candidates.values())

    def get(self, name: str) -> ProviderCandidate | None:
        """Candidate by entry point name."""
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

        For each entry point of the ``subshim.providers`` group a
        ProviderCandidate is created with the fields name, id, source, declared
        plugin-api version, status, reason. Built-in candidates and those passing
        the version check are instantiated; an exception at import or
        initialization does not abort startup — the candidate gets the ``failed``
        status with the error text.
        """
        from subshim.api.main import canonical_provider_type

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
                    "provider_skipped",
                    provider=entry_point.name,
                    reason=reason,
                    declared=declared,
                    expected=PLUGIN_API_VERSION,
                )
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
                    logger.warning(
                        "provider_no_config",
                        provider=entry_point.name,
                        configured_types=[u.type for u in settings.upstreams],
                    )
                    continue

                provider = provider_class(upstream_config.model_dump())

                # Validate the provider's declared capabilities.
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
                            "provider_unknown_capability",
                            provider=entry_point.name,
                            capability=cap,
                        )
                        break
                    method_name = CAPABILITY_METHOD_MAP.get(cap)
                    if method_name is None or not hasattr(provider, method_name):
                        candidate.status = ProviderCandidateStatus.FAILED
                        candidate.reason = f"missing_method:{cap.value}"
                        candidate.error = (
                            f"Provider {entry_point.name} declares capability "
                            f"{cap.value} but has no method {method_name!r}"
                        )
                        logger.error(
                            "provider_missing_capability_method",
                            provider=entry_point.name,
                            capability=cap.value,
                            method=method_name,
                        )
                        break
                    declared_list.append(cap)
                else:
                    # All capabilities are valid — register the provider.
                    candidate.id = provider.id
                    candidate.declared_capabilities = declared_list or None
                    candidate.status = ProviderCandidateStatus.LOADED
                    core_registry.register(
                        provider,
                        default=upstream_config.default,
                        search_target=upstream_config.search_target,
                        timeout=upstream_config.timeout,
                    )
                    logger.info("provider_loaded", provider=entry_point.name)
                    continue

                # Exited via break — the capability is invalid, do not register.
                continue

            except Exception as exc:  # noqa: BLE001 - load isolation, do not abort startup
                candidate.status = ProviderCandidateStatus.FAILED
                candidate.reason = "load_failed"
                candidate.error = str(exc)
                logger.error(
                    "provider_load_failed",
                    provider=entry_point.name,
                    error=str(exc),
                )
