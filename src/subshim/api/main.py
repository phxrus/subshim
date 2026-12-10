from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

import structlog
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from subshim.api.models import SubsonicError, SubsonicErrorResponse, SubsonicStatus
from subshim.api.routes import router as api_router
from subshim.core.config import get_settings
from subshim.core.provider import ProviderRegistry
from subshim.core.storage import TrackIndex
from subshim.services.library import LibraryService
from subshim.services.stream import StreamService

logger = structlog.get_logger()


# Глобальные экземпляры (DI)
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
        # Ленивая инициализация - будет создана при первом обращении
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
        )
    return _stream_service


# Период TTL-очистки кэша: 5 минут. Фиксированный интервал даёт предсказуемую
# задержку удаления (не больше cache_ttl + 5 минут) и не зависит от значения
# cache_ttl; сам запрос к SQLite-индексу дешёвый.
_CACHE_SWEEP_INTERVAL_SECONDS = 300.0


async def _cache_sweep_loop(storage: TrackIndex, ttl_minutes: int) -> None:
    """Периодически удалять просроченные tmp-треки (storage_mode=cache)."""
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
    global _provider_registry, _storage, _library_service, _stream_service  # noqa: PLW0602

    # Startup
    logger.info("starting_subshim", version="0.1.0")

    # Инициализация storage
    _storage = get_storage()
    await _storage.initialize()

    # TTL-очистка кэша: только для storage_mode=cache с ненулевым cache_ttl
    settings = get_settings()
    cache_sweep_task: asyncio.Task[None] | None = None
    if settings.storage_mode == "cache" and settings.cache_ttl > 0:
        cache_sweep_task = asyncio.create_task(
            _cache_sweep_loop(_storage, settings.cache_ttl),
            name="cache-sweeper",
        )

    # Загрузка провайдеров через entry_points
    await _load_providers()

    # Health check upstream'ов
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
    """Привести тип upstream'а к имени entry point провайдера.

    В конфиге исторически пишут ``type: subsonic``, а entry point
    называется ``subsonic_upstream``. Без нормализации провайдер не
    находится и сервис поднимается без источников.
    """
    aliases = {"subsonic": "subsonic_upstream"}
    return aliases.get(value, value)


async def _load_providers() -> None:
    """Загрузить провайдеров через entry_points с проверкой версии плагина."""
    from subshim.core.plugin_discovery import discover_entry_points

    registry = get_provider_registry()
    settings = get_settings()

    for entry_point in discover_entry_points():
        try:
            provider_class = entry_point.load()
            # Находим конфиг для этого провайдера
            upstream_config = next(
                (
                    u
                    for u in settings.upstreams
                    if canonical_provider_type(u.type) == entry_point.name
                ),
                None,
            )
            if upstream_config:
                provider = provider_class(upstream_config.model_dump())
                registry.register(
                    provider,
                    default=upstream_config.default,
                    search_target=upstream_config.search_target,
                    timeout=upstream_config.timeout,
                )
                logger.info("provider_loaded", provider=entry_point.name)
            else:
                logger.warning(
                    "provider_no_config",
                    provider=entry_point.name,
                    configured_types=[u.type for u in settings.upstreams],
                )
        except Exception as _:
            logger.error("provider_load_failed", provider=entry_point.name)
            # ruff: noqa: BLE001


async def _check_upstreams() -> None:
    """Проверить доступность upstream'ов."""
    registry = get_provider_registry()
    for provider in registry.all():
        try:
            # Простой ping (например, search с пустым запросом)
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
        version="0.1.0",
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

    # Include API routes
    app.include_router(api_router)

    # Health & metrics (no auth)
    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "version": "0.1.0"}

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
