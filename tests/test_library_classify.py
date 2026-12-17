"""Tests for the library classification of task 3.1.4 (ADR-0015)."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path

from subshim.services.library_classify import (
    Classification,
    FileClass,
    Finding,
    IndexedFile,
    classify_library,
)
from subshim.storage.sqlite_index import LibraryIndexStore


class FixtureProvider:
    """A provider serving a fixture library from the two roots on disk."""

    def __init__(self, base: Path) -> None:
        self.base = base
        for root in ("downloads", "persisted"):
            (base / root).mkdir(parents=True, exist_ok=True)

    @property
    def roots(self) -> dict[str, Path]:
        """The two library roots, as the classifier receives them."""
        return {
            "downloads": self.base / "downloads",
            "persisted": self.base / "persisted",
        }

    def serve(
        self, local_path: str, data: bytes, *, root: str = "downloads"
    ) -> IndexedFile:
        """Serve ``data`` at ``local_path``; return the row a scan would record."""
        path = self.roots[root] / local_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        stat = path.stat()
        return IndexedFile(
            root,
            local_path,
            stat.st_size,
            stat.st_mtime_ns,
            hashlib.sha256(data).hexdigest(),
        )


async def _classify(
    tmp_path: Path,
    provider: FixtureProvider,
    expected: list[str],
    observed: list[IndexedFile],
    calls: list[Path] | None = None,
) -> Classification:
    """Classify through the real store hasher, recording every file it reads."""
    store = LibraryIndexStore(tmp_path / "library-index.db")

    async def hash_file(path: Path) -> str | None:
        if calls is not None:
            calls.append(path)
        return await store.hash_file(path)

    return await classify_library(
        expected=expected,
        observed=observed,
        roots=provider.roots,
        hash_file=hash_file,
    )


async def test_one_entry_of_each_class(tmp_path: Path) -> None:
    """A fixture library with one track of each class reports exactly one of each."""
    provider = FixtureProvider(tmp_path)
    clean = provider.serve("clean/track.flac", b"clean bytes")
    provider.serve("modified/track.flac", b"new bytes")
    untracked = provider.serve("untracked/track.flac", b"untracked bytes")
    unhashed = replace(
        provider.serve("unhashed/track.flac", b"bytes"), content_hash=None
    )

    result = await _classify(
        tmp_path,
        provider,
        expected=[
            "clean/track.flac",
            "missing/track.flac",
            "modified/track.flac",
            "unhashed/track.flac",
        ],
        observed=[
            clean,
            IndexedFile(
                "downloads",
                "modified/track.flac",
                len(b"old bytes"),
                1_000_000_000,
                hashlib.sha256(b"old bytes").hexdigest(),
            ),
            untracked,
            unhashed,
        ],
    )

    assert result.of(FileClass.MISSING) == (
        Finding(FileClass.MISSING, "missing/track.flac"),
    )
    assert result.of(FileClass.UNTRACKED) == (
        Finding(FileClass.UNTRACKED, "untracked/track.flac", "downloads"),
    )
    assert result.of(FileClass.MODIFIED) == (
        Finding(FileClass.MODIFIED, "modified/track.flac", "downloads"),
    )


async def test_matching_size_and_mtime_is_not_read(tmp_path: Path) -> None:
    """The cheap check avoids the hash while the recorded pair still matches."""
    provider = FixtureProvider(tmp_path)
    clean = provider.serve("track.flac", b"same bytes")
    calls: list[Path] = []

    result = await _classify(tmp_path, provider, [clean.local_path], [clean], calls)

    assert result.findings == ()
    assert calls == []


async def test_touched_mtime_alone_is_not_a_modification(tmp_path: Path) -> None:
    """A differing mtime costs one hash, and equal bytes are not "modified"."""
    provider = FixtureProvider(tmp_path)
    dirty = replace(provider.serve("track.flac", b"same bytes"), mtime_ns=1)
    calls: list[Path] = []

    result = await _classify(tmp_path, provider, [dirty.local_path], [dirty], calls)

    assert result.findings == ()
    assert len(calls) == 1


async def test_promoted_file_is_neither_missing_nor_untracked(tmp_path: Path) -> None:
    """A promotion is a change of root: the persisted row wins over the stale one."""
    provider = FixtureProvider(tmp_path)
    promoted = provider.serve("track.flac", b"promoted bytes", root="persisted")
    stale = IndexedFile(
        "downloads",
        "track.flac",
        len(b"old bytes"),
        1,
        hashlib.sha256(b"old bytes").hexdigest(),
    )

    result = await _classify(tmp_path, provider, ["track.flac"], [promoted, stale])

    assert result.findings == ()


async def test_indexed_file_gone_from_the_provider_is_missing(tmp_path: Path) -> None:
    """An indexed path whose file is gone from the provider is reported missing."""
    provider = FixtureProvider(tmp_path)
    gone = IndexedFile("downloads", "gone/track.flac", 5, 1, "abc")
    calls: list[Path] = []

    result = await _classify(tmp_path, provider, ["gone/track.flac"], [gone], calls)

    assert result.findings == (
        Finding(FileClass.MISSING, "gone/track.flac", "downloads"),
    )
    assert calls == []
