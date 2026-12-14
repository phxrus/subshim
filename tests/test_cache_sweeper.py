"""Tests for CacheSweeper (TTL cleanup of the downloaded-track cache)."""

from __future__ import annotations

import os
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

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
    config_data = {
        "upstreams": [
            {"name": "test", "type": "local", "default": True, "priority": 10}
        ],
        "clients": [{"username": "testuser", "password": "testpass"}],
        "storage": {"sqlite_path": str(tmp_path / "library.db")},
        "download": {"downloads_dir": str(downloads)},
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
