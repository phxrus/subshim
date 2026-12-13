from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

import structlog
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from subshim import __version__
from subshim.adapters.lrclib import LrclibClient
from subshim.api.models import SubsonicError, SubsonicErrorResponse, SubsonicStatus
from subshim.api.routes import router as api_router
from subshim.core.config import get_settings
from subshim.core.provider import ProviderRegistry
from subshim.core.storage import TrackIndex
from subshim.services.library import LibraryService
from subshim.services.lyrics import LyricsService
from subshim.services.stream import StreamService

logger = structlog.get_logger()


# Global instances (DI)
_provider_registry: ProviderRegistry | None = None
_storage: TrackIndex | None = None
_library_service: LibraryService | None = None
_stream_service: StreamService | None = None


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


def get_stream_service() -> StreamService:
    global _stream_service
    if _stream_service is None:
        _stream_service = StreamService(
            provider_registry=get_provider_registry(),
            storage=get_storage(),
            lyrics_service=LyricsService(LrclibClient.create_default()),
        )
    return _stream_service


# Cache TTL sweep period: 5 minutes. A fixed interval gives a predictable
# deletion lag (at most cache_ttl + 5 minutes) and does not depend on the
# cache_ttl value; the SQLite index query itself is cheap.
_CACHE_SWEEP_INTERVAL_SECONDS = 300.0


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


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Startup / shutdown."""
    global _provider_registry, _storage, _library_service, _stream_service  # noqa: PLW0602 - module-global service wiring in lifespan

    # Startup
    logger.info("starting_subshim", version="0.1.0")

    # Initialize storage
    _storage = get_storage()
    await _storage.initialize()

    # Cache TTL sweep: only for storage_mode=cache with a non-zero cache_ttl
    settings = get_settings()
    cache_sweep_task: asyncio.Task[None] | None = None
    if settings.storage_mode == "cache" and settings.cache_ttl > 0:
        cache_sweep_task = asyncio.create_task(
            _cache_sweep_loop(_storage, settings.cache_ttl),
            name="cache-sweeper",
        )

    # Load providers through entry_points
    await _load_providers()

    # Health check the upstreams
    await _check_upstreams()

    yield

    # Shutdown
    logger.info("shutting_down_subshim")
    if cache_sweep_task is not None:
        cache_sweep_task.cancel()
        with suppress(asyncio.CancelledError):
            await cache_sweep_task
    if _stream_service is not None:
        await _stream_service.aclose()
    if _provider_registry:
        await _provider_registry.close_all()
    if _storage:
        await _storage.close()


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
    from subshim.core.provider_registry import ProviderCandidateRegistry

    registry = get_provider_registry()
    settings = get_settings()

    candidate_registry = ProviderCandidateRegistry()
    await candidate_registry.load_discovered(registry, settings)


async def _check_upstreams() -> None:
    """Check that the upstreams are reachable."""
    registry = get_provider_registry()
    for provider in registry.all():
        try:
            # A simple ping (for example a search with an empty query)
            await provider.search("", limit=1)
            logger.info("upstream_healthy", provider=provider.id)
        except Exception as _:
            logger.warning("upstream_unhealthy", provider=provider.id)
            # ruff: noqa: BLE001


_app: FastAPI | None = None


def create_app() -> FastAPI:
    settings = get_settings()

    app = FastAPI(
        title="Subshim",
        version=__version__,
        description="Subsonic proxy to multiple music sources",
        lifespan=lifespan,
        docs_url="/docs" if settings.server.debug else None,
        redoc_url=None,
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

    # Global exception handler for Subsonic format
    @app.exception_handler(Exception)
    async def subsonic_exception_handler(request: Request, exc: Exception) -> Response:
        logger.error("unhandled_error", path=request.url.path, error=str(exc))
        return JSONResponse(
            content=SubsonicErrorResponse(
                status=SubsonicStatus.FAILED,
                error=SubsonicError(code=0, message="Internal server error"),
            ).model_dump(mode="json", by_alias=True),
            status_code=500,
            media_type="application/xml",
        )

    # Include API routes (relay is a catch-all, so it goes last)
    app.include_router(api_router)

    from subshim.api.routers.relay import router as relay_router

    app.include_router(relay_router)

    # Health & metrics (no auth)
    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    if settings.observability.metrics_enabled:

        @app.get(settings.observability.metrics_path)
        async def metrics() -> Response:
            from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

            return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app


def get_app() -> FastAPI:
    global _app
    if _app is None:
        _app = create_app()
    return _app


# Lazy app creation - use get_app() to get the FastAPI instance
