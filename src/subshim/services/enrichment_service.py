"""Enrichment service wiring the runner into the service lifecycle (epic 1.2.0 E6b).

Loads enrichers through the candidate registry with E3 config applied,
runs them off the critical request path via :class:`EnrichmentRunner`, and
persists results through ``Track.extra["enrichment"]``.
"""

from __future__ import annotations

import asyncio
import importlib.metadata
import mimetypes
from typing import Any

import structlog

from subshim.core.config import Settings, get_settings
from subshim.core.enricher import AudioSource, EnricherProvider
from subshim.core.enricher_registry import (
    EnricherCandidateRegistry,
    EnricherCandidateStatus,
)
from subshim.core.models import Track
from subshim.core.storage import TrackIndex
from subshim.services.enrichment import ENRICHMENT_KEY
from subshim.services.enrichment_runner import EnrichmentRunner
from subshim.services.library import mapping_to_track

logger = structlog.get_logger(__name__)

_ENRICHER_GROUP = "subshim.enrichers"


class EnrichmentService:
    """Wire enrichment into the service lifecycle.

    Enrichers are loaded through :class:`EnricherCandidateRegistry` with E3
    config overrides (enabled/priority) applied. Only LOADED + enabled
    enrichers are instantiated and scheduled. The global
    ``enrichment.enabled`` master switch gates everything: when false, no
    enrichers are loaded and no enrichment tasks are ever created.

    Enrichment runs off the critical request path: HTTP /rest handlers fire
    and forget via :meth:`enrich_track` and never await enrichment results.
    Results are persisted through ``Track.extra["enrichment"]`` using the
    storage API.
    """

    def __init__(self, storage: TrackIndex) -> None:
        self._storage = storage
        self._runner: EnrichmentRunner | None = None
        self._enrichers: list[EnricherProvider] = []
        self._enabled = False
        self._enrichment_cache: dict[str, dict[str, Any]] = {}
        self._background_tasks: set[asyncio.Task[None]] = set()

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #

    async def start(self, settings: Settings | None = None) -> None:
        """Load enrichers through the registry and create the runner.

        When ``enrichment.enabled`` is false (the default), no enrichers are
        loaded and no enrichment tasks are ever created.
        """
        settings = settings or get_settings()
        self._enabled = bool(settings.enrichment.enabled)

        if not self._enabled:
            logger.info("enrichment_disabled_master_switch")
            return

        registry = EnricherCandidateRegistry()
        await registry.load_discovered(settings)

        enabled: list[EnricherProvider] = []
        for candidate in registry.candidates():
            if (
                candidate.status != EnricherCandidateStatus.LOADED
                or not candidate.enabled
                or candidate.id is None
            ):
                continue
            instance = self._instantiate(candidate)
            if instance is not None:
                enabled.append(instance)

        # Lowest priority number wins, then lowest id (matches runner merge).
        enabled.sort(key=lambda e: (getattr(e, "priority", 100), e.id))
        self._enrichers = enabled

        if not enabled:
            logger.info("enrichment_service_started no_enabled_enrichers")
            return

        self._runner = EnrichmentRunner(
            get_enrichment=self._get_enrichment,
            set_enrichment=self._set_enrichment,
        )

        logger.info("enrichment_service_started", enrichers=[e.id for e in enabled])

    def _instantiate(self, candidate: Any) -> EnricherProvider | None:
        """Instantiate an enricher class from its entry point."""
        for entry_point in importlib.metadata.entry_points(group=_ENRICHER_GROUP):
            if entry_point.name == candidate.name:
                try:
                    cls = entry_point.load()
                    instance: EnricherProvider = cls()
                    return instance
                except Exception as exc:  # noqa: BLE001 - load isolation
                    logger.warning(
                        "enricher_instance_failed",
                        enricher=candidate.name,
                        error=str(exc),
                    )
                    return None
        return None

    async def close(self) -> None:
        """Graceful shutdown: cancel and await pending enrichment work."""
        tasks = list(self._background_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._background_tasks.clear()
        if self._runner is not None:
            await self._runner.close()

    # ------------------------------------------------------------------ #
    # Service API trigger
    # ------------------------------------------------------------------ #

    async def enrich_track(self, track_id: str) -> None:
        """Service API trigger: enqueue enrichment for a track id.

        Loads the track from storage, builds an :class:`AudioSource` when a
        local file is available, and schedules enrichment via the runner.
        Returns without blocking; the work runs in a background task.

        Used by HTTP /rest handlers (off the request path) and by the CLI
        (epic 1.2.0 E6c).
        """
        if not self._enabled or self._runner is None or not self._enrichers:
            return

        task = asyncio.create_task(self._run_enrichment(track_id))
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def _run_enrichment(self, track_id: str) -> None:
        """Load track and audio, then run enrichment (background task)."""
        if self._runner is None:
            return
        try:
            provider, _, external_id = track_id.partition(":")
            mapping = await self._storage.get(provider, external_id)
            if mapping is None:
                logger.debug("enrichment_track_not_found", track_id=track_id)
                return

            track = mapping_to_track(mapping, provider)
            audio = _audio_source(track)

            runner = self._runner
            if runner is None:
                return
            result = await runner.enrich_and_apply(
                track,
                enrichers=self._enrichers,
                audio=audio,
            )
            if result.errors:
                logger.warning(
                    "enrichment_errors", track_id=track_id, errors=result.errors
                )
        except Exception as exc:  # noqa: BLE001 - background task must not crash
            logger.warning(
                "enrichment_background_failed",
                track_id=track_id,
                error=str(exc),
            )

    # ------------------------------------------------------------------ #
    # Runner callbacks (sync - called from within async contexts)
    # ------------------------------------------------------------------ #

    def _get_enrichment(self, track_id: str) -> dict[str, Any] | None:
        """Sync read of cached enrichment (used by the runner for SWR)."""
        return self._enrichment_cache.get(track_id)

    def _set_enrichment(self, track_id: str, enrichment: dict[str, Any]) -> None:
        """Sync write of enrichment (called by the runner); persists in background."""
        self._enrichment_cache[track_id] = enrichment
        loop = asyncio.get_running_loop()
        task = loop.create_task(self._persist_enrichment(track_id, enrichment))
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def _persist_enrichment(
        self, track_id: str, enrichment: dict[str, Any]
    ) -> None:
        """Persist enrichment to storage: update Track.extra["enrichment"]."""
        try:
            provider, _, external_id = track_id.partition(":")
            mapping = await self._storage.get(provider, external_id)
            if mapping is None:
                return
            extra = dict(mapping.extra or {})
            extra[ENRICHMENT_KEY] = enrichment
            mapping.extra = extra
            await self._storage.upsert(mapping)
        except Exception as exc:  # noqa: BLE001 - persistence must not break enrichment
            logger.warning(
                "enrichment_persist_failed", track_id=track_id, error=str(exc)
            )


def _audio_source(track: Track) -> AudioSource | None:
    """Build an :class:`AudioSource` from a Track when a local file is available.

    Platform-neutral: uses the track's local_path as-is (no path manipulation)
    and guesses content type from the file extension only.
    """
    if not track.local_path:
        return None
    content_type, _ = mimetypes.guess_type(track.local_path)
    audio = AudioSource()
    audio.track_id = track.id
    audio.local_path = track.local_path
    audio.content_type = content_type
    return audio
