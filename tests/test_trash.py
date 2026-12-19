"""Tests for the trash retention sweep (`services/trash.py`, roadmap 3.2.4)."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from subshim.services.trash import move_to_trash, purge_trash

NOW = datetime.now(UTC).replace(microsecond=0)
DAY_NS = 86_400 * 1_000_000_000
NOW_NS = int(NOW.timestamp()) * 1_000_000_000


def _write_aged(path: Path, days_old: float) -> None:
    """Create a trash file with an mtime exactly ``days_old`` days before NOW."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"trashed bytes")
    mtime_ns = NOW_NS - int(days_old * DAY_NS)
    os.utime(path, ns=(mtime_ns, mtime_ns))


@pytest.mark.asyncio
async def test_purge_retention_boundary_30_days(tmp_path: Path) -> None:
    """Less than 30 days old is kept; exactly 30 days is kept; older is purged."""
    downloads = tmp_path / "downloads"
    _write_aged(downloads / ".trash" / "fresh.mp3", 29)
    _write_aged(downloads / ".trash" / "boundary.mp3", 30)
    _write_aged(downloads / ".trash" / "old.mp3", 31)

    result = await purge_trash({"downloads": downloads}, 30, now=NOW)

    assert [e.path for e in result.purged] == ["old.mp3"]
    assert [e.path for e in result.kept] == ["boundary.mp3", "fresh.mp3"]
    assert not (downloads / ".trash" / "old.mp3").exists()
    assert (downloads / ".trash" / "boundary.mp3").exists()
    assert (downloads / ".trash" / "fresh.mp3").exists()


@pytest.mark.asyncio
async def test_purge_deletes_only_trash_files(tmp_path: Path) -> None:
    """Files outside a root's .trash/ are never touched, in both roots."""
    downloads = tmp_path / "downloads"
    persisted = tmp_path / "persisted"
    _write_aged(downloads / "artist" / "track.mp3", 100)
    _write_aged(downloads / "other" / "old.mp3", 100)
    _write_aged(downloads / ".trash" / "artist" / "old.mp3", 31)
    _write_aged(downloads / ".trash" / "young.mp3", 5)
    _write_aged(persisted / "kept.mp3", 100)
    _write_aged(persisted / ".trash" / "old.flac", 31)

    result = await purge_trash(
        {"downloads": downloads, "persisted": persisted}, 30, now=NOW
    )

    assert [(e.root, e.path) for e in result.purged] == [
        ("downloads", "artist/old.mp3"),
        ("persisted", "old.flac"),
    ]
    assert [(e.root, e.path) for e in result.kept] == [("downloads", "young.mp3")]
    assert not (downloads / ".trash" / "artist" / "old.mp3").exists()
    assert not (downloads / ".trash" / "artist").exists()
    assert not (persisted / ".trash" / "old.flac").exists()
    assert (downloads / "artist" / "track.mp3").exists()
    assert (downloads / "other" / "old.mp3").exists()
    assert (persisted / "kept.mp3").exists()


@pytest.mark.asyncio
async def test_purge_dry_run_touches_nothing(tmp_path: Path) -> None:
    """dry_run reports expired entries but leaves every file in place."""
    downloads = tmp_path / "downloads"
    old = downloads / ".trash" / "old.mp3"
    _write_aged(old, 31)

    result = await purge_trash({"downloads": downloads}, 30, dry_run=True, now=NOW)

    assert result.dry_run is True
    assert [e.path for e in result.purged] == ["old.mp3"]
    assert result.kept == ()
    assert old.exists()


@pytest.mark.asyncio
async def test_purge_retention_zero_keeps_forever(tmp_path: Path) -> None:
    """retention_days=0 disables deletion: even a very old entry is kept."""
    downloads = tmp_path / "downloads"
    old = downloads / ".trash" / "ancient.mp3"
    _write_aged(old, 500)

    result = await purge_trash({"downloads": downloads}, 0, dry_run=False, now=NOW)

    assert result.purged == ()
    assert [e.path for e in result.kept] == ["ancient.mp3"]
    assert old.exists()


@pytest.mark.asyncio
async def test_purge_missing_trash_dir_is_noop(tmp_path: Path) -> None:
    """A root without .trash/ is skipped and no trash dir is created."""
    downloads = tmp_path / "downloads"
    downloads.mkdir()

    result = await purge_trash({"downloads": downloads}, 30, now=NOW)

    assert result.purged == ()
    assert result.kept == ()
    assert not (downloads / ".trash").exists()


@pytest.mark.asyncio
async def test_purge_rejects_negative_retention(tmp_path: Path) -> None:
    """A negative retention is rejected by the service itself."""
    with pytest.raises(ValueError, match="retention_days must be non-negative"):
        await purge_trash({"downloads": tmp_path}, -1, now=NOW)


