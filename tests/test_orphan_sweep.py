"""Tests for OrphanSweeper: stale .part/.tagging temp file cleanup."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from subshim.services.orphan_sweep import OrphanSweeper


def _touch(path: Path, age_seconds: float) -> None:
    """Create an empty file at ``path`` with mtime ``age_seconds`` ago."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"data")
    ts = (datetime.now(UTC) - timedelta(seconds=age_seconds)).timestamp()
    os.utime(path, (ts, ts))


async def test_sweep_removes_old_part_and_tagging(
    tmp_path: Path,
) -> None:
    """Old .part and .tagging files are deleted; recent ones are kept."""
    downloads = tmp_path / "downloads"
    downloads.mkdir()

    old_part = downloads / "Artist" / "Title.flac.part"
    _touch(old_part, age_seconds=200_000)
    old_tagging = downloads / "Artist" / "Title.tagging.flac"
    _touch(old_tagging, age_seconds=200_000)
    fresh_part = downloads / "Fresh.flac.part"
    _touch(fresh_part, age_seconds=10)

    removed, failed = await _sweep(downloads, max_age_seconds=86400)

    assert removed == [str(old_part), str(old_tagging)]
    assert failed == []
    assert not old_part.exists()
    assert not old_tagging.exists()
    assert fresh_part.exists()


async def test_age_boundary_not_older_than_threshold_kept(
    tmp_path: Path,
) -> None:
    """A file just under the threshold age is kept; at/above threshold is swept."""
    downloads = tmp_path / "downloads"
    downloads.mkdir()

    under = downloads / "Under.flac.part"
    _touch(under, age_seconds=86399)
    at = downloads / "At.flac.part"
    _touch(at, age_seconds=86400)

    removed, failed = await _sweep(downloads, max_age_seconds=86400)

    assert removed == [str(at)]
    assert failed == []
    assert under.exists()
    assert not at.exists()


async def test_zero_disables_sweep(tmp_path: Path) -> None:
    """orphan_max_age_seconds of 0 means no scan or delete."""
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    old_part = downloads / "Old.flac.part"
    _touch(old_part, age_seconds=200_000)

    removed, failed = await _sweep(downloads, max_age_seconds=0)

    assert removed == []
    assert failed == []
    assert old_part.exists()


async def test_persisted_and_other_extensions_untouched(
    tmp_path: Path,
) -> None:
    """Non-temp files and files outside the temp pattern are never deleted."""
    downloads = tmp_path / "downloads"
    downloads.mkdir()

    final = downloads / "Final.mp3"
    _touch(final, age_seconds=200_000)
    lrc = downloads / "Track.lrc"
    _touch(lrc, age_seconds=200_000)
    part_txt = downloads / "Notes.part.txt"
    _touch(part_txt, age_seconds=200_000)

    removed, failed = await _sweep(downloads, max_age_seconds=86400)

    assert removed == []
    assert failed == []
    assert final.exists()
    assert lrc.exists()
    assert part_txt.exists()


async def test_directories_symlinks_not_deleted(tmp_path: Path) -> None:
    """Directories and symlinks are ignored; symlinked dirs are not descended."""
    downloads = tmp_path / "downloads"
    downloads.mkdir()

    subdir = downloads / "subdir"
    subdir.mkdir()
    part_in_dir = subdir / "InDir.flac.part"
    _touch(part_in_dir, age_seconds=200_000)

    removed, failed = await _sweep(downloads, max_age_seconds=86400)

    assert removed == [str(part_in_dir)]
    assert failed == []
    assert subdir.exists()

    symlink_target = tmp_path / "target.flac.part"
    _touch(symlink_target, age_seconds=200_000)
    symlink = downloads / "link.flac.part"
    os.symlink(symlink_target, symlink)

    removed, failed = await _sweep(downloads, max_age_seconds=86400)
    assert removed == []
    assert symlink.exists()
    assert symlink_target.exists()


async def test_active_temp_never_deleted(tmp_path: Path) -> None:
    """A temp path belonging to an active download is skipped even if old."""
    downloads = tmp_path / "downloads"
    downloads.mkdir()

    old_part = downloads / "Active.flac.part"
    _touch(old_part, age_seconds=200_000)

    active = MagicMock()
    active.is_active_temp.side_effect = lambda p: p == old_part

    removed, failed = await _sweep(downloads, max_age_seconds=86400, active=active)

    assert removed == []
    assert failed == []
    assert old_part.exists()


async def test_missing_file_race_handled(tmp_path: Path) -> None:
    """A file that vanishes between stat and unlink is not an error."""
    downloads = tmp_path / "downloads"
    downloads.mkdir()

    old_part = downloads / "Ghost.flac.part"
    _touch(old_part, age_seconds=200_000)
    old_part.unlink()

    removed, failed = await _sweep(downloads, max_age_seconds=86400)

    assert removed == []
    assert failed == []


async def test_unlink_error_handled_without_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file whose unlink raises is reported as failed, not crashing."""
    downloads = tmp_path / "downloads"
    downloads.mkdir()

    old_part = downloads / "UnlinkFail.flac.part"
    _touch(old_part, age_seconds=200_000)

    real_unlink = Path.unlink

    def failing_unlink(self: Path, missing_ok: bool = False) -> None:
        if self == old_part:
            raise OSError("read-only file system")
        return real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", failing_unlink)

    removed, failed = await _sweep(downloads, max_age_seconds=86400)

    assert removed == []
    assert failed == [str(old_part)]
    assert old_part.exists()


async def test_outside_paths_not_deleted(tmp_path: Path) -> None:
    """Files outside downloads_dir are never touched."""
    downloads = tmp_path / "downloads"
    outside = tmp_path / "outside"
    downloads.mkdir()
    outside.mkdir()

    old_part_outside = outside / "Outside.flac.part"
    _touch(old_part_outside, age_seconds=200_000)

    removed, failed = await _sweep(downloads, max_age_seconds=86400)

    assert removed == []
    assert failed == []
    assert old_part_outside.exists()


async def test_stat_not_found_race_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """stat raising FileNotFoundError after is_file True is skipped as a race."""
    downloads = tmp_path / "downloads"
    downloads.mkdir()

    old_part = downloads / "Race.flac.part"
    _touch(old_part, age_seconds=200_000)

    real_is_file = Path.is_file
    real_stat = Path.stat

    def fake_is_file(self: Path) -> bool:
        if self == old_part:
            return True
        return real_is_file(self)

    def fake_stat(self: Path, *, follow_symlinks: bool = True) -> os.stat_result:
        if self == old_part:
            raise FileNotFoundError("vanished")
        return real_stat(self, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(Path, "is_file", fake_is_file)
    monkeypatch.setattr(Path, "stat", fake_stat)

    removed, failed = await _sweep(downloads, max_age_seconds=86400)

    assert removed == []
    assert failed == []


async def _sweep(
    downloads_dir: Path,
    max_age_seconds: int,
    active: MagicMock | None = None,
) -> tuple[list[str], list[str]]:
    is_active = active.is_active_temp if active else None
    result = await OrphanSweeper(
        downloads_dir, max_age_seconds, is_active_temp=is_active
    ).sweep()
    return result["removed"], result["failed"]
