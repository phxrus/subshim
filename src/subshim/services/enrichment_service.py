"""Enrichment service wiring the runner into the service lifecycle (epic 1.2.0 E6b).

Loads enrichers through the candidate registry with E3 config applied,
runs them off the critical request path via :class:`EnrichmentRunner`, and
persists results through ``Track.extra["enrichment"]``.
"""

from __future__ import annotations

import asyncio
import importlib.metadata
import mimetypes
from typing import Any, cast

import structlog

from subshim.core.config import Settings, get_settings
from subshim.core.enricher import (
    AudioSource,
    EnricherProvider,
    select_enrichers_for_audio,
)
from subshim.core.enricher_registry import (
    EnricherCandidate,
    EnricherCandidateRegistry,
    EnricherCandidateStatus,
)
from subshim.core.models import Track
from subshim.core.storage import TrackIndex, TrackMapping
from subshim.services.enrichment import ENRICHMENT_KEY
from subshim.services.enrichment_runner import EnrichmentResult, EnrichmentRunner
from subshim.services.library import mapping_to_track

logger = structlog.get_logger(__name__)

_ENRICHER_GROUP = "subshim.enrichers"
_PRELOAD_PAGE_SIZE = 500

__all__ = [
    "EnrichmentDisabledError",
    "EnrichmentResult",
    "EnrichmentService",
    "UnknownTrackError",
]


class EnrichmentDisabledError(RuntimeError):
    """Raised when an explicit trigger cannot run enrichment."""


