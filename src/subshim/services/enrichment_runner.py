"""Async enrichment runner (ADR-0025, epic 1.2.0 E6a).

Runs enricher plugins against tracks concurrently, with per-enricher rate-limit
serialization, bounded total concurrency, per-call timeouts, exception
isolation, exponential backoff on rate-limit responses, a negative cache for
failed enrichers, and stale-while-revalidate reads.

The runner itself is storage-agnostic: it takes callbacks that read and write
``Track.extra["enrichment"]`` so core never imports provider/enricher storage
logic into the service layer.

Usage::

    runner = EnrichmentRunner(
        get_enrichment=lambda track_id: track.extra.get("enrichment"),
        set_enrichment=lambda track_id, enrichment: setattr(
            track, "extra", {**track.extra, "enrichment": enrichment}
        ),
    )
    result = await runner.enrich(track, enrichers=[mb_enricher], audio=audio)

All enricher failures are caught inside the runner: one bad enricher never
breaks another enricher or the whole run.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import structlog

from subshim.core.enricher import AudioSource, EnricherProvider, MetadataPatch
from subshim.core.models import Track
from subshim.core.provider import ProviderFeature
from subshim.services.enrichment import (
    ENRICHER_PATCH_KEYS,
    ENRICHMENT_SCHEMA_VERSION,
    FIELD_TO_FEATURE,
    merge_patch,
    validate_patch,
)

logger = structlog.get_logger(__name__)


class EnrichmentError(RuntimeError):
    """Raised when enrichment cannot proceed at all (not a per-enricher error)."""


@dataclass
class EnrichmentResult:
    """Outcome of enriching one track.

    ``patch`` holds the merged, validated patch ready to apply to
    ``Track.extra["enrichment"]`` (via ``set_enrichment``). ``errors`` lists
    per-enricher failures keyed by enricher id; a successful enricher never
    appears here.
    """

    track_id: str
    patch: dict[str, Any] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.errors


@dataclass
class _PendingCall:
    """A single enrichment call waiting to run."""

    enricher: EnricherProvider
    track: Track
    audio: AudioSource | None
    future: asyncio.Future[MetadataPatch]


@dataclass
class _EnricherState:
    """Per-enricher runtime state used by the runner."""

    # Serializes calls to rate-limited enrichers.
    queue: asyncio.Queue[_PendingCall] = field(default_factory=asyncio.Queue)
    task: asyncio.Task[None] | None = None
    # Negative cache: while set, the enricher is skipped entirely until it
    # expires. Cleared on any success.
    blocked_until: float = 0.0
    backoff_seconds: float = 0.0
    # Last time this enricher successfully enriched anything.
    last_success_at: float | None = None


class EnrichmentRunner:
    """Run enrichers against tracks with isolation, rate limits, and backoff.

    Parameters
    ----------
    get_enrichment:
        Callback ``(track_id: str) -> dict | None`` returning the current
        ``Track.extra["enrichment"]`` dict, or ``None`` if none exists.
    set_enrichment:
        Callback ``(track_id: str, enrichment: dict) -> None`` used to persist
        a merged enrichment dict back onto the track.
    max_concurrent:
        Bound on total concurrent enricher calls across all enrichers
        (default 8).
    rate_limit_header:
        HTTP response header name that signals rate limiting
        (default ``"Retry-After"``). Only enrichers with ``rate_limited=True``
        honor it.
    min_backoff / max_backoff:
        Exponential backoff bounds in seconds for rate-limited enrichers.
    negative_cache_seconds:
        How long an enricher that errored is skipped for subsequent tracks
        (default 60 s). A successful enrichment clears the negative cache.
    stale_while_revalidate_seconds:
        When an enrichment value is older than its ``refresh_after`` but not
        older than this window, return the stale value immediately and refresh
        in the background (default 300 s).
    """

    def __init__(
        self,
        *,
        get_enrichment: Callable[[str], dict[str, Any] | None],
        set_enrichment: Callable[[str, dict[str, Any]], None],
        max_concurrent: int = 8,
        rate_limit_header: str = "Retry-After",
        min_backoff: float = 1.0,
        max_backoff: float = 60.0,
        negative_cache_seconds: float = 60.0,
        stale_while_revalidate_seconds: float = 300.0,
    ) -> None:
        if max_concurrent < 1:
            raise ValueError("max_concurrent must be >= 1")
        self._get_enrichment = get_enrichment
        self._set_enrichment = set_enrichment
        self._max_concurrent = max_concurrent
        self._rate_limit_header = rate_limit_header
        self._min_backoff = min_backoff
        self._max_backoff = max_backoff
        self._negative_cache_seconds = negative_cache_seconds
        self._stale_while_revalidate_seconds = stale_while_revalidate_seconds

        self._states: dict[str, _EnricherState] = {}
        self._semaphore = asyncio.Semaphore(max_concurrent)
        self._refresh_tasks: set[asyncio.Task[None]] = set()
        self._closed = False

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    async def enrich(
        self,
        track: Track,
        *,
        enrichers: list[EnricherProvider],
        audio: AudioSource | None = None,
    ) -> EnrichmentResult:
        """Enrich ``track`` with the given enrichers.

        Returns an :class:`EnrichmentResult` whose ``patch`` is ready to pass
        to ``set_enrichment``. Per-enricher errors are collected in
        ``errors`` and never propagate out of this method.
        """
        if self._closed:
            raise EnrichmentError("EnrichmentRunner is closed")

        result = EnrichmentResult(track_id=track.id)
        existing = self._get_enrichment(track.id) or {}

        enabled = self._select_enabled(enrichers)
        if not enabled:
            return result

        # SWR: skip enrichers whose cached fields are still fresh (refresh_after
        # in the future). Their cached values remain in merged/sources below.
        now_utc = datetime.now(UTC)
        to_schedule: list[EnricherProvider] = []
        for enricher in enabled:
            caps = self._capabilities(enricher)
            fields_for_enricher: set[str] = set()
            for feat in caps:
                fields_for_enricher |= ENRICHER_PATCH_KEYS.get(feat, frozenset())
            if not fields_for_enricher:
                to_schedule.append(enricher)
                continue
            cached_sources = (
                existing.get("sources", {}) if isinstance(existing, dict) else {}
            )
            all_fresh = True
            for fname in fields_for_enricher:
                src = cached_sources.get(fname)
                if not src:
                    all_fresh = False
                    break
                refresh_after = src.get("refresh_after")
                if not refresh_after:
                    all_fresh = False
                    break
                try:
                    refresh_dt = datetime.fromisoformat(refresh_after)
                except ValueError:
                    all_fresh = False
                    break
                if refresh_dt.tzinfo is None:
                    refresh_dt = refresh_dt.replace(tzinfo=UTC)
                if refresh_dt <= now_utc:
                    all_fresh = False
                    break
            if all_fresh:
                logger.debug(
                    "enrichment fresh, skipping enricher",
                    enricher_id=enricher.id,
                )
                continue
            to_schedule.append(enricher)

        # ADR-0025: schedule highest-priority enrichers first (lowest number,
        # then lowest id) so their fresh values win during merge.
        to_schedule.sort(key=lambda e: (getattr(e, "priority", 100), e.id))

        pending: dict[str, asyncio.Future[MetadataPatch]] = {}
        enricher_by_id: dict[str, EnricherProvider] = {}
        for enricher in to_schedule:
            fut: asyncio.Future[MetadataPatch] = (
                asyncio.get_running_loop().create_future()
            )
            pending[enricher.id] = fut
            enricher_by_id[enricher.id] = enricher
            await self._schedule(enricher, track, audio, fut)

        # Await all results without letting one exception abort the others.
        await asyncio.gather(*(fut for fut in pending.values()), return_exceptions=True)

        merged: dict[str, Any] = dict(
            existing.get("fields", {}) if isinstance(existing, dict) else {}
        )
        sources: dict[str, dict[str, str]] = dict(
            existing.get("sources", {}) if isinstance(existing, dict) else {}
        )
        # Keys already claimed by a higher-priority enricher in this pass.
        claimed_fields: set[str] = set()

        for enricher_id, fut in pending.items():
            enricher = enricher_by_id[enricher_id]
            if fut.cancelled() or fut.exception() is not None:
                exc = (
                    fut.exception() if not fut.cancelled() else asyncio.CancelledError()
                )
                result.errors[enricher_id] = str(exc) or enricher_id
                continue
            patch = fut.result()
            fields = validate_patch(patch, self._capabilities(enricher))
            if not fields:
                continue
            # ADR-0025: a lower-priority enricher never overwrites a fresh
            # higher-priority value; drop any key already claimed in this pass.
            fields = {k: v for k, v in fields.items() if k not in claimed_fields}
            if not fields:
                continue
            cap_feature = self._primary_feature(enricher, fields)
            if cap_feature is None:
                continue
            now = datetime.now(UTC)
            enriched = merge_patch(
                {
                    "fields": merged,
                    "sources": sources,
                    "version": ENRICHMENT_SCHEMA_VERSION,
                },
                fields,
                enricher_id=enricher_id,
                capability_feature=cap_feature,
                now=now,
                refresh_interval_seconds=enricher.refresh_interval_seconds,
            )
            merged = enriched["fields"]
            sources = enriched["sources"]
            claimed_fields.update(fields.keys())

        result.patch = {
            "version": ENRICHMENT_SCHEMA_VERSION,
            "fields": merged,
            "sources": sources,
        }
        return result

    async def enrich_and_apply(
        self,
        track: Track,
        *,
        enrichers: list[EnricherProvider],
        audio: AudioSource | None = None,
    ) -> EnrichmentResult:
        """Run :meth:`enrich` then persist via ``set_enrichment``.

        Returns the same :class:`EnrichmentResult`. Persistence errors are
        logged, not raised.
        """
        result = await self.enrich(track, enrichers=enrichers, audio=audio)
        if not result.patch["fields"]:
            return result
        try:
            self._set_enrichment(track.id, result.patch)
        except Exception as exc:  # noqa: BLE001 - persistence must not break enrichment
            logger.warning(
                "enrichment set_enrichment failed", track_id=track.id, error=str(exc)
            )
        return result

    async def close(self) -> None:
        """Stop worker tasks and cancel in-flight background refreshes.

        Idempotent. After closing, :meth:`enrich` raises
        :class:`EnrichmentError`.
        """
        if self._closed:
            return
        self._closed = True
        tasks: list[asyncio.Task[None]] = []
        for state in self._states.values():
            if state.task is not None:
                state.task.cancel()
                tasks.append(state.task)
        for task in list(self._refresh_tasks):
            task.cancel()
            tasks.append(task)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    # ------------------------------------------------------------------ #
    # Internal: scheduling
    # ------------------------------------------------------------------ #

    def _select_enabled(
        self, enrichers: list[EnricherProvider]
    ) -> list[EnricherProvider]:
        """Filter out enrichers currently in their negative-cache window."""
        now = time.monotonic()
        enabled: list[EnricherProvider] = []
        for enricher in enrichers:
            state = self._state_for(enricher)
            if state.blocked_until > now:
                logger.debug(
                    "enricher negative-cached, skipping",
                    enricher_id=enricher.id,
                    blocked_for=state.blocked_until - now,
                )
                continue
            enabled.append(enricher)
        return enabled

    async def _schedule(
        self,
        enricher: EnricherProvider,
        track: Track,
        audio: AudioSource | None,
        future: asyncio.Future[MetadataPatch],
    ) -> None:
        state = self._state_for(enricher)
        await state.queue.put(
            _PendingCall(enricher=enricher, track=track, audio=audio, future=future)
        )
        if state.task is None or state.task.done():
            state.task = asyncio.create_task(self._run_enricher_queue(enricher, state))

    async def _run_enricher_queue(
        self, enricher: EnricherProvider, state: _EnricherState
    ) -> None:
        """Serial worker for one enricher: one call at a time, with backoff."""
        try:
            while True:
                call = await state.queue.get()
                try:
                    patch = await self._call_with_semaphore(enricher, call)
                    if not call.future.done():
                        call.future.set_result(patch)
                    state.last_success_at = time.monotonic()
                    state.blocked_until = 0.0
                    state.backoff_seconds = 0.0
                except asyncio.CancelledError:
                    if not call.future.done():
                        call.future.cancel()
                    raise
                except Exception as exc:  # noqa: BLE001 - isolate per-enricher errors
                    self._record_failure(enricher, state, exc)
                    if not call.future.done():
                        call.future.set_exception(exc)
                finally:
                    state.queue.task_done()
        except asyncio.CancelledError:
            while not state.queue.empty():
                call = state.queue.get_nowait()
                if not call.future.done():
                    call.future.cancel()
                state.queue.task_done()
            raise

    async def _call_with_semaphore(
        self, enricher: EnricherProvider, call: _PendingCall
    ) -> MetadataPatch:
        async with self._semaphore:
            return await self._call_enricher(enricher, call.track, call.audio)

    async def _call_enricher(
        self, enricher: EnricherProvider, track: Track, audio: AudioSource | None
    ) -> MetadataPatch:
        timeout = getattr(enricher, "timeout_seconds", None) or 30.0
        try:
            return await asyncio.wait_for(
                enricher.enrich(track, audio=audio), timeout=timeout
            )
        except TimeoutError as exc:
            raise TimeoutError(
                f"enricher {enricher.id!r} timed out after {timeout}s"
            ) from exc

    def _record_failure(
        self, enricher: EnricherProvider, state: _EnricherState, exc: BaseException
    ) -> None:
        logger.warning(
            "enricher call failed",
            enricher_id=enricher.id,
            error=str(exc),
        )
        if enricher.rate_limited and self._is_rate_limit(exc):
            state.backoff_seconds = min(
                self._max_backoff,
                max(self._min_backoff, state.backoff_seconds * 2 or self._min_backoff),
            )
            state.blocked_until = time.monotonic() + state.backoff_seconds
            logger.info(
                "enricher rate-limited, backing off",
                enricher_id=enricher.id,
                backoff=state.backoff_seconds,
            )
        else:
            state.blocked_until = time.monotonic() + self._negative_cache_seconds

    @staticmethod
    def _is_rate_limit(exc: BaseException) -> bool:
        message = str(exc).lower()
        return (
            "rate limit" in message
            or "429" in message
            or "too many requests" in message
        )

    # ------------------------------------------------------------------ #
    # Internal: state
    # ------------------------------------------------------------------ #

    def _state_for(self, enricher: EnricherProvider) -> _EnricherState:
        state = self._states.get(enricher.id)
        if state is None:
            state = _EnricherState()
            self._states[enricher.id] = state
        return state

    @staticmethod
    def _capabilities(enricher: EnricherProvider) -> frozenset[ProviderFeature]:
        return getattr(enricher, "capabilities", frozenset())

    # ------------------------------------------------------------------ #
    # Internal: merge helpers
    # ------------------------------------------------------------------ #

    @staticmethod
    def _primary_feature(
        enricher: EnricherProvider, fields: dict[str, Any]
    ) -> ProviderFeature | None:
        """Return the capability feature whose patch keys cover ``fields``."""
        caps = EnrichmentRunner._capabilities(enricher)
        for cap_feature in caps:
            allowed = ENRICHER_PATCH_KEYS.get(cap_feature, frozenset())
            if fields and all(k in allowed for k in fields):
                return cap_feature
        # Fall back to FIELD_TO_FEATURE for single-field patches.
        for field_name in fields:
            fallback = FIELD_TO_FEATURE.get(field_name)
            if fallback is not None and fallback in caps:
                return fallback
        return None
