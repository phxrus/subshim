"""Trash retention sweep for ``<library>/.trash/`` (roadmap 3.2.4).

``replace_track`` moves the superseded file into ``<library>/.trash/``, where
``<library>`` is the configured downloads or persisted root. This module is
the single place that knows the trash directory name and applies the
configured retention to it: files inside ``.trash/`` older than the retention
are deleted, and nothing outside a trash directory is ever touched.

Retention age is measured from the file's mtime inside the trash. A file
whose mtime is at or above the cutoff (exactly ``retention_days`` old) is
kept: only entries strictly older than the retention are purged.
"""

from __future__ import annotations

import asyncio
import shutil
import stat as stat_module
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import structlog

logger = structlog.get_logger()

TRASH_DIR_NAME = ".trash"
SECONDS_PER_DAY = 86400
NANOS_PER_DAY = SECONDS_PER_DAY * 1_000_000_000
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class TrashEntry:
    """One trashed file: its library root, relative path, and age."""

    root: str
    path: str
    age_days: float


@dataclass(frozen=True)
class TrashPurgeResult:
    """Outcome of one trash retention sweep."""

    retention_days: int
    dry_run: bool
    purged: tuple[TrashEntry, ...]
    kept: tuple[TrashEntry, ...]


def trash_dir(library_root: str | Path) -> Path:
    """Return the canonical trash directory for a library root."""
    return Path(library_root) / TRASH_DIR_NAME


def _safe_relative_path(relative_path: str | Path) -> Path:
    """Return ``relative_path`` as a Path, rejecting paths that escape the root.

    Absolute paths and any path containing a ``..`` component would resolve
    outside ``library_root`` (and therefore outside ``<library>/.trash/``), so
    they are rejected before anything is joined or moved.
    """
    path = Path(relative_path)
    if path.is_absolute():
        raise ValueError(_trash_error("absolute", relative_path))
    if ".." in path.parts:
        raise ValueError(_trash_error("parent traversal", relative_path))
    return path


def _trash_error(kind: str, relative_path: str | Path) -> str:
    return f"refusing to move {kind} path outside trash: {relative_path!r}"


def move_to_trash(
    library_root: str | Path, relative_path: str | Path
) -> tuple[Path, Path]:
    """Move ``library_root / relative_path`` into ``library_root/.trash/``.

    The file is moved to ``<library_root>/.trash/<relative_path>``, preserving
    its relative subpath. When a destination already exists, a deterministic
    non-clobbering name is used: ``<stem>-copy<N><suffix>`` (starting at N=1).

    Args:
        library_root: The library root directory.
        relative_path: Path of the file to move, relative to ``library_root``.

    Returns:
        A tuple of ``(source, destination)`` — the original path and the path
        it was moved to (possibly renamed to avoid clobbering).

    Raises:
        ValueError: if ``relative_path`` is absolute or contains ``..``,
            since either would escape ``<library>/.trash/``.
    """
    root = Path(library_root)
    relative = _safe_relative_path(relative_path)
    source = root / relative
    destination = trash_dir(root) / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() or destination.is_symlink():
        destination = _non_clobbering_name(destination)
    shutil.move(str(source), str(destination))
    return source, destination


def _non_clobbering_name(path: Path) -> Path:
    """Return ``<stem>-copy<N><suffix>`` with the first unused N starting at 1."""
    stem = path.stem
    suffix = path.suffix
    parent = path.parent
    counter = 1
    while True:
        candidate = parent / f"{stem}-copy{counter}{suffix}"
        if not candidate.exists() and not candidate.is_symlink():
            return candidate
        counter += 1


async def purge_trash(
    roots: Mapping[str, str | Path],
    retention_days: int,
    *,
    dry_run: bool = False,
    now: datetime | None = None,
) -> TrashPurgeResult:
    """Delete trash entries older than ``retention_days`` days.

    Args:
        roots: Library root name to directory path (``downloads``, ``persisted``).
        retention_days: Entries strictly older than this many days are purged.
            ``0`` keeps the trash forever and deletes nothing.
        dry_run: Report what would be deleted without touching any file.
        now: Reference time for the age calculation (tests); default UTC now.

    Returns:
        The purged and kept entries, sorted by root and relative path.
    """
    if retention_days < 0:
        raise ValueError("retention_days must be non-negative")
    current = now if now is not None else datetime.now(UTC)
    delta = current - _EPOCH
    now_ns = (
        delta.days * SECONDS_PER_DAY + delta.seconds
    ) * 1_000_000_000 + delta.microseconds * 1000
    return await asyncio.to_thread(_purge_sync, roots, retention_days, dry_run, now_ns)


def _purge_sync(
    roots: Mapping[str, str | Path],
    retention_days: int,
    dry_run: bool,
    now_ns: int,
) -> TrashPurgeResult:
    cutoff_ns = now_ns - retention_days * NANOS_PER_DAY
    purged: list[TrashEntry] = []
    kept: list[TrashEntry] = []
    for root_name in sorted(roots):
        directory = trash_dir(roots[root_name])
        if not directory.is_dir():
            continue
        entries: list[tuple[Path, int]] = []
        for path in directory.rglob("*"):
            try:
                entry_stat = path.lstat()
            except OSError as exc:
                logger.error("trash stat failed", path=str(path), error=str(exc))
                continue
            if stat_module.S_ISDIR(entry_stat.st_mode):
                continue
            entries.append((path, entry_stat.st_mtime_ns))
        for path, mtime_ns in sorted(entries, key=lambda item: item[0].as_posix()):
            age_days = max(now_ns - mtime_ns, 0) / NANOS_PER_DAY
            entry = TrashEntry(
                root=root_name,
                path=path.relative_to(directory).as_posix(),
                age_days=round(age_days, 2),
            )
            if retention_days == 0 or mtime_ns >= cutoff_ns:
                kept.append(entry)
                continue
            if not dry_run:
                try:
                    path.unlink()
                except OSError as exc:
                    logger.error("trash delete failed", path=str(path), error=str(exc))
                    kept.append(entry)
                    continue
            purged.append(entry)
        if not dry_run:
            _prune_empty_dirs(directory)
    return TrashPurgeResult(
        retention_days=retention_days,
        dry_run=dry_run,
        purged=tuple(purged),
        kept=tuple(kept),
    )


def _prune_empty_dirs(directory: Path) -> None:
    """Remove empty subdirectories of the trash, never the trash itself."""
    subdirs: list[Path] = []
    for path in directory.rglob("*"):
        try:
            entry_stat = path.lstat()
        except OSError as exc:
            logger.debug("trash stat failed", path=str(path), error=str(exc))
            continue
        if stat_module.S_ISDIR(entry_stat.st_mode):
            subdirs.append(path)
    for subdir in sorted(subdirs, key=lambda path: len(path.parts), reverse=True):
        try:
            subdir.rmdir()
        except OSError as exc:
            logger.debug("trash subdir not pruned", path=str(subdir), error=str(exc))
