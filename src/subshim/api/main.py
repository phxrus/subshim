from __future__ import annotations

import asyncio
import importlib.metadata
import json
import time
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import structlog
from fastapi import FastAPI, Response
from fastapi.middleware.cors import CORSMiddleware
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from subshim import __version__, build_commit
from subshim.access_log import AccessLogSink
from subshim.adapters.lrclib import LrclibClient
from subshim.api.errors import SubsonicErrorMiddleware, register_error_handlers
from subshim.api.routes import router as api_router
from subshim.core.circuit_breaker import call_provider
from subshim.core.config import Settings, get_settings
from subshim.core.config_secrets import mask_config
from subshim.core.metrics import (
    METRICS_CONTENT_TYPE,
    Metrics,
    configure_metrics,
    use_metrics,
)
from subshim.core.provider import ProviderRegistry
from subshim.core.provider_env import PROVIDER_ENV_HINT, unregistered_provider_env_vars
from subshim.core.provider_registry import (
    ProviderCandidate,
    ProviderCandidateRegistry,
    ProviderCandidateStatus,
)
from subshim.core.storage import TrackIndex
from subshim.core.upstream_state import UpstreamState
from subshim.logging_setup import (
    configure_logging,
    log_startup_banner,
    sanitize_url,
)
from subshim.services.enrichment_service import EnrichmentService
from subshim.services.library import LibraryService
from subshim.services.lyrics import LyricsService
from subshim.services.orphan_sweep import OrphanSweeper
from subshim.services.playlist_sync import run_auto_update_pass
from subshim.services.quality_upgrade import QualityUpgradeService
from subshim.services.stream import StreamService

logger = structlog.get_logger()


# Global instances (DI)
_provider_registry: ProviderRegistry | None = None
_provider_candidate_registry: ProviderCandidateRegistry | None = None
_storage: TrackIndex | None = None
_library_service: LibraryService | None = None
_stream_service: StreamService | None = None
_quality_upgrade_service: QualityUpgradeService | None = None
_enrichment_service: EnrichmentService | None = None
_config_path: Path | None = None
_config_missing: bool = False

# Bounded drain state (B11 graceful shutdown).
# Tracks in-flight HTTP requests so shutdown can wait for them to finish
# (bounded by server.shutdown_timeout_seconds) before tearing down services.
_active_requests: set[asyncio.Task[None]] = set()

# Set once shutdown has begun: shutdown is idempotent, so a second pass is a
# no-op and no teardown step runs twice.
_shutdown_started: bool = False

# Shutdown state (B11 graceful shutdown).
# _shutting_down: once True, the middleware rejects new HTTP requests with 503.
# _shutdown_started (line 67): guards the shutdown block so it runs at most once
# (idempotent / double-shutdown safe).
_shutting_down: bool = False


def get_enrichment_service() -> EnrichmentService:
    global _enrichment_service
    if _enrichment_service is None:
        _enrichment_service = EnrichmentService(get_storage())
    return _enrichment_service


def get_provider_registry() -> ProviderRegistry:
    global _provider_registry
    if _provider_registry is None:
        _provider_registry = ProviderRegistry()
    return _provider_registry


def get_storage() -> TrackIndex:
    global _storage
    if _storage is None:
        # Lazy initialization - created on the first access
        from subshim.storage.sqlite import SQLiteTrackIndex

        settings = get_settings()
        _storage = SQLiteTrackIndex(settings.storage.sqlite_path)
    return _storage


def get_library_service() -> LibraryService:
    global _library_service
    if _library_service is None:
        _library_service = LibraryService(
            provider_registry=get_provider_registry(),
            storage=get_storage(),
        )
    return _library_service


async def _fetch_cover_for_quality(cover_id: str) -> bytes | None:
    return await get_stream_service().get_cover(cover_id)


def get_quality_upgrade_service() -> QualityUpgradeService:
    global _quality_upgrade_service
    if _quality_upgrade_service is None:
        _quality_upgrade_service = QualityUpgradeService(
            get_provider_registry(),
            get_storage(),
            cover_fetcher=_fetch_cover_for_quality,
        )
    return _quality_upgrade_service


