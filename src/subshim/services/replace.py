"""Track replacement unit with verify → swap → rollback.

Implements atomic track replacement with safety guarantees:
- Verify: new file matches expected size and SHA-256 hash
- Swap: move old → library/.trash/ (same filesystem), new → old path
- Update: index row with new file metadata
- Rollback: on any failure after trash move, restore old file and remove new

Trash location: <library root>/.trash/ (created as needed)
"""

from __future__ import annotations

import hashlib
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

import structlog

from subshim.core.config import get_settings
from subshim.services.trash import move_to_trash
from subshim.storage.sqlite_index import LibraryIndexStore

logger = structlog.get_logger()


@dataclass(frozen=True)
class RollbackOutcome:
    """What the rollback achieved after a failed replace.

    ``old_restored`` True means the old file is back at the library path, so
    the library looks exactly as it did before the attempt and the caller can
    report the original failure and leave it at that.

    ``old_restored`` False with ``stranded_at`` set is the double fault: the
    old bytes are still in the trash at ``stranded_at``, the library path
    holds nothing, and the index row still points at it. A caller must not
    treat the library as intact: it should surface ``stranded_at`` so the file
    is recovered by hand.
    """

    old_restored: bool
    stranded_at: Path | None = None


class ReplaceError(RuntimeError):
    """Raised when track replacement fails at any stage.

    ``rollback`` is filled in when the failure happened after the swap had
    started, and it says what the rollback managed to do. A caller that sees
    ``rollback.old_restored`` False must report the stranded file, not just
    the original error.
    """

    def __init__(self, *args: object, rollback: RollbackOutcome | None = None) -> None:
        super().__init__(*args)
        self.rollback = rollback


async def replace_track(
    *,
    new_temp_path: str | Path,
    expected_size: int,
    expected_hash: str,
    library_root: str,  # 'downloads' or 'persisted'
    library_local_path: str,  # path relative to library root
    index_store: LibraryIndexStore,
    non_clobbering_trash: bool = False,
    trash_mtime: float | None = None,
    atomic_replace: bool = False,
) -> None:
    """Replace a library track with verification and rollback safety.

    Args:
        new_temp_path: Path to the new file (temporary location)
        expected_size: Expected file size in bytes
        expected_hash: Expected lowercase SHA-256 hex digest
        library_root: Either 'downloads' or 'persisted'
        library_local_path: Path relative to library root
        index_store: Initialized LibraryIndexStore instance

    Raises:
        ReplaceError: If verification fails or any step after trash move fails
    """
    settings = get_settings()

    # Resolve library root to actual directory
    if library_root == "downloads":
        library_dir = Path(settings.download.downloads_dir)
    elif library_root == "persisted":
        library_dir = Path(settings.download.persisted_dir)
    else:
        msg = f"Invalid library root: {library_root!r}"
        msg += ". Expected 'downloads' or 'persisted'"
        raise ValueError(msg)

    old_path = library_dir / library_local_path
    new_path = Path(new_temp_path)
    trash_dir = library_dir / ".trash"
    trashed_path = trash_dir / library_local_path

    # 1. Verify new file matches expectations
    if not new_path.exists():
        raise ReplaceError(f"New file not found: {new_path}")

    actual_size = new_path.stat().st_size
    if actual_size != expected_size:
        raise ReplaceError(
            f"Size mismatch: expected {expected_size}, got {actual_size} for {new_path}"
        )

    actual_hash = await _hash_file(new_path)
    if actual_hash is None:
        raise ReplaceError(f"Cannot read new file: {new_path}")
    if actual_hash != expected_hash.lower():
        raise ReplaceError(
            f"Hash mismatch: expected {expected_hash}, got {actual_hash} for {new_path}"
        )

    # 2. Prepare trash directory
    try:
        trash_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise ReplaceError(f"Cannot create trash directory {trash_dir}: {e}") from e

    # Track state for rollback
    trash_move_done = False
    new_moved_to_library = False

    try:
        # 3. Atomic swap phase (same-filesystem moves)
        # 3a. Move old → trash (if old exists)
        if old_path.exists():
            try:
                if non_clobbering_trash:
                    _source, trashed_path = move_to_trash(
                        library_dir, library_local_path
                    )
                else:
                    # Ensure trash subdirectory exists (same filesystem)
                    trashed_path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(old_path), str(trashed_path))
                trash_move_done = True
                if trash_mtime is not None:
                    try:
                        os.utime(trashed_path, (trash_mtime, trash_mtime))
                    except OSError as e:
                        raise ReplaceError(f"Failed to set trash mtime: {e}") from e
                logger.debug(
                    "moved old file to trash",
                    old=str(old_path),
                    trashed=str(trashed_path),
                )
            except OSError as e:
                raise ReplaceError(f"Failed to move old file to trash: {e}") from e
        # If old doesn't exist, we still proceed (treat as new file addition)

        # 3b. Move new → old path
        try:
            # Ensure destination parent exists
            old_path.parent.mkdir(parents=True, exist_ok=True)
            if atomic_replace:
                os.replace(str(new_path), str(old_path))
            else:
                shutil.move(str(new_path), str(old_path))
            new_moved_to_library = True
            logger.debug(
                "moved new file to library",
                new=str(new_path),
                old=str(old_path),
            )
        except OSError as e:
            raise ReplaceError(f"Failed to move new file to library path: {e}") from e

        # 4. Update index with new file metadata
        try:
            await _update_index_after_replace(
                index_store=index_store,
                library_root=library_root,
                library_local_path=library_local_path,
                file_path=old_path,  # now contains the new file
            )
            logger.debug(
                "updated index after replace",
                root=library_root,
                local_path=library_local_path,
            )
        except Exception as e:
            raise ReplaceError(f"Failed to update index: {e}") from e

    except Exception as exc:
        # 5. Rollback: restore old from trash, remove new from library
        outcome: RollbackOutcome | None = None
        if trash_move_done:
            outcome = await _rollback_trash_move(
                trashed_path=trashed_path,
                old_path=old_path,
                new_path=new_path,
                new_moved_to_library=new_moved_to_library,
            )
        elif new_moved_to_library:
            # Trash move never happened but new landed at old path:
            # old is gone (overwritten by new), remove new
            try:
                old_path.unlink()
                logger.debug(
                    "removed new file from library during rollback",
                    path=str(old_path),
                )
            except OSError as e:
                logger.error(
                    "failed to remove new file from library during rollback",
                    path=str(old_path),
                    error=str(e),
                )

        if outcome is not None and not outcome.old_restored:
            # Double fault: the old bytes are not back at the library path, so
            # a caller that only sees the original error would believe the
            # library is intact. Name both failures and say where the bytes
            # are, and keep the outcome on the exception for programmatic use.
            where = (
                f"the old file is still in the trash at {outcome.stranded_at}"
                if outcome.stranded_at is not None
                else "the old file is in neither the library path nor the trash"
            )
            raise ReplaceError(
                f"{exc}. Rollback also failed: {where}, {old_path} no longer "
                f"holds the track, and the index row still points at it - "
                f"recover the file by hand",
                rollback=outcome,
            ) from exc

        # Re-raise the original error
        raise


