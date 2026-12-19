"""Read-only status service for the library index and providers.

Business logic for ``subshim status``: index summary (counts, last scan),
trash count, and provider summary (configured/loaded + declared capabilities).
The CLI only parses args, calls these public functions, formats output, and
sets exit codes. Nothing here touches the network or mutates anything.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from subshim.core.config import default_data_dir
from subshim.core.provider import (
    ProviderRegistry as CoreProviderRegistry,
)
from subshim.core.provider_registry import ProviderCandidateRegistry
from subshim.services.trash import trash_dir
from subshim.storage.sqlite_index import LibraryIndexStore


@dataclass(frozen=True)
class IndexSummary:
    """Read-only summary of the library index database."""

    path: str
    exists: bool
    user_version: int | None
    expected_version: int
    total: int
    downloads: int
    persisted: int
    last_scan_id: int | None
    error: str | None = None


async def index_summary(db_path: Path | None = None) -> IndexSummary:
    """Return a read-only summary of the library index database.

    Never mutates the database: only ``SELECT``/``PRAGMA`` reads are used.
    If the database cannot be opened, returns ``exists=False`` with the error
    text instead of raising.
    """
    path = Path(db_path) if db_path else Path(default_data_dir()) / "library-index.db"
    store = LibraryIndexStore(path)
    try:
        await store.initialize()
    except (RuntimeError, sqlite3.Error) as exc:
        return IndexSummary(
            path=str(path),
            exists=False,
            user_version=None,
            expected_version=LibraryIndexStore.USER_VERSION,
            total=0,
            downloads=0,
            persisted=0,
            last_scan_id=None,
            error=str(exc),
        )
    try:
        total = await store.total_count()
        downloads = await store.root_count("downloads")
        persisted = await store.root_count("persisted")
        last_scan = await store.last_scan_id()
        user_version = await store.user_version()
    finally:
        await store.close()
    return IndexSummary(
        path=str(path),
        exists=True,
        user_version=user_version,
        expected_version=LibraryIndexStore.USER_VERSION,
        total=total,
        downloads=downloads,
        persisted=persisted,
        last_scan_id=last_scan,
    )


@dataclass(frozen=True)
class TrashSummary:
    """Read-only trash summary across library roots."""

    roots: dict[str, int]
    total: int


async def trash_summary(roots: dict[str, str]) -> TrashSummary:
    """Count files under each library root's ``.trash/`` directory (read-only)."""
    counts: dict[str, int] = {}
    total = 0
    for root_name, root_path in roots.items():
        td = trash_dir(root_path)
        count = 0
        if td.is_dir():
            try:
                count = sum(1 for _ in td.iterdir())
            except OSError:
                count = 0
        counts[root_name] = count
        total += count
    return TrashSummary(roots=counts, total=total)


@dataclass(frozen=True)
class ProviderSummary:
    """One provider candidate's status."""

    name: str
    id: str | None
    source: str | None
    declared_plugin_api: str | None
    status: str
    reason: str | None
    error: str | None
    capabilities: list[str]


async def provider_summary(settings: Any) -> list[ProviderSummary]:
    """Return every provider candidate's status with declared capabilities.

    Reuses the ``subshim.providers`` entry point registry via
    :class:`ProviderCandidateRegistry`; no CLI-side duplication of entry-point
    discovery or capability mapping.
    """
    core_registry = CoreProviderRegistry()
    candidate_registry = ProviderCandidateRegistry()
    await candidate_registry.load_discovered(core_registry, settings)

    result: list[ProviderSummary] = []
    for c in candidate_registry.candidates():
        result.append(
            ProviderSummary(
                name=c.name,
                id=c.id,
                source=c.source,
                declared_plugin_api=c.declared_plugin_api,
                status=c.status.value,
                reason=c.reason,
                error=c.error,
                capabilities=[cap.value for cap in (c.declared_capabilities or [])],
            )
        )
    return result


@dataclass(frozen=True)
class StatusPayload:
    """Full ``subshim status`` payload."""

    index: IndexSummary
    trash: TrashSummary
    providers: list[ProviderSummary]


async def status(
    db_path: Path | None = None,
    settings: Any | None = None,
) -> StatusPayload:
    """Build the full status payload (read-only)."""
    from subshim.core.config import get_settings

    if settings is None:
        settings = get_settings()
    index = await index_summary(db_path)
    roots: dict[str, str] = {}
    if settings.storage.sqlite_path:
        parent = str(Path(settings.storage.sqlite_path).parent)
        roots["downloads"] = parent
        roots["persisted"] = parent
    trash = await trash_summary(roots)
    providers = await provider_summary(settings)
    return StatusPayload(index=index, trash=trash, providers=providers)