def get_stream_service() -> StreamService:
    global _stream_service
    if _stream_service is None:
        from subshim.api.routes import get_lyrics_miss_cache

        _stream_service = StreamService(
            provider_registry=get_provider_registry(),
            storage=get_storage(),
            lyrics_service=LyricsService(
                LrclibClient.create_default(),
                miss_cache=get_lyrics_miss_cache(),
            ),
            quality_upgrade_service=get_quality_upgrade_service(),
        )
    return _stream_service


# Cache TTL sweep period: 5 minutes. A fixed interval gives a predictable
# deletion lag (at most cache_ttl + 5 minutes) and does not depend on the
# cache_ttl value; the SQLite index query itself is cheap.
_CACHE_SWEEP_INTERVAL_SECONDS = 300.0

# Orphan sweep period: 5 minutes. A fixed interval keeps orphan temp files
# bounded without a busy loop; the directory scan itself is cheap.
_ORPHAN_SWEEP_INTERVAL_SECONDS = 300.0


async def _cache_sweep_loop(storage: TrackIndex, ttl_minutes: int) -> None:
    """Periodically delete expired tmp tracks (storage_mode=cache)."""
    from subshim.services.cache import CacheSweeper

    sweeper = CacheSweeper(storage)
    while True:
        await asyncio.sleep(_CACHE_SWEEP_INTERVAL_SECONDS)
        try:
            removed = await sweeper.purge_expired(ttl_minutes)
            if removed:
                logger.info("cache_swept", removed=len(removed))
        except Exception as exc:
            logger.warning("cache_sweep_failed", error=str(exc))


async def _orphan_sweep_loop(
    downloads_dir: Path, max_age_seconds: int, stream_service: StreamService
) -> None:
    """Periodically delete orphan ``.part``/``.tagging`` temp files.

    Runs only when ``orphan_max_age_seconds`` is non-zero. Never deletes a temp
    path belonging to an active/in-flight download.
    """
    sweeper = OrphanSweeper(
        downloads_dir,
        max_age_seconds,
        is_active_temp=stream_service.is_active_temp,
    )
    while True:
        await asyncio.sleep(_ORPHAN_SWEEP_INTERVAL_SECONDS)
        try:
            result = await sweeper.sweep()
            if result["removed"]:
                logger.info(
                    "download_orphan_sweep",
                    removed=len(result["removed"]),
                    failed=len(result["failed"]),
                )
        except Exception as exc:
            logger.warning("download_orphan_sweep_failed", error=str(exc))


async def _wait_for_next_auto_update(
    stop_event: asyncio.Event, interval_seconds: float
) -> None:
    """Wait for the next auto-update pass, waking early on shutdown."""
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
    except TimeoutError:
        return