async def _hash_file(path: Path) -> str | None:
    """Return lowercase SHA-256 hex digest of file, or None if unreadable."""
    try:
        digest = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(64 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


async def _update_index_after_replace(
    *,
    index_store: LibraryIndexStore,
    library_root: str,
    library_local_path: str,
    file_path: Path,
) -> None:
    """Update index row with metadata from the replaced file."""
    if not file_path.exists():
        raise FileNotFoundError(f"File not found for indexing: {file_path}")

    stat = file_path.stat()
    file_size = stat.st_size
    mtime_ns = stat.st_mtime_ns
    content_hash = await _hash_file(file_path)

    if content_hash is None:
        raise ReplaceError(f"Cannot hash file for index update: {file_path}")

    # Get existing index row to preserve attribution fields
    provider = None
    external_id = None

    if index_store._conn is not None:
        cursor = index_store._conn.execute(
            """
            SELECT provider, external_id 
            FROM library_files 
            WHERE root = ? AND local_path = ?
            """,
            (library_root, library_local_path),
        )
        row = cursor.fetchone()
        if row:
            provider = row[0] if row[0] is not None else None
            external_id = row[1] if row[1] is not None else None

    # If we couldn't get existing values, we'll have to proceed with None
    # and accept that the update might set them to NULL
    # But given the usage pattern, the row should exist

    await index_store.upsert_file(
        root=library_root,
        local_path=library_local_path,
        provider=provider,
        external_id=external_id,
        file_size=file_size,
        mtime_ns=mtime_ns,
        content_hash=content_hash,
        first_seen_at="",  # Will be updated by upsert_file's ON CONFLICT
        last_seen_at="",  # Will be updated by upsert_file's ON CONFLICT
        last_scan_id=0,  # Will be updated by upsert_file's ON CONFLICT
    )


async def _rollback_trash_move(
    *,
    trashed_path: Path,
    old_path: Path,
    new_path: Path,
    new_moved_to_library: bool = False,
) -> RollbackOutcome:
    """Restore old file from trash and remove new file from library.

    Returns what was achieved. A failed restore is reported in the outcome
    instead of being only logged: that is the one rollback step whose failure
    leaves the old bytes somewhere other than the library path.
    """
    old_restored = False
    stranded_at: Path | None = None
    # 1. Move old file back from trash to original location
    if trashed_path.exists():
        try:
            # Ensure destination parent exists
            old_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(trashed_path), str(old_path))
            old_restored = True
            logger.debug(
                "restored old file from trash during rollback",
                trashed=str(trashed_path),
                old=str(old_path),
            )
        except OSError as e:
            stranded_at = trashed_path
            logger.error(
                "failed to restore old file from trash during rollback",
                trashed=str(trashed_path),
                old=str(old_path),
                error=str(e),
            )
            # Continue to try to remove new file

    # 2. Remove new file from library path (only if old was NOT restored there).
    #    If old was moved back from trash, old_path holds old content and must stay.
    if old_path.exists() and not old_restored:
        try:
            old_path.unlink()
            logger.debug(
                "removed new file from library during rollback",
                path=str(old_path),
            )
        except OSError as e:
            logger.error(
                "failed to remove new file from library during rollback",
                path=str(old_path),
                error=str(e),
            )
    elif new_moved_to_library:
        # New was moved but old_path doesn't exist (was never moved / already removed)
        # Clean up any leftover at temp location
        if new_path.exists():
            try:
                new_path.unlink()
                logger.debug(
                    "removed leftover new file at temp location during rollback",
                    path=str(new_path),
                )
            except OSError as e:
                logger.warning(
                    "failed to remove leftover new file at temp location",
                    path=str(new_path),
                    error=str(e),
                )

    return RollbackOutcome(old_restored=old_restored, stranded_at=stranded_at)