class UnknownTrackError(LookupError):
    """Raised when an explicit trigger names a track absent from storage."""

    def __init__(self, track_id: str) -> None:
        self.track_id = track_id
        super().__init__(f"unknown track id: {track_id}")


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
        self._candidate_registry: EnricherCandidateRegistry | None = None

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #

    @property
    def is_enabled(self) -> bool:
        """Whether enrichment is enabled and has at least one enabled enricher."""
        return self._enabled and self._runner is not None and bool(self._enrichers)

    @property
    def enrichers(self) -> list[EnricherProvider]:
        """Return the loaded enricher providers (for startup banner introspection)."""
        return list(self._enrichers)

    @property
    def enricher_banner_entries(self) -> list[tuple[str, str | None, str]]:
        """Return (name, version, status) tuples for startup banner introspection.

        Version comes from the entry point's owning distribution metadata
        (``candidate.source``); built-ins fall back to the core ``subshim``
        version. Status is ``loaded`` for enabled enrichers, ``disabled``
        otherwise.
        """
        if self._candidate_registry is None:
            return []
        entries: list[tuple[str, str | None, str]] = []
        for candidate in self._candidate_registry.candidates():
            name = candidate.name
            status = (
                "loaded"
                if candidate.status == EnricherCandidateStatus.LOADED
                and candidate.enabled
                else "disabled"
            )
            entries.append((name, _dist_version(candidate), status))
        return entries

    async def start(self, settings: Settings | None = None) -> None:
        """Load enrichers through the registry and create the runner.

        When ``enrichment.enabled`` is false (the default), no enrichers are
        loaded and no enrichment tasks are ever created.
        """
        settings = settings or get_settings()
        self._enabled = bool(settings.enrichment.enabled)

        registry = EnricherCandidateRegistry()
        await registry.load_discovered(settings)
        self._candidate_registry = registry

        if not self._enabled:
            logger.info("enrichment_disabled_master_switch")
            return

        await self._preload_persisted_enrichments()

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
                    # E3 config overrides the class default priority; the
                    # runner reads the effective value from the instance.
                    if candidate.priority is not None:
                        cast("Any", instance).priority = candidate.priority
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
        """Graceful shutdown: cancel work, close runner, then close enrichers."""
        tasks = list(self._background_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._background_tasks.clear()
        if self._runner is not None:
            await self._runner.close()
        enrichers = list(self._enrichers)
        self._enrichers = []
        for enricher in enrichers:
            try:
                await enricher.close()
            except Exception as exc:  # noqa: BLE001 - shutdown isolation
                logger.warning(
                    "enricher_close_failed",
                    enricher=getattr(enricher, "id", type(enricher).__name__),
                    error=str(exc),
                )

    # ------------------------------------------------------------------ #
    # Service API trigger
    # ------------------------------------------------------------------ #

    async def enrich_track(self, track_id: str) -> None:
        """Service API trigger: enqueue enrichment for a track id.

        Loads the track from storage, builds an :class:`AudioSource` when a
        local file is available, and schedules enrichment via the runner.
        Returns without blocking; the work runs in a background task.

        Used by HTTP /rest handlers off the request path; explicit callers
        such as the CLI use :meth:`enrich_track_now`.
        """
        if not self.is_enabled:
            return

        task = asyncio.create_task(self._run_enrichment(track_id))
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def enrich_track_now(self, track_id: str) -> EnrichmentResult:
        """Explicit trigger: await enrichment and persistence, return the result.

        Unlike :meth:`enrich_track`, this awaits the full run and the persisted
        ``Track.extra["enrichment"]`` write, and returns the isolated
        :class:`EnrichmentResult` so the caller can print per-enricher errors.
        Audio is only passed when the stored track already has a ``local_path``
        (no download or stream path); enrichers declaring ``requires_audio``
        are skipped when no local audio is available.

        Raises:
            EnrichmentDisabledError: ``enrichment.enabled`` is false or no
                enricher is enabled after per-enricher config overrides.
            UnknownTrackError: the track id is not in the stored index.
        """
        if not self._enabled:
            raise EnrichmentDisabledError(
                "enrichment is disabled (enrichment.enabled=false)"
            )
        runner = self._runner
        if runner is None or not self._enrichers:
            raise EnrichmentDisabledError("no enrichers are enabled")

        found = await self._lookup_mapping(track_id)
        if found is None:
            raise UnknownTrackError(track_id)
        provider, mapping = found
        track = mapping_to_track(mapping, provider)
        audio = _audio_source(track)
        result = await runner.enrich_and_apply(
            track,
            enrichers=self._select_for_audio(audio),
            audio=audio,
        )
        await self._drain_background_tasks()
        if result.errors:
            logger.warning("enrichment_errors", track_id=track_id, errors=result.errors)
        return result

    async def _run_enrichment(self, track_id: str) -> None:
        """Load track and audio, then run enrichment (background task)."""
        if self._runner is None:
            return
        try:
            found = await self._lookup_mapping(track_id)
            if found is None:
                logger.debug("enrichment_track_not_found", track_id=track_id)
                return
            provider, mapping = found

            track = mapping_to_track(mapping, provider)
            audio = _audio_source(track)

            runner = self._runner
            if runner is None:
                return
            result = await runner.enrich_and_apply(
                track,
                enrichers=self._select_for_audio(audio),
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

    async def _lookup_mapping(self, track_id: str) -> tuple[str, TrackMapping] | None:
        """Resolve a track id to ``(provider, mapping)`` using storage only.

        Accepts ``<provider>:<external_id>`` and the canonical Subsonic entity
        forms ``<provider>:track:<external_id>`` and
        ``<provider>:song:<external_id>``. The exact external id is tried
        first; otherwise the entity prefix is stripped once.
        """
        provider, sep, external_id = track_id.partition(":")
        if not sep:
            return None
        mapping = await self._storage.get(provider, external_id)
        if mapping is None:
            for prefix in ("track:", "song:"):
                if external_id.startswith(prefix):
                    raw = external_id[len(prefix) :]
                    if raw:
                        mapping = await self._storage.get(provider, raw)
                    break
        if mapping is None:
            return None
        self._remember_persisted_enrichment(mapping)
        return provider, mapping

    async def _preload_persisted_enrichments(self) -> None:
        """Load persisted ``extra["enrichment"]`` values on service start."""
        offset = 0
        while True:
            try:
                batch = await self._storage.search(
                    limit=_PRELOAD_PAGE_SIZE, offset=offset
                )
            except Exception as exc:  # noqa: BLE001 - startup must not fail
                logger.warning("enrichment_preload_failed", error=str(exc))
                return
            for mapping in batch:
                self._remember_persisted_enrichment(mapping)
            if len(batch) < _PRELOAD_PAGE_SIZE:
                return
            offset += len(batch)

    def _remember_persisted_enrichment(self, mapping: TrackMapping) -> None:
        """Seed the cache from persisted mapping.extra without clobbering it."""
        track_id = f"{mapping.provider}:{mapping.external_id}"
        if track_id in self._enrichment_cache:
            return
        enrichment = _persisted_enrichment(mapping.extra)
        if enrichment is not None:
            self._enrichment_cache[track_id] = enrichment

    def _select_for_audio(self, audio: AudioSource | None) -> list[EnricherProvider]:
        """Enrichers applicable to the audio already available for a track."""
        return select_enrichers_for_audio(self._enrichers, audio)

    async def _drain_background_tasks(self) -> None:
        """Await persistence tasks scheduled by the runner callbacks."""
        while self._background_tasks:
            tasks = list(self._background_tasks)
            await asyncio.gather(*tasks, return_exceptions=True)
            for task in tasks:
                self._background_tasks.discard(task)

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
            extra = dict(mapping.extra) if isinstance(mapping.extra, dict) else {}
            extra[ENRICHMENT_KEY] = enrichment
            mapping.extra = extra
            await self._storage.upsert(mapping)
        except Exception as exc:  # noqa: BLE001 - persistence must not break enrichment
            logger.warning(
                "enrichment_persist_failed", track_id=track_id, error=str(exc)
            )


def _dist_version(candidate: EnricherCandidate) -> str | None:
    """Best-effort version from the entry point's owning distribution.

    ``candidate.source`` is ``<distribution name>#<entry point name>``; the
    version is read from that distribution. Built-ins with no owning
    distribution report the core ``subshim`` version. Anything
    unresolvable returns None - it never raises.
    """
    dist_name = candidate.source.split("#", 1)[0] if candidate.source else None
    if not dist_name or dist_name == "unknown":
        try:
            return importlib.metadata.version("subshim")
        except importlib.metadata.PackageNotFoundError:
            return None
    try:
        return importlib.metadata.version(dist_name)
    except importlib.metadata.PackageNotFoundError:
        return None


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


def _persisted_enrichment(extra: Any) -> dict[str, Any] | None:
    """Return a structurally valid persisted enrichment payload, else None.

    Corrupt JSON is already dropped by the storage layer; this guards against
    valid JSON with an unexpected shape so enrichment stays safe on restart.
    """
    if not isinstance(extra, dict):
        return None
    enrichment = extra.get(ENRICHMENT_KEY)
    if not isinstance(enrichment, dict):
        return None
    fields = enrichment.get("fields")
    sources = enrichment.get("sources")
    if not isinstance(fields, dict) or not isinstance(sources, dict):
        return None
    if not all(isinstance(source, dict) for source in sources.values()):
        return None
    return enrichment