async def _auto_update_loop(
    settings: Settings,
    provider_registry: ProviderRegistry,
    track_index: TrackIndex,
    *,
    stop_event: asyncio.Event | None = None,
) -> None:
    """Run the playlist auto-update pass immediately, then once per interval."""
    playlist_sync = settings.playlist_sync
    interval = playlist_sync.interval_seconds
    roots = {
        "downloads": Path(settings.download.downloads_dir),
        "persisted": Path(settings.download.persisted_dir),
    }
    stop = stop_event if stop_event is not None else asyncio.Event()
    logger.info(
        "playlist_sync_auto_update_loop_started",
        interval_seconds=interval,
        playlists=len(playlist_sync.playlists),
    )
    while not stop.is_set():
        try:
            await run_auto_update_pass(
                playlist_sync,
                provider_registry,
                track_index,
                roots,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error(
                "playlist_sync_auto_update_pass_failed",
                error=str(exc) or type(exc).__name__,
                error_type=type(exc).__name__,
            )
        if stop.is_set():
            break
        await _wait_for_next_auto_update(stop, interval)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Startup / shutdown."""
    global _provider_registry, _storage, _library_service, _stream_service, _quality_upgrade_service, _enrichment_service  # noqa: PLW0602,E501

    settings = get_settings()
    started = time.perf_counter()

    # Startup
    logger.info("starting_subshim", version=__version__)

    # Initialize storage
    _storage = get_storage()
    await _storage.initialize()
    from subshim.storage.sqlite import SQLiteTrackIndex

    if isinstance(_storage, SQLiteTrackIndex):
        updated, missing = await _storage.backfill_file_sizes(
            Path(settings.download.persisted_dir),
            Path(settings.download.downloads_dir),
        )
        logger.info("file_size_backfill", updated=updated, missing=missing)

    # Cache TTL sweep: only for storage_mode=cache with a non-zero cache_ttl
    cache_sweep_task: asyncio.Task[None] | None = None
    if settings.storage_mode == "cache" and settings.cache_ttl > 0:
        cache_sweep_task = asyncio.create_task(
            _cache_sweep_loop(_storage, settings.cache_ttl),
            name="cache-sweeper",
        )

    # Orphan sweep: delete stale .part/.tagging temp files. Runs when
    # download.orphan_max_age_seconds is non-zero.
    orphan_sweep_task: asyncio.Task[None] | None = None
    if settings.download.orphan_max_age_seconds > 0:
        orphan_sweep_task = asyncio.create_task(
            _orphan_sweep_loop(
                Path(settings.download.downloads_dir),
                settings.download.orphan_max_age_seconds,
                get_stream_service(),
            ),
            name="orphan-sweeper",
        )

    # Enrichment service: load enrichers and create the runner.
    _enrichment_service = EnrichmentService(_storage)
    await _enrichment_service.start(settings)

    # Load providers through entry_points
    await _load_providers()

    # Warn once for provider-specific env vars with no configured upstream.
    registered_types = {
        canonical_provider_type(upstream.type) for upstream in settings.upstreams
    }
    known_types = registered_types | {
        candidate.name
        for candidate in (
            _provider_candidate_registry.candidates()
            if _provider_candidate_registry
            else []
        )
    }
    gaps = unregistered_provider_env_vars(
        known_types=known_types, registered_types=registered_types
    )
    if gaps:
        logger.warning(
            "provider_env_without_upstream",
            provider_types=sorted(gaps),
            env_vars=sorted(name for names in gaps.values() for name in names),
            hint=PROVIDER_ENV_HINT,
        )

    # Health check the upstreams
    await _check_upstreams()

    # Startup banner: one INFO block, one param per key=value line.
    ready_seconds = time.perf_counter() - started
    config_path = str(_config_path or "(none)")
    listen = f"{settings.server.host}:{settings.server.port}"

    problems: list[str] = []
    if _config_missing:
        problems.append(
            f"config {config_path} not found; starting with defaults and "
            "environment variables"
        )

    provider_lines: list[tuple[str, str | None, str]] = []
    candidate_entries = (
        _provider_candidate_registry.candidates()
        if _provider_candidate_registry
        else []
    )
    for entry in candidate_entries:
        status = (
            "loaded" if entry.status == ProviderCandidateStatus.LOADED else "disabled"
        )
        provider_lines.append(
            (entry.name or entry.id or "?", _provider_version(entry), status)
        )
        if entry.status == ProviderCandidateStatus.FAILED:
            problems.append(
                f"provider {entry.name} type={entry.source or '?'} "
                f"reason={entry.reason or entry.error or 'failed'}"
            )

    # A configured upstream whose type matches no installed provider entry
    # point is invisible to the candidate registry: report it as a WARN
    # startup_problem inside the banner instead of starting silently with no
    # source for it (G3). A FAILED installed candidate is already reported
    # above and is not reported here again.
    candidate_names = {entry.name or entry.id or "?" for entry in candidate_entries}
    for upstream in settings.upstreams:
        if canonical_provider_type(upstream.type) not in candidate_names:
            problems.append(
                f"provider {upstream.name} type={upstream.type} "
                f"reason=unknown_provider_type"
            )

    enricher_lines: list[tuple[str, str | None, str]] = (
        _enrichment_service.enricher_banner_entries if _enrichment_service else []
    )

    log_startup_banner(
        version=__version__,
        commit=build_commit(),
        config_path=config_path,
        level=settings.logging.level,
        log_format=settings.logging.format,
        listen=listen,
        providers=provider_lines,
        enrichers=enricher_lines,
        ready_seconds=ready_seconds,
        problems=problems,
    )

    # Full effective config dump at DEBUG only (R6), separate from the banner:
    # secret dict keys are masked and the redaction processor scrubs any
    # remaining configured secret values from the serialized text.
    logger.debug(
        "startup_config",
        config=json.dumps(
            mask_config(settings.model_dump(mode="json")), sort_keys=True
        ),
    )

    # Playlist auto-update loop: runs only when enabled with playlists
    auto_update_task: asyncio.Task[None] | None = None
    auto_update_stop: asyncio.Event | None = None
    if settings.playlist_sync.auto_update and settings.playlist_sync.playlists:
        auto_update_stop = asyncio.Event()
        auto_update_task = asyncio.create_task(
            _auto_update_loop(
                settings,
                get_provider_registry(),
                _storage,
                stop_event=auto_update_stop,
            ),
            name="playlist-sync-auto-update",
        )

    access_log_sink: AccessLogSink | None = getattr(app.state, "access_log_sink", None)
    if access_log_sink is not None:
        try:
            await access_log_sink.start()
        except Exception as exc:
            logger.warning(
                "access_log_startup_failed",
                error=str(exc) or type(exc).__name__,
            )

    yield

    # Shutdown: platform-neutral graceful shutdown orchestration (B11).
    await _run_shutdown(
        settings,
        auto_update_task=auto_update_task,
        auto_update_stop=auto_update_stop,
        cache_sweep_task=cache_sweep_task,
        orphan_sweep_task=orphan_sweep_task,
        access_log_sink=access_log_sink,
    )


async def _run_shutdown(
    settings: Settings,
    *,
    auto_update_task: asyncio.Task[None] | None = None,
    auto_update_stop: asyncio.Event | None = None,
    cache_sweep_task: asyncio.Task[None] | None = None,
    orphan_sweep_task: asyncio.Task[None] | None = None,
    access_log_sink: AccessLogSink | None = None,
) -> None:
    """Shut the server down gracefully (B11).

    Idempotent: a second call while shutdown is in progress is a no-op.
    Exception-safe: one failing close hook is logged and never prevents the
    remaining cleanups. Bounded: every step is awaited within
    ``server.shutdown_timeout_seconds`` so shutdown cannot hang indefinitely.

    Order matters: request and background work is stopped first (no new work
    is started after this point), services are closed next, and storage is
    closed last so everything else can still reach the DB while tearing down.

    The guard flag is reset once teardown finishes so independent shutdown
    runs (e.g. across tests) are not blocked by a previous run.
    """
    global _shutdown_started, _shutting_down, _provider_registry, _quality_upgrade_service  # noqa: E501

    if _shutdown_started:
        return
    _shutdown_started = True
    try:
        logger.info("shutting_down_subshim")
        # Reject new HTTP requests once shutdown has begun so the bounded drain
        # can complete without new work arriving (engages the middleware 503).
        _shutting_down = True
        timeout = settings.server.shutdown_timeout_seconds

        # 1. Stop accepting new HTTP requests: uvicorn closes its listening
        #    sockets before running the lifespan shutdown, so no new request is
        #    accepted once we get here. Drain in-flight requests, bounded by the
        #    timeout; on timeout, force-cancel what remains so shutdown cannot
        #    hang on a stuck request.
        if _active_requests:
            logger.info("shutdown_draining_inflight", count=len(_active_requests))
            try:
                await asyncio.wait_for(_drain_active_requests(), timeout=timeout)
            except TimeoutError:
                logger.warning(
                    "shutdown_drain_timeout",
                    count=len(_active_requests),
                    timeout_seconds=timeout,
                )
                remaining = list(_active_requests)
                _active_requests.clear()
                for task in remaining:
                    task.cancel()
                if remaining:
                    # Wait for cancellation to propagate, without hanging on a
                    # task that ignores it.
                    await asyncio.gather(*remaining, return_exceptions=True)

        # 2. Stop background work: no new downloads or sweep passes after this.
        await _cancel_and_await(
            auto_update_task, timeout, "auto_update", stop_event=auto_update_stop
        )
        await _cancel_and_await(cache_sweep_task, timeout, "cache_sweep")
        await _cancel_and_await(orphan_sweep_task, timeout, "orphan_sweep")

        # 3. Close services and resources, each bounded and isolated from the
        #    others. Stream (background downloads) first, then quality upgrade,
        #    then enrichment, then providers, then storage last.
        if _stream_service is not None:
            await _bounded_close(_stream_service.aclose(), timeout, "stream")
        if _quality_upgrade_service is not None:
            await _bounded_close(
                _quality_upgrade_service.aclose(), timeout, "quality_upgrade"
            )
            _quality_upgrade_service = None
        if _enrichment_service is not None:
            await _bounded_close(_enrichment_service.close(), timeout, "enrichment")
        if _provider_registry is not None:
            await _bounded_close(
                _provider_registry.close_all(), timeout, "provider_registry"
            )
        # The provider registry (and its singleflight) is torn down on
        # shutdown. Clear the module-global so a subsequent get_provider_registry()
        # builds a fresh registry with a live singleflight instead of reusing a
        # shut-down one — this keeps independent server runs (e.g. across tests)
        # from polluting each other.
        _provider_registry = None
        if access_log_sink is not None:
            await _bounded_close(access_log_sink.stop(), timeout, "access_log")
        if _storage is not None:
            await _bounded_close(_storage.close(), timeout, "storage")
    finally:
        _shutdown_started = False
        _shutting_down = False


async def _drain_active_requests() -> None:
    """Wait until no in-flight HTTP requests remain."""
    while _active_requests:
        await asyncio.sleep(0.05)


async def _cancel_and_await(
    task: asyncio.Task[None] | None,
    timeout: float,
    subsystem: str,
    *,
    stop_event: asyncio.Event | None = None,
) -> None:
    """Signal stop, cancel a background task and await it within ``timeout``."""
    if task is None:
        return
    if stop_event is not None:
        stop_event.set()
    task.cancel()

    async def _await() -> None:
        with suppress(asyncio.CancelledError):
            await task

    await _bounded_close(_await(), timeout, subsystem)


async def _bounded_close(
    awaitable: Awaitable[None], timeout: float, subsystem: str
) -> None:
    """Await one teardown step, bounded by ``timeout``; never raises.

    A timeout or any error from one step is logged and shutdown continues
    with the next step: a failing resource close must not prevent the
    remaining cleanups. Log messages never contain secrets.
    """
    try:
        await asyncio.wait_for(awaitable, timeout=timeout)
    except asyncio.CancelledError:
        raise
    except TimeoutError:
        logger.warning(
            "shutdown_subsystem_timeout",
            subsystem=subsystem,
            timeout_seconds=timeout,
        )
    except Exception as exc:  # noqa: BLE001 - shutdown isolation
        logger.warning(
            "shutdown_subsystem_failed",
            subsystem=subsystem,
            error=str(exc) or type(exc).__name__,
        )


def _distribution_name(entry: ProviderCandidate) -> str | None:
    """Distribution name owning the entry point, parsed from ``source``."""
    if not entry.source or "#" not in entry.source:
        return None
    return entry.source.split("#", 1)[0]


def _provider_version(entry: ProviderCandidate) -> str | None:
    """Resolve a provider version from its owning distribution.

    ``entry.name`` is the entry point name (e.g. ``kion``) which differs from
    the distribution name (e.g. ``subshim-provider-kion``), so
    ``importlib.metadata.version(entry.name)`` raises PackageNotFoundError.
    The version is read from the distribution recorded in ``entry.source``.
    Built-in providers with no owning distribution report the core
    ``subshim`` version. Anything unresolvable returns None - it never raises.
    """
    if entry.id is None:
        return None
    dist_name = _distribution_name(entry)
    if not dist_name or dist_name == "unknown":
        try:
            return importlib.metadata.version("subshim")
        except importlib.metadata.PackageNotFoundError:
            return None
    try:
        return importlib.metadata.version(dist_name)
    except importlib.metadata.PackageNotFoundError:
        return None


def canonical_provider_type(value: str) -> str:
    """Map an upstream type to the provider entry point name.

    Config files historically write ``type: subsonic`` while the entry point
    is called ``subsonic_upstream``. Without the normalization the provider
    is not found and the service starts with no sources.
    """
    aliases = {"subsonic": "subsonic_upstream"}
    return aliases.get(value, value)


async def _load_providers() -> None:
    """Load providers through the candidate registry with load isolation."""
    registry = get_provider_registry()
    settings = get_settings()

    candidate_registry = ProviderCandidateRegistry()
    await candidate_registry.load_discovered(registry, settings)
    global _provider_candidate_registry
    _provider_candidate_registry = candidate_registry


async def _check_upstreams() -> None:
    """Check that the upstreams are reachable."""
    registry = get_provider_registry()
    for provider in registry.all():
        try:
            # A simple ping (for example a search with an empty query)
            await call_provider(registry, provider, "search", "", limit=1)
            logger.info("upstream_healthy", provider=provider.id)
        except Exception as _:
            logger.warning("upstream_unhealthy", provider=provider.id)
            # ruff: noqa: BLE001


_app: FastAPI | None = None


class _RequestLoggingMiddleware:
    """INFO access log for every HTTP request (gated by logging.access).

    Emits one line per request with R3 access fields: ``method``, ``path``
    (query masked per R3, secrets scrubbed), ``status`` and ``dur`` (ms,
    one decimal). Applies to all routes including errors and 503s; suppressed
    when ``logging.access`` is false. No duplicate line: exactly one emit per
    request, even on exceptions. When an optional persistent access-log sink
    is configured, the same requests are enqueued as sanitized JSONL records
    independently of ``logging.access``.
    """

    def __init__(
        self, app: ASGIApp, *, access_log_sink: AccessLogSink | None = None
    ) -> None:
        self.app = app
        self.access_log_sink = access_log_sink

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        settings = get_settings()
        stdout_enabled = settings.logging.access
        sink = self.access_log_sink

        # Reject new HTTP requests once shutdown has begun so the bounded
        # drain can complete without new work arriving. The rejection is one
        # access-log INFO line with status=503 (R4/R7), not a WARN.
        if _shutting_down:
            started = time.perf_counter()
            path = _access_path(scope) if stdout_enabled else ""
            body = b"Service Unavailable"
            await send(
                {
                    "type": "http.response.start",
                    "status": 503,
                    "headers": [[b"content-type", b"text/plain"]],
                }
            )
            await send({"type": "http.response.body", "body": body})
            duration_ms = (time.perf_counter() - started) * 1000.0
            if stdout_enabled:
                logger.info(
                    "access",
                    method=str(scope.get("method", "")),
                    path=path,
                    status=503,
                    dur=round(duration_ms, 1),
                )
            if sink is not None:
                sink.log_request(
                    scope,
                    status=503,
                    duration_ms=duration_ms,
                    response_size=len(body),
                )
            return

        if not stdout_enabled and sink is None:
            await self.app(scope, receive, send)
            return

        masked_path = _access_path(scope) if stdout_enabled else ""
        started = time.perf_counter()
        response_status: int | None = None
        response_size = 0
        logged = False

        def emit(status: int) -> None:
            nonlocal logged
            if logged:
                return
            logged = True
            logger.info(
                "access",
                method=str(scope.get("method", "")),
                path=masked_path,
                status=status,
                dur=round((time.perf_counter() - started) * 1000, 1),
            )

        async def send_wrapper(message: Message) -> None:
            nonlocal response_status, response_size
            if message["type"] == "http.response.start":
                response_status = int(message["status"])
                if stdout_enabled:
                    emit(response_status)
            await send(message)
            if message["type"] == "http.response.body":
                body = message.get("body")
                if body:
                    response_size += len(body)

        request_task: asyncio.Task[None] | None = None
        try:
            request_task = asyncio.current_task()
            if request_task is not None:
                _active_requests.add(request_task)
            await self.app(scope, receive, send_wrapper)
        except Exception:
            if stdout_enabled and not logged:
                emit(response_status or 500)
            raise
        finally:
            if stdout_enabled and not logged:
                emit(response_status or 500)
            if sink is not None:
                final_status = response_status if response_status is not None else 500
                sink.log_request(
                    scope,
                    status=final_status,
                    duration_ms=(time.perf_counter() - started) * 1000.0,
                    response_size=response_size,
                )
            if request_task is not None:
                _active_requests.discard(request_task)


def _access_path(scope: Scope) -> str:
    """Return the masked request path+query for access log lines."""
    path = str(scope.get("path", ""))
    query = scope.get("query_string", b"")
    if isinstance(query, bytes):
        query = query.decode("utf-8", errors="replace")
    query = str(query)
    return sanitize_url(f"{path}?{query}" if query else path)


class _MetricsMiddleware:
    """Record HTTP request count, status and latency by matched route template.

    The metrics scrape endpoint is excluded from its own instrumentation.
    Labels never include the raw request path, query string or path params;
    unmatched requests use a fixed ``unmatched`` route label.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        metrics: Metrics,
        excluded_path: str | None,
    ) -> None:
        self.app = app
        self.metrics = metrics
        self.excluded_path = excluded_path

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path", ""))
        if self.excluded_path is not None and path == self.excluded_path:
            await self.app(scope, receive, send)
            return

        started = time.perf_counter()
        response_status: int | None = None
        observed = False

        async def send_wrapper(message: Message) -> None:
            nonlocal response_status
            if message["type"] == "http.response.start":
                response_status = int(message["status"])
            await send(message)

        def observe() -> None:
            nonlocal observed
            if observed:
                return
            observed = True
            route = scope.get("route")
            route_path = getattr(route, "path", None)
            if self.excluded_path is not None and route_path == self.excluded_path:
                return
            try:
                self.metrics.observe_http_request(
                    method=scope.get("method", ""),
                    route=route_path if route is not None else "unmatched",
                    status=response_status if response_status is not None else 500,
                    duration_seconds=time.perf_counter() - started,
                )
            except Exception:
                logger.warning("http_metrics_update_failed", exc_info=True)

        with use_metrics(self.metrics):
            try:
                await self.app(scope, receive, send_wrapper)
            except BaseException:
                observe()
                raise
            finally:
                observe()


