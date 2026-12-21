"""Live Service-layer wiring for the MCP server."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from subshim.core.config import Settings, load_config
from subshim.core.models import Track
from subshim.core.provider import ProviderRegistry, SearchResult
from subshim.core.provider_registry import ProviderCandidateRegistry
from subshim.services import diagnose_service, library_index, status_service
from subshim.services.diagnose_service import DiagnoseResult, DiagnoseTrackResult
from subshim.services.library import LibraryService
from subshim.services.library_index import IndexAddResult
from subshim.services.status_service import StatusPayload
from subshim.storage.sqlite import SQLiteTrackIndex


class LiveServices:
    """Construct Service-layer objects from the same config the CLI uses."""

    def __init__(self, config_path: Path | None = None) -> None:
        self._config_path = config_path

    def _settings(self) -> Settings:
        return load_config(self._config_path)

    @asynccontextmanager
    async def _library_service(self) -> AsyncIterator[LibraryService]:
        settings = self._settings()
        registry = ProviderRegistry()
        candidates = ProviderCandidateRegistry()
        await candidates.load_discovered(registry, settings)
        # search/search_all never touch storage; mirroring `subshim search`
        # avoids opening or creating library.db for a read-only provider fan-out.
        storage = SQLiteTrackIndex(settings.storage.sqlite_path)
        try:
            yield LibraryService(provider_registry=registry, storage=storage)
        finally:
            await registry.close_all()

    async def library_status(self, *, db_path: Path | None = None) -> StatusPayload:
        return await status_service.status(db_path=db_path, settings=self._settings())

    def diagnose_self(self) -> DiagnoseResult:
        return diagnose_service.self_check(config_path=self._config_path)

    def diagnose_track(
        self,
        track_id: str,
        *,
        db_path: Path | None = None,
        local_path: Path | None = None,
    ) -> DiagnoseTrackResult:
        return diagnose_service.track_checks(
            track_id, db_path=db_path, local_path=local_path
        )

    async def search(self, query: str, *, limit: int) -> list[Track]:
        async with self._library_service() as service:
            return await service.search(query, limit=limit)

    async def search_all(self, query: str, *, limit: int) -> SearchResult:
        async with self._library_service() as service:
            return await service.search_all(
                query, limit=limit, artist_count=limit, album_count=limit
            )

    async def add_to_index(
        self,
        paths: list[str],
        *,
        db_path: Path | None = None,
        root: str | None = None,
        provider: str | None = None,
        external_id: str | None = None,
    ) -> IndexAddResult:
        return await library_index.add_paths_to_index(
            paths,
            settings=self._settings(),
            db_path=db_path,
            root=root,
            provider=provider,
            external_id=external_id,
        )
