"""Write local library files into the local library index (ADR-0015).

The MCP adapter's ``add_to_index`` tool records observations of files that
already live under the configured ``downloads`` or ``persisted`` root. It never
moves, copies, renames or tags a file: it only stats and hashes the file and
upserts one ``library_files`` row (plus the optional provider attribution).
Paths are validated before anything is written, so a path outside the
configured roots, a directory or a missing file becomes a structured error
entry instead of touching the index.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from subshim.core.config import Settings, default_data_dir
from subshim.storage.sqlite_index import LibraryIndexStore

_ROOTS = ("downloads", "persisted")


@dataclass(frozen=True)
class IndexAddEntry:
    """Outcome for one requested path."""

    path: str
    root: str | None
    local_path: str | None
    status: str  # "added", "updated" or "error"
    file_size: int | None = None
    mtime_ns: int | None = None
    content_hash: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class IndexAddResult:
    """Structured result of adding one or more paths to the library index."""

    added: int
    updated: int
    failed: int
    entries: list[IndexAddEntry]


def _library_root_dirs(settings: Settings) -> dict[str, Path]:
    return {
        "downloads": Path(settings.download.downloads_dir).expanduser().resolve(),
        "persisted": Path(settings.download.persisted_dir).expanduser().resolve(),
    }


def _resolve_file(
    raw_path: str,
    root_hint: str | None,
    root_dirs: dict[str, Path],
) -> tuple[str, Path, str]:
    """Return ``(root, resolved_path, local_path)`` or raise ValueError."""
    if not raw_path.strip():
        raise ValueError("path must not be empty")

    raw = Path(raw_path).expanduser()
    if raw.is_absolute():
        try:
            resolved = raw.resolve(strict=True)
        except OSError as exc:
            raise ValueError(f"file not found: {raw_path}") from exc
        matches = [name for name in _ROOTS if resolved.is_relative_to(root_dirs[name])]
        matches.sort(key=lambda name: len(root_dirs[name].parts), reverse=True)
        if root_hint is not None:
            if root_hint not in matches:
                raise ValueError(f"path is outside the {root_hint} root: {raw_path}")
            root_name = root_hint
        elif matches:
            root_name = matches[0]
        else:
            raise ValueError(
                f"path is outside the configured library roots: {raw_path}"
            )
        if not resolved.is_file():
            raise ValueError(f"path is not a regular file: {raw_path}")
        local_path = resolved.relative_to(root_dirs[root_name]).as_posix()
        return root_name, resolved, local_path

    candidates = [root_hint] if root_hint is not None else list(_ROOTS)
    for name in candidates:
        candidate = root_dirs[name] / raw
        if not candidate.exists():
            continue
        try:
            resolved = candidate.resolve(strict=True)
        except OSError:
            continue
        if not resolved.is_relative_to(root_dirs[name]):
            continue
        if not resolved.is_file():
            raise ValueError(f"path is not a regular file: {raw_path}")
        local_path = resolved.relative_to(root_dirs[name]).as_posix()
        return name, resolved, local_path

    if root_hint is not None:
        raise ValueError(f"file not found under the {root_hint} root: {raw_path}")
    raise ValueError(f"file not found under downloads or persisted roots: {raw_path}")


async def add_paths_to_index(
    paths: Sequence[str],
    *,
    settings: Settings,
    db_path: Path | None = None,
    root: str | None = None,
    provider: str | None = None,
    external_id: str | None = None,
) -> IndexAddResult:
    """Add local files under the configured library roots to the index.

    Relative paths are resolved against the named root, or searched under
    ``downloads`` then ``persisted`` when no root is given. Absolute paths must
    resolve inside one of the configured roots. Files already indexed under the
    same ``(root, local_path)`` are updated in place and reported as
    ``updated``; new rows are reported as ``added``. A per-file failure is
    recorded in ``entries`` and counted in ``failed`` without stopping the
    remaining paths.
    """
    if not paths:
        raise ValueError("At least one path is required")
    if root is not None and root not in _ROOTS:
        raise ValueError("root must be 'downloads' or 'persisted'")
    if (provider is None) != (external_id is None):
        raise ValueError("provider and external_id must be provided together")

    root_dirs = _library_root_dirs(settings)
    index_path = (
        Path(db_path)
        if db_path is not None
        else Path(default_data_dir()) / "library-index.db"
    )
    store = LibraryIndexStore(index_path)
    await store.initialize()
    entries: list[IndexAddEntry] = []
    added = 0
    updated = 0
    failed = 0
    try:
        last_scan = await store.last_scan_id()
        # Rows added outside a scan keep the newest scan id, or 0 if none exists.
        scan_id = last_scan if last_scan is not None else 0
        for raw in paths:
            raw_text = str(raw)
            try:
                root_name, resolved, local_path = _resolve_file(
                    raw_text, root, root_dirs
                )
            except ValueError as exc:
                entries.append(
                    IndexAddEntry(
                        path=raw_text,
                        root=root,
                        local_path=None,
                        status="error",
                        error=str(exc),
                    )
                )
                failed += 1
                continue
            stat = resolved.stat()
            content_hash = await store.hash_file(resolved)
            if content_hash is None:
                entries.append(
                    IndexAddEntry(
                        path=raw_text,
                        root=root_name,
                        local_path=local_path,
                        status="error",
                        error="cannot read file",
                    )
                )
                failed += 1
                continue
            attribution = await store.get_attribution(
                root=root_name, local_path=local_path
            )
            existed = attribution is not None
            effective_provider = (
                provider
                if provider is not None
                else (attribution[0] if attribution is not None else None)
            )
            effective_external_id = (
                external_id
                if external_id is not None
                else (attribution[1] if attribution is not None else None)
            )
            now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
            try:
                await store.upsert_file(
                    root=root_name,
                    local_path=local_path,
                    file_size=stat.st_size,
                    mtime_ns=stat.st_mtime_ns,
                    provider=effective_provider,
                    external_id=effective_external_id,
                    content_hash=content_hash,
                    first_seen_at=now,
                    last_seen_at=now,
                    last_scan_id=scan_id,
                )
            except Exception as exc:  # noqa: BLE001 - report index write failures per file
                entries.append(
                    IndexAddEntry(
                        path=raw_text,
                        root=root_name,
                        local_path=local_path,
                        status="error",
                        error=f"failed to write index: {exc}",
                    )
                )
                failed += 1
                continue
            status = "updated" if existed else "added"
            if existed:
                updated += 1
            else:
                added += 1
            entries.append(
                IndexAddEntry(
                    path=raw_text,
                    root=root_name,
                    local_path=local_path,
                    status=status,
                    file_size=stat.st_size,
                    mtime_ns=stat.st_mtime_ns,
                    content_hash=content_hash,
                )
            )
    finally:
        await store.close()
    return IndexAddResult(
        added=added,
        updated=updated,
        failed=failed,
        entries=entries,
    )
