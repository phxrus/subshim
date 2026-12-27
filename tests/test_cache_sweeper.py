"""Tests for CacheSweeper (TTL cleanup of the downloaded-track cache)."""

from __future__ import annotations

import errno
import os
from collections.abc import AsyncGenerator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from structlog.testing import capture_logs

from subshim.core.config import get_settings, load_config
from subshim.core.storage import TrackMapping
from subshim.services.cache import CacheSweeper
from subshim.storage.sqlite import SQLiteTrackIndex


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Isolated config: tmp paths, unaffected by SUBSHIM_* from the environment."""
    for key in [k for k in os.environ if k.startswith("SUBSHIM_")]:
        monkeypatch.delenv(key, raising=False)

    downloads = tmp_path / "downloads"
    downloads.mkdir()
    persisted = tmp_path / "persisted"
    persisted.mkdir()
    config_data = {
        "upstreams": [
            {"name": "test", "type": "local", "default": True, "priority": 10}
        ],
        "clients": [{"username": "testuser", "password": "testpass"}],
        "storage": {"sqlite_path": str(tmp_path / "library.db")},
        "download": {
            "downloads_dir": str(downloads),
            "persisted_dir": str(persisted),
        },
    }
    config_path = tmp_path / "config.yaml"
    config_path.write_text(yaml.safe_dump(config_data), encoding="utf-8")
    load_config(config_path)


@pytest.fixture
async def storage(tmp_path: Path) -> AsyncGenerator[SQLiteTrackIndex, None]:
    """SQLite index in a temporary database."""
    index = SQLiteTrackIndex(str(tmp_path / "library.db"))
    await index.initialize()
    yield index
    await index.close()


def _mapping(
    external_id: str,
    local_path: str,
    *,
    downloaded_at: str | None = None,
    state: str = "tmp",
) -> TrackMapping:
    return TrackMapping(
        provider="mock",
        external_id=external_id,
        local_path=local_path,
        title="Track",
        artist="Artist",
        downloaded_quality="lossless",
        downloaded_at=downloaded_at,
        state=state,
    )


async def _mark_persisted(storage: SQLiteTrackIndex, external_id: str) -> None:
    """Move the record to state='persisted' via upsert (which keeps state)."""
    existing = await storage.get("mock", external_id)
    assert existing is not None
    existing.state = "persisted"
    await storage.upsert(existing)


async def test_list_expired_tmp_returns_only_old_tmp(
    storage: SQLiteTrackIndex,
) -> None:
    now = datetime.now(UTC)
    await storage.upsert(
        _mapping(
            "old",
            "old.flac",
            downloaded_at=(now - timedelta(minutes=30)).isoformat(),
        )
    )
    await storage.upsert(
        _mapping("recent", "recent.flac", downloaded_at=now.isoformat())
    )

    expired = await storage.list_expired_tmp(now.isoformat())

    assert [t.external_id for t in expired] == ["old"]


async def test_purge_expired_removes_old_tmp_tracks_and_files(
    storage: SQLiteTrackIndex,
) -> None:
    downloads = Path(get_settings().download.downloads_dir)
    now = datetime.now(UTC)

    old_file = downloads / "old.flac"
    old_file.write_bytes(b"data")
    await storage.upsert(
        _mapping(
            "old",
            "old.flac",
            downloaded_at=(now - timedelta(minutes=30)).isoformat(),
        )
    )

    recent_file = downloads / "recent.flac"
    recent_file.write_bytes(b"data")
    await storage.upsert(
        _mapping("recent", "recent.flac", downloaded_at=now.isoformat())
    )

    removed = await CacheSweeper(storage).purge_expired(ttl_minutes=10)

    assert removed == ["old.flac"]
    assert not old_file.exists()
    assert recent_file.exists()
    assert await storage.get("mock", "old") is None
    assert await storage.get("mock", "recent") is not None


async def test_purge_expired_missing_file_does_not_crash(
    storage: SQLiteTrackIndex,
) -> None:
    now = datetime.now(UTC)
    await storage.upsert(
        _mapping(
            "ghost",
            "ghost.flac",
            downloaded_at=(now - timedelta(minutes=30)).isoformat(),
        )
    )

    removed = await CacheSweeper(storage).purge_expired(ttl_minutes=10)

    assert removed == ["ghost.flac"]
    assert await storage.get("mock", "ghost") is None


async def test_purge_expired_keeps_persisted_tracks(
    storage: SQLiteTrackIndex,
) -> None:
    downloads = Path(get_settings().download.downloads_dir)
    now = datetime.now(UTC)

    persisted_file = downloads / "persisted.flac"
    persisted_file.write_bytes(b"data")
    await storage.upsert(
        _mapping(
            "persisted",
            "persisted.flac",
            downloaded_at=(now - timedelta(minutes=30)).isoformat(),
        )
    )
    await _mark_persisted(storage, "persisted")

    removed = await CacheSweeper(storage).purge_expired(ttl_minutes=10)

    assert removed == []
    assert persisted_file.exists()
    assert await storage.get("mock", "persisted") is not None


async def _add_expired_track(
    storage: SQLiteTrackIndex, external_id: str, local_path: str
) -> None:
    now = datetime.now(UTC)
    await storage.upsert(
        _mapping(
            external_id,
            local_path,
            downloaded_at=(now - timedelta(minutes=30)).isoformat(),
        )
    )


async def test_nested_empty_album_and_artist_dirs_removed_bottom_up(
    storage: SQLiteTrackIndex,
) -> None:
    downloads = Path(get_settings().download.downloads_dir)
    rel_path = "Artist/Album/track.flac"
    track_file = downloads / rel_path
    track_file.parent.mkdir(parents=True)
    track_file.write_bytes(b"data")
    await _add_expired_track(storage, "old", rel_path)

    with capture_logs() as events:
        removed = await CacheSweeper(storage).purge_expired(ttl_minutes=10)

    assert removed == [rel_path]
    assert not track_file.exists()
    assert not track_file.parent.exists()
    assert not track_file.parent.parent.exists()
    assert downloads.is_dir()
    removed_dirs = [
        event["path"] for event in events if event["event"] == "download_dir_removed"
    ]
    assert removed_dirs == [
        str(track_file.parent),
        str(track_file.parent.parent),
    ]


async def test_non_empty_album_and_artist_dirs_kept(
    storage: SQLiteTrackIndex,
) -> None:
    downloads = Path(get_settings().download.downloads_dir)
    rel_path = "Artist/Album/old.flac"
    old_file = downloads / rel_path
    old_file.parent.mkdir(parents=True)
    old_file.write_bytes(b"data")
    keep_file = old_file.parent / "keep.flac"
    keep_file.write_bytes(b"data")
    await _add_expired_track(storage, "old", rel_path)

    removed = await CacheSweeper(storage).purge_expired(ttl_minutes=10)

    assert removed == [rel_path]
    assert not old_file.exists()
    assert keep_file.exists()
    assert keep_file.parent.is_dir()
    assert keep_file.parent.parent.is_dir()


async def test_dir_with_hidden_file_is_not_empty(
    storage: SQLiteTrackIndex,
) -> None:
    downloads = Path(get_settings().download.downloads_dir)
    rel_path = "Artist/Album/old.flac"
    old_file = downloads / rel_path
    old_file.parent.mkdir(parents=True)
    old_file.write_bytes(b"data")
    hidden = old_file.parent / ".keep"
    hidden.write_bytes(b"")
    await _add_expired_track(storage, "old", rel_path)

    removed = await CacheSweeper(storage).purge_expired(ttl_minutes=10)

    assert removed == [rel_path]
    assert hidden.exists()
    assert hidden.parent.is_dir()
    assert hidden.parent.parent.is_dir()


async def test_partially_empty_nested_tree_keeps_non_empty_parents(
    storage: SQLiteTrackIndex,
) -> None:
    downloads = Path(get_settings().download.downloads_dir)
    artist = downloads / "Artist"
    empty_album = artist / "EmptyAlbum"
    kept_album = artist / "KeptAlbum"
    empty_album.mkdir(parents=True)
    kept_album.mkdir()
    kept_file = kept_album / "track.flac"
    kept_file.write_bytes(b"data")

    removed = await CacheSweeper(storage).purge_expired(ttl_minutes=10)

    assert removed == []
    assert not empty_album.exists()
    assert artist.is_dir()
    assert kept_album.is_dir()
    assert kept_file.exists()


async def test_persisted_dir_empty_dirs_untouched(
    storage: SQLiteTrackIndex,
) -> None:
    downloads = Path(get_settings().download.downloads_dir)
    persisted = Path(get_settings().download.persisted_dir)
    persisted_empty = persisted / "Artist" / "Album"
    persisted_empty.mkdir(parents=True)
    rel_path = "Artist/Album/track.flac"
    track_file = downloads / rel_path
    track_file.parent.mkdir(parents=True)
    track_file.write_bytes(b"data")
    await _add_expired_track(storage, "old", rel_path)

    removed = await CacheSweeper(storage).purge_expired(ttl_minutes=10)

    assert removed == [rel_path]
    assert persisted_empty.is_dir()
    assert persisted.is_dir()


async def test_symlinked_dir_not_followed_or_removed(
    storage: SQLiteTrackIndex, tmp_path: Path
) -> None:
    downloads = Path(get_settings().download.downloads_dir)
    outside = tmp_path / "outside"
    outside_empty = outside / "EmptyAlbum"
    outside_empty.mkdir(parents=True)
    link = downloads / "ArtistLink"
    os.symlink(outside, link, target_is_directory=True)

    rel_path = "Other/old.flac"
    old_file = downloads / rel_path
    old_file.parent.mkdir(parents=True)
    old_file.write_bytes(b"data")
    await _add_expired_track(storage, "old", rel_path)

    removed = await CacheSweeper(storage).purge_expired(ttl_minutes=10)

    assert removed == [rel_path]
    assert not old_file.exists()
    assert not old_file.parent.exists()
    assert link.is_symlink()
    assert outside_empty.is_dir()
    assert outside.is_dir()
    assert downloads.is_dir()


async def test_concurrent_file_creation_keeps_dir(
    storage: SQLiteTrackIndex, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = Path(get_settings().download.downloads_dir)
    rel_path = "Artist/Album/old.flac"
    old_file = downloads / rel_path
    old_file.parent.mkdir(parents=True)
    old_file.write_bytes(b"data")
    await _add_expired_track(storage, "old", rel_path)

    album = old_file.parent
    real_rmdir = Path.rmdir

    def racing_rmdir(self: Path) -> None:
        if self == album:
            (self / "new.flac").write_bytes(b"data")
        return real_rmdir(self)

    monkeypatch.setattr(Path, "rmdir", racing_rmdir)

    removed = await CacheSweeper(storage).purge_expired(ttl_minutes=10)

    assert removed == [rel_path]
    assert (album / "new.flac").exists()
    assert album.is_dir()
    assert album.parent.is_dir()


@pytest.mark.parametrize("kind", ["missing", "not_empty", "permission"])
async def test_empty_dir_removal_errors_handled(
    storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    downloads = Path(get_settings().download.downloads_dir)
    rel_path = "Artist/Album/old.flac"
    old_file = downloads / rel_path
    old_file.parent.mkdir(parents=True)
    old_file.write_bytes(b"data")
    await _add_expired_track(storage, "old", rel_path)

    album = old_file.parent
    real_rmdir = Path.rmdir

    def failing_rmdir(self: Path) -> None:
        if self == album:
            if kind == "missing":
                raise FileNotFoundError(errno.ENOENT, "gone", str(self))
            if kind == "not_empty":
                raise OSError(errno.ENOTEMPTY, "not empty", str(self))
            raise PermissionError(errno.EACCES, "denied", str(self))
        return real_rmdir(self)

    monkeypatch.setattr(Path, "rmdir", failing_rmdir)

    with capture_logs() as events:
        removed = await CacheSweeper(storage).purge_expired(ttl_minutes=10)

    assert removed == [rel_path]
    assert album.is_dir()
    warnings = [
        event for event in events if event["event"] == "download_dir_remove_failed"
    ]
    if kind == "permission":
        assert len(warnings) == 1
        assert warnings[0]["path"] == str(album)
        assert warnings[0]["error"]
    else:
        assert warnings == []


async def test_scan_permission_error_logged_and_sweep_continues(
    storage: SQLiteTrackIndex, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = Path(get_settings().download.downloads_dir)
    blocked = downloads / "Blocked"
    blocked_empty = blocked / "EmptyAlbum"
    blocked_empty.mkdir(parents=True)
    rel_path = "Other/old.flac"
    old_file = downloads / rel_path
    old_file.parent.mkdir(parents=True)
    old_file.write_bytes(b"data")
    await _add_expired_track(storage, "old", rel_path)

    real_iterdir = Path.iterdir

    def failing_iterdir(self: Path) -> Iterator[Path]:
        if self == blocked:
            raise PermissionError(errno.EACCES, "denied", str(self))
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", failing_iterdir)

    with capture_logs() as events:
        removed = await CacheSweeper(storage).purge_expired(ttl_minutes=10)

    assert removed == [rel_path]
    assert not old_file.exists()
    assert blocked_empty.is_dir()
    warnings = [
        event
        for event in events
        if event["event"] == "download_dir_cleanup_scan_failed"
    ]
    assert len(warnings) == 1
    assert warnings[0]["path"] == str(blocked)
