"""Enrichment service wiring (epic 1.2.0 E6b).

Wires :class:`subshim.services.enrichment_runner.EnrichmentRunner` into the
FastAPI lifespan and exposes a request-path-triggered enrichment entry point.

The service:

* Loads enricher plugins via
  :class:`subshim.core.enricher_registry.EnricherCandidateRegistry` on startup
  (E3 config overrides applied).
* Instantiates enabled enrichers and hands them to the runner.
* Provides ``enrich_track(track_id, track, audio)`` — schedules enrichment as a
  background task, returns immediately without blocking the request path.
* Persists merged results through ``Track.extra["enrichment"]``; callers are
  responsible for ``storage.upsert`` (E4/E5 merge/provenance).
"""

from __future__ import annotations

import asyncio
from typing import Any

import structlog

from subshim.core.config import get_settings
from subshim.core.enricher import AudioSource, EnricherProvider
from subshim.core.enricher_registry import EnricherCandidateRegistry
from subshim.core.models import Track
from subshim.services.enrichment_runner import EnrichmentRunner

logger = structlog.get_logger(__name__)


class EnrichmentDisabledError(RuntimeError):
    """Raised when enrichment cannot run (disabled or no enricher enabled)."""


class EnrichmentService:
    """Owns the enrichment runner and the lifecycle of enricher plugins."""

    def __init__(
        self,
        *,
        settings: Any | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._runner: EnrichmentRunner | None = None
        self._enrichers: list[EnricherProvider] = []
        self._background_tasks: set[asyncio.Task[None]] = set()
        self._tasks_by_track: dict[str, asyncio.Task[None]] = {}
        # In-memory track store keyed by track_id. The runner's sync
        # get_enrichment/set_enrichment callbacks read/write here so no async
        # storage calls are needed inside the runner.
        self._track_store: dict[str, Track] = {}

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #

    async def start(self) -> None:
        """Discover, load, and configure enricher plugins (E2/E3/E6b)."""
        registry = EnricherCandidateRegistry()
        await registry.load_discovered(self._settings)

        enabled_enrichers: list[EnricherProvider] = []
        for candidate in registry.candidates():
            if candidate.status != "loaded" or not candidate.enabled:
                logger.debug(
                    "enricher_skipped",
                    name=candidate.name,
                    status=candidate.status,
                    enabled=candidate.enabled,
                )
                continue
            enricher_class = candidate.instance
            if enricher_class is None:
                logger.warning("enricher_instance_missing", name=candidate.name)
                continue
            enabled_enrichers.append(enricher_class())

        # Sort by priority (lower runs first).
        enabled_enrichers.sort(key=lambda e: e.priority)

        self._enrichers = enabled_enrichers
        self._runner = EnrichmentRunner(
            get_enrichment=self._get_enrichment,
            set_enrichment=self._set_enrichment,
        )
        logger.info(
            "enrichment_service_started",
            enrichers=[e.id for e in enabled_enrichers],
        )

    async def close(self) -> None:
        """Cancel pending enrichment work and shut down the runner."""
        for task in self._background_tasks:
            task.cancel()
        await asyncio.gather(*self._background_tasks, return_exceptions=True)
        self._background_tasks.clear()
        if self._runner is not None:
            await self._runner.close()

    # ------------------------------------------------------------------ #
    # Internal callbacks (sync, used by the runner)
    # ------------------------------------------------------------------ #

    def _get_enrichment(self, track_id: str) -> dict[str, Any] | None:
        track = self._track_store.get(track_id)
        if track is None:
            return None
        return track.extra.get("enrichment")

    def _set_enrichment(self, track_id: str, enrichment: dict[str, Any]) -> None:
        track = self._track_store.get(track_id)
        if track is not None:
            track.extra["enrichment"] = enrichment

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    @property
    def is_enabled(self) -> bool:
        """True when enrichment is configured and at least one enricher is loaded."""
        return self._runner is not None and len(self._enrichers) > 0

    def enrich_track(
        self,
        track_id: str,
        track: Track,
        *,
        audio: AudioSource | None = None,
    ) -> None:
        """Schedule enrichment for ``track`` as a fire-and-forget task.

        Returns immediately; the enricher work runs in the background. Results
        are merged into ``track.extra["enrichment"]`` via ``set_enrichment``.
        Callers must persist the track via ``storage.upsert`` if they need the
        enrichment to survive a restart.
        """
        if not self.is_enabled:
            return

        self._track_store[track_id] = track

        async def _run() -> None:
            try:
                runner = self._runner
                if runner is None:
                    return
                result = await runner.enrich(
                    track,
                    enrichers=self._enrichers,
                    audio=audio,
                )
                patch = result.patch
                if patch:
                    track.extra["enrichment"] = patch
            except Exception:  # noqa: BLE001 - enrichment must never break the request path
                logger.exception("enrichment_failed", track_id=track_id)
            finally:
                self._track_store.pop(track_id, None)
                self._tasks_by_track.pop(track_id, None)

        task = asyncio.create_task(_run(), name=f"enrich-{track_id}")
        self._tasks_by_track[track_id] = task
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def await_enrichment(self, track_id: str) -> None:
        """Wait for any in-flight enrichment for ``track_id`` to complete.

        Raises:
            EnrichmentDisabledError: if enrichment is disabled or no enricher is loaded.
        """
        if not self.is_enabled:
            raise EnrichmentDisabledError(
                "enrichment is disabled or no enricher loaded"
            )
        task = self._tasks_by_track.get(track_id)
        if task is not None:
            await task