def create_app(config_path: Path | None = None) -> FastAPI:
    global _config_path, _config_missing
    _config_path = config_path
    _config_missing = config_path is not None and not config_path.exists()
    settings = get_settings()
    configure_logging(settings.logging)
    metrics_enabled = settings.observability.metrics_enabled
    metrics_path = settings.observability.metrics_path
    app_metrics = configure_metrics(enabled=metrics_enabled)

    app = FastAPI(
        title="Subshim",
        version=__version__,
        description="Subsonic proxy to multiple music sources",
        lifespan=lifespan,
        docs_url="/docs" if settings.server.debug else None,
        redoc_url=None,
    )
    # Per-upstream reachability state (R5) lives on app state, injected into
    # the relay routes via request.app.state — no module-level singleton.
    app.state.upstream_state = UpstreamState()
    app.state.metrics = app_metrics
    access_log_sink: AccessLogSink | None = None
    if settings.logging.access_log.enabled:
        access_log_sink = AccessLogSink(
            Path(settings.logging.access_log.dir),
            retention_days=settings.logging.access_log.retention_days,
        )
    app.state.access_log_sink = access_log_sink
    app.add_middleware(SubsonicErrorMiddleware)
    # Outermost so it records the status after error-layer envelope mapping.
    app.add_middleware(_RequestLoggingMiddleware, access_log_sink=access_log_sink)
    app.add_middleware(
        _MetricsMiddleware,
        metrics=app_metrics,
        excluded_path=metrics_path if metrics_enabled else None,
    )

    # CORS
    if settings.server.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.server.cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    # One error layer for /rest/*: Subsonic envelopes, format-aware errors
    register_error_handlers(app)

    # Include API routes (relay is a catch-all, so it goes last)
    app.include_router(api_router)

    from subshim.api.routers.relay import router as relay_router

    app.include_router(relay_router)

    # Health & metrics (no auth)
    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    if metrics_enabled:

        @app.get(metrics_path)
        async def metrics_endpoint() -> Response:
            try:
                content = app_metrics.render()
            except Exception:
                logger.warning("metrics_endpoint_render_failed", exc_info=True)
                content = b""
            return Response(content=content, media_type=METRICS_CONTENT_TYPE)

    return app


def get_app(config_path: Path | None = None) -> FastAPI:
    global _app
    if _app is None:
        _app = create_app(config_path=config_path)
    return _app


# Lazy app creation - use get_app() to get the FastAPI instance
