"""Tests for SQLite storage."""

from __future__ import annotations

import os
import tempfile
from collections.abc import AsyncGenerator

import pytest

from subshim.core.storage import TrackMapping
from subshim.storage.sqlite import SQLiteTrackIndex


@pytest.fixture
async def storage() -> AsyncGenerator[SQLiteTrackIndex, None]:
    """Create a temporary SQLite database for testing."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name

    index = SQLiteTrackIndex(db_path)
    await index.initialize()
    yield index
    await index.close()
    os.unlink(db_path)


@pytest.mark.asyncio
async def test_upsert_and_get(storage: SQLiteTrackIndex) -> None:
    mapping = TrackMapping(
        provider="yandex",
        external_id="12345",
        local_path="Artist/Album/01 - Track.flac",
        title="Track",
        artist="Artist",
        album="Album",
        downloaded_quality="lossless",
        downloaded_at="2026-01-01T00:00:00Z",
    )

    await storage.upsert(mapping)

    retrieved = await storage.get("yandex", "12345")
    assert retrieved is not None
    assert retrieved.provider == "yandex"
    assert retrieved.external_id == "12345"
    assert retrieved.title == "Track"
    assert retrieved.artist == "Artist"


@pytest.mark.asyncio
async def test_upsert_updates_existing(storage: SQLiteTrackIndex) -> None:
    mapping1 = TrackMapping(
        provider="yandex",
        external_id="12345",
        local_path="path1.flac",
        title="Track v1",
        artist="Artist",
        downloaded_quality="high",
        downloaded_at="2026-01-01T00:00:00Z",
    )
    await storage.upsert(mapping1)

    mapping2 = TrackMapping(
        provider="yandex",
        external_id="12345",
        local_path="path2.flac",
        title="Track v2",
        artist="Artist",
        downloaded_quality="lossless",
        downloaded_at="2026-01-02T00:00:00Z",
    )
    await storage.upsert(mapping2)

    retrieved = await storage.get("yandex", "12345")
    assert retrieved is not None
    assert retrieved.title == "Track v2"
    assert retrieved.local_path == "path2.flac"
    assert retrieved.downloaded_quality == "lossless"


@pytest.mark.asyncio
async def test_delete(storage: SQLiteTrackIndex) -> None:
    mapping = TrackMapping(
        provider="yandex",
        external_id="12345",
        local_path="path.flac",
        title="Track",
        artist="Artist",
        downloaded_quality="high",
        downloaded_at="2026-01-01T00:00:00Z",
    )
    await storage.upsert(mapping)

    deleted = await storage.delete("yandex", "12345")
    assert deleted is True

    retrieved = await storage.get("yandex", "12345")
    assert retrieved is None

    # Delete non-existent
    deleted = await storage.delete("yandex", "12345")
    assert deleted is False


@pytest.mark.asyncio
async def test_count(storage: SQLiteTrackIndex) -> None:
    assert await storage.count() == 0

    for i in range(5):
        mapping = TrackMapping(
            provider="yandex",
            external_id=str(i),
            local_path=f"path{i}.flac",
            title=f"Track {i}",
            artist="Artist",
            downloaded_quality="high",
            downloaded_at="2026-01-01T00:00:00Z",
        )
        await storage.upsert(mapping)

    assert await storage.count() == 5


@pytest.mark.asyncio
async def test_search(storage: SQLiteTrackIndex) -> None:
    for i in range(10):
        mapping = TrackMapping(
            provider="yandex",
            external_id=str(i),
            local_path=f"path{i}.flac",
            title=f"Track {i}",
            artist="Artist Name" if i < 5 else "Other Artist",
            album="Album One" if i < 3 else "Album Two",
            genre="Electronic" if i % 2 == 0 else "Rock",
            year=2020 + (i % 3),
            downloaded_quality="high",
            downloaded_at=f"2026-01-{i + 1:02d}T00:00:00Z",
        )
        await storage.upsert(mapping)

    # Search by artist
    results = await storage.search(artist="Artist Name", limit=10)
    assert len(results) == 5

    # Search by album
    results = await storage.search(album="Album One", limit=10)
    assert len(results) == 3

    # Search by genre
    results = await storage.search(genre="Electronic", limit=10)
    assert len(results) == 5

    # Search by year
    results = await storage.search(year=2020, limit=10)
    assert len(results) == 4  # 2020, 2021, 2022 pattern

    # Search by query (title/artist/album)
    results = await storage.search(query="Track 1", limit=10)
    assert len(results) >= 1


@pytest.mark.asyncio
async def test_get_by_hash(storage: SQLiteTrackIndex) -> None:
    mapping = TrackMapping(
        provider="yandex",
        external_id="12345",
        local_path="path.flac",
        content_hash="sha256:abcdef123456",
        title="Track",
        artist="Artist",
        downloaded_quality="high",
        downloaded_at="2026-01-01T00:00:00Z",
    )
    await storage.upsert(mapping)

    retrieved = await storage.get_by_hash("sha256:abcdef123456")
    assert retrieved is not None
    assert retrieved.external_id == "12345"

    # Non-existent hash
    retrieved = await storage.get_by_hash("sha256:notfound")
    assert retrieved is None


@pytest.mark.asyncio
async def test_get_recent(storage: SQLiteTrackIndex) -> None:
    for i in range(5):
        mapping = TrackMapping(
            provider="yandex",
            external_id=str(i),
            local_path=f"path{i}.flac",
            title=f"Track {i}",
            artist="Artist",
            downloaded_quality="high",
            downloaded_at=f"2026-01-{i + 1:02d}T00:00:00Z",
        )
        await storage.upsert(mapping)

    recent = await storage.get_recent(limit=3)
    assert len(recent) == 3
    # Should be ordered by downloaded_at DESC
    assert recent[0].external_id == "4"
    assert recent[1].external_id == "3"
    assert recent[2].external_id == "2"


@pytest.mark.asyncio
async def test_album_upsert(storage: SQLiteTrackIndex) -> None:
    await storage.upsert_album(
        provider="yandex",
        external_id="album123",
        title="Test Album",
        artist="Test Artist",
        year=2020,
        genre="Electronic",
        cover_url="https://example.com/cover.jpg",
        track_count=10,
        duration_seconds=1800,
    )

    # Can't easily test retrieval without adding a get_album method
    # But we can verify it doesn't crash


@pytest.mark.asyncio
async def test_artist_upsert(storage: SQLiteTrackIndex) -> None:
    await storage.upsert_artist(
        provider="yandex",
        external_id="artist123",
        name="Test Artist",
        genres='["electronic", "ambient"]',
        cover_url="https://example.com/artist.jpg",
        album_count=5,
        track_count=50,
    )

    # Can't easily test retrieval without adding a get_artist method


@pytest.mark.asyncio
async def test_metadata_cache(storage: SQLiteTrackIndex) -> None:
    payload = '{"key": "value"}'
    await storage.cache_set("yandex", "track", "123", payload, 3600)

    retrieved = await storage.cache_get("yandex", "track", "123")
    assert retrieved == payload

    # Expired cache
    await storage.cache_set("yandex", "track", "456", payload, -1)
    retrieved = await storage.cache_get("yandex", "track", "456")
    assert retrieved is None


async def test_tracks_have_new_columns(storage: SQLiteTrackIndex) -> None:
    """After init tracks has state/starred/rating columns with default values."""
    mapping = TrackMapping(
        provider="yandex",
        external_id="cache-001",
        local_path="Artist/Album/01 - Track.flac",
        title="Track",
        artist="Artist",
        album="Album",
        downloaded_quality="lossless",
        downloaded_at="2026-01-01T00:00:00Z",
    )
    await storage.upsert(mapping)
    track = await storage.get("yandex", "cache-001")
    assert track is not None
    assert track.state == "tmp"
    assert track.starred is False
    assert track.rating == 0


async def test_migration_002_repeatable(storage: SQLiteTrackIndex) -> None:
    """A second instance on the same DB initializes without failing."""
    second = SQLiteTrackIndex(storage.db_path)
    await second.initialize()
    try:
        mapping = TrackMapping(
            provider="yandex",
            external_id="cache-002",
            local_path="Artist/Album/02 - Track.flac",
            title="Track 2",
            artist="Artist",
            album="Album",
            downloaded_quality="lossless",
            downloaded_at="2026-01-01T00:00:00Z",
        )
        await second.upsert(mapping)
        track = await second.get("yandex", "cache-002")
        assert track is not None
        assert track.state == "tmp"
    finally:
        await second.close()


@pytest.mark.asyncio
async def test_cover_cache(storage: SQLiteTrackIndex) -> None:
    await storage.cover_set(
        url_hash="abc123",
        url="https://example.com/cover.jpg",
        local_path="/data/covers/abc123.jpg",
        content_type="image/jpeg",
        size=12345,
    )

    path = await storage.cover_get("abc123")
    assert path == "/data/covers/abc123.jpg"

    # Update accessed time
    await storage.cover_update_accessed("abc123")