@pytest.mark.asyncio
async def test_purge_skips_entry_whose_stat_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A trashed file that cannot be stat'ed is skipped, not fatal."""
    downloads = tmp_path / "downloads"
    bad = downloads / ".trash" / "bad.mp3"
    _write_aged(bad, 31)
    orig_lstat = Path.lstat

    def failing_lstat(self: Path, *args: Any, **kwargs: Any) -> os.stat_result:
        if self == bad:
            raise OSError("stat failed")
        return orig_lstat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", failing_lstat)

    result = await purge_trash({"downloads": downloads}, 30, dry_run=False, now=NOW)

    assert result.purged == ()
    assert result.kept == ()
    assert bad.exists()


@pytest.mark.asyncio
async def test_purge_keeps_entry_when_delete_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A file that cannot be unlinked stays in the trash and is reported kept."""
    downloads = tmp_path / "downloads"
    old = downloads / ".trash" / "old.mp3"
    _write_aged(old, 31)
    orig_unlink = Path.unlink

    def failing_unlink(self: Path, *args: Any, **kwargs: Any) -> None:
        if self == old:
            raise OSError("unlink denied")
        orig_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", failing_unlink)

    result = await purge_trash({"downloads": downloads}, 30, dry_run=False, now=NOW)

    assert result.purged == ()
    assert [e.path for e in result.kept] == ["old.mp3"]
    assert old.exists()


@pytest.mark.asyncio
async def test_purge_survives_prune_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An empty trash subdir that cannot be removed does not fail the sweep."""
    downloads = tmp_path / "downloads"
    old = downloads / ".trash" / "artist" / "old.mp3"
    _write_aged(old, 31)

    def failing_rmdir(self: Path, *args: Any, **kwargs: Any) -> None:
        raise OSError("rmdir denied")

    monkeypatch.setattr(Path, "rmdir", failing_rmdir)

    result = await purge_trash({"downloads": downloads}, 30, dry_run=False, now=NOW)

    assert [e.path for e in result.purged] == ["artist/old.mp3"]
    assert not old.exists()
    assert (downloads / ".trash" / "artist").exists()


def test_move_to_trash_moves_file(tmp_path: Path) -> None:
    """move_to_trash moves a library file into <library>/.trash/ preserving subpath."""
    root = tmp_path / "library"
    source = root / "music" / "track.mp3"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"audio")

    src, dst = move_to_trash(root, "music/track.mp3")

    assert src == source
    assert dst == root / ".trash" / "music" / "track.mp3"
    assert not source.exists()
    assert dst.read_bytes() == b"audio"


def test_move_to_trash_non_clobbering_name_on_collision(tmp_path: Path) -> None:
    """When the destination exists, move_to_trash uses <stem>-copy<N><suffix>."""
    root = tmp_path / "library"
    source = root / "music" / "track.mp3"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"audio")

    existing = root / ".trash" / "music" / "track.mp3"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"previous")

    src, dst = move_to_trash(root, "music/track.mp3")

    assert src == source
    assert dst == root / ".trash" / "music" / "track-copy1.mp3"
    assert not source.exists()
    assert dst.read_bytes() == b"audio"
    assert existing.read_bytes() == b"previous"


def test_move_to_trash_keeps_incrementing_on_chain_of_collisions(
    tmp_path: Path,
) -> None:
    """When copy1 is also taken, move_to_trash tries copy2, copy3, ... ."""
    root = tmp_path / "library"
    source = root / "music" / "track.mp3"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"audio")

    trash_dir = root / ".trash" / "music"
    trash_dir.mkdir(parents=True)
    (trash_dir / "track.mp3").write_bytes(b"previous")
    (trash_dir / "track-copy1.mp3").write_bytes(b"copy1")

    src, dst = move_to_trash(root, "music/track.mp3")

    assert src == source
    assert dst == root / ".trash" / "music" / "track-copy2.mp3"
    assert not source.exists()
    assert dst.read_bytes() == b"audio"


def test_move_to_trash_rejects_absolute_relative_path(tmp_path: Path) -> None:
    """An absolute relative_path is refused before any join or move."""
    root = tmp_path / "library"
    source = root / "escape.mp3"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"audio")
    outside = tmp_path / "outside.mp3"

    with pytest.raises(ValueError, match="absolute path"):
        move_to_trash(root, str(outside))

    assert source.exists()
    assert not outside.exists()
    assert not (root / ".trash").exists()


def test_move_to_trash_rejects_dotdot_relative_path(tmp_path: Path) -> None:
    """A ..-containing relative_path is refused before any join or move."""
    root = tmp_path / "library"
    source = root / "escape.mp3"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"audio")

    with pytest.raises(ValueError, match="parent traversal"):
        move_to_trash(root, "../escape.mp3")

    assert source.exists()
    assert not (tmp_path / "escape.mp3").exists()
    assert not (root / ".trash").exists()


def test_move_to_trash_in_root_path_still_works(tmp_path: Path) -> None:
    """A normal in-root relative path is moved into .trash as before."""
    root = tmp_path / "library"
    source = root / "music" / "track.mp3"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"audio")

    src, dst = move_to_trash(root, "music/track.mp3")

    assert src == source
    assert dst == root / ".trash" / "music" / "track.mp3"
    assert not source.exists()
    assert dst.read_bytes() == b"audio"
