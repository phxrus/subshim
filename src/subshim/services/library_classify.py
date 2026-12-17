"""Classify a library against what its provider serves (ADR-0015, task 3.1.4)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path


class FileClass(str, Enum):  # noqa: UP042 - str mixin keeps Enum.__str__
    """The three classes of one library scan."""

    MISSING = "missing"
    UNTRACKED = "untracked"
    MODIFIED = "modified"


@dataclass(frozen=True)
class IndexedFile:
    """One observation recorded by ``library-index.db`` (ADR-0015)."""

    root: str  # 'downloads' or 'persisted'
    local_path: str  # relative to that root, POSIX separators
    file_size: int
    mtime_ns: int
    content_hash: str | None


@dataclass(frozen=True)
class Finding:
    """One classified entry: a local path and the root it was observed in."""

    kind: FileClass
    local_path: str
    root: str | None = None  # None when no observation names a root


@dataclass(frozen=True)
class Classification:
    """The findings of one pass, sorted by ``local_path`` within each class."""

    findings: tuple[Finding, ...] = ()

    def of(self, kind: FileClass) -> tuple[Finding, ...]:
        """Return the findings of one class."""
        return tuple(finding for finding in self.findings if finding.kind is kind)


def _observations(observed: Iterable[IndexedFile]) -> dict[str, IndexedFile]:
    """Collapse the rows to one per path, preferring the 'persisted' root.

    A promoted file is a change of root, not a missing/untracked pair (ADR-0015).
    """
    by_path: dict[str, IndexedFile] = {}
    for row in observed:
        current = by_path.get(row.local_path)
        if current is None or (row.root == "persisted" and current.root != "persisted"):
            by_path[row.local_path] = row
    return by_path


async def _classify_indexed(
    row: IndexedFile,
    roots: Mapping[str, Path],
    hash_file: Callable[[Path], Awaitable[str | None]],
) -> FileClass | None:
    """Classify one observation, or return None when the entry is unchanged.

    The cheap check runs first: while the recorded size and mtime still match,
    the file is not read. A differing pair only means *maybe* modified, so the
    file is hashed and compared with the recorded hash — equal bytes are a touch
    or a copy, not a modification.
    """
    path = Path(roots[row.root], row.local_path)
    try:
        stat = path.stat()
    except OSError:
        # Recorded and still indexed, but the provider no longer serves it.
        return FileClass.MISSING
    if stat.st_size == row.file_size and stat.st_mtime_ns == row.mtime_ns:
        return None
    digest = await hash_file(path)
    if digest is None or row.content_hash is None:
        # Unreadable, or never hashed: there is nothing to compare against.
        return None
    return None if digest == row.content_hash else FileClass.MODIFIED


async def classify_library(
    *,
    expected: Iterable[str],
    observed: Iterable[IndexedFile],
    roots: Mapping[str, Path],
    hash_file: Callable[[Path], Awaitable[str | None]],
) -> Classification:
    """Classify the library as missing, untracked or modified (ADR-0015).

    ``expected`` are the ``local_path`` values the durable index records for the
    provider — what its library should hold. ``observed`` are the rows of
    ``library-index.db`` — what the last scan saw. ``roots`` maps 'downloads' and
    'persisted' to their absolute directories, and ``hash_file`` returns the
    sha256 of a file, or None when it cannot be read.

    An entry is missing when it is expected but not observed, or observed but
    gone from the provider; untracked when it is observed but not expected; and
    modified when it is both and the recorded ``content_hash`` differs from the
    bytes the provider serves now.
    """
    wanted = set(expected)
    by_path = _observations(observed)

    findings: list[Finding] = []
    for local_path in sorted(wanted):
        row = by_path.get(local_path)
        if row is None:
            findings.append(Finding(FileClass.MISSING, local_path))
            continue
        kind = await _classify_indexed(row, roots, hash_file)
        if kind is not None:
            findings.append(Finding(kind, local_path, row.root))

    for local_path in sorted(by_path.keys() - wanted):
        row = by_path[local_path]
        findings.append(Finding(FileClass.UNTRACKED, local_path, row.root))

    return Classification(tuple(findings))
