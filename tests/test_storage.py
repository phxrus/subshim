"""Tests for SQLite storage."""

from __future__ import annotations

import os
import sqlite3
import tempfile
from collections.abc import AsyncGenerator
from pathlib import Path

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
async def test_search_offset_paging_equal_downloaded_at_is_deterministic(
    storage: SQLiteTrackIndex,
) -> None:
    total = 450
    same_downloaded_at = "2026-01-01T00:00:00Z"
    for i in range(total):
        await storage.upsert(
            TrackMapping(
                provider="yandex",
                external_id=f"{i:04d}",
                local_path=f"path{i}.flac",
                title=f"Track {i}",
                artist="Artist",
                downloaded_quality="high",
                downloaded_at=same_downloaded_at,
            )
        )

    expected = [f"{i:04d}" for i in range(total)]
    first_page = await storage.search(limit=200, offset=0)
    second_page = await storage.search(limit=200, offset=200)
    third_page = await storage.search(limit=200, offset=400)

    combined = first_page + second_page + third_page
    assert [m.external_id for m in combined] == expected
    assert len({m.external_id for m in combined}) == total

    # Repeated calls and a paginated loop preserve the same total order.
    repeated = await storage.search(limit=200, offset=0)
    assert [m.external_id for m in repeated] == [m.external_id for m in first_page]
    loop_ids: list[str] = []
    offset = 0
    while True:
        page = await storage.search(limit=200, offset=offset)
        if not page:
            break
        loop_ids.extend(m.external_id for m in page)
        offset += len(page)
    assert loop_ids == expected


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


@pytest.mark.asyncio
async def test_external_ids_round_trip(storage: SQLiteTrackIndex) -> None:
    """album_id/artist_id survive upsert -> get (migration 004)."""
    mapping = TrackMapping(
        provider="upstream",
        external_id="ext-001",
        local_path="Artist/Album/01 - Track.flac",
        title="Track",
        artist="Artist",
        album="Album",
        album_id="album-42",
        artist_id="artist-7",
        downloaded_quality="lossless",
        downloaded_at="2026-01-01T00:00:00Z",
    )
    await storage.upsert(mapping)

    retrieved = await storage.get("upstream", "ext-001")
    assert retrieved is not None
    assert retrieved.album_id == "album-42"
    assert retrieved.artist_id == "artist-7"

    # Re-upsert overwrites the IDs
    mapping.album_id = "album-99"
    mapping.artist_id = "artist-1"
    await storage.upsert(mapping)
    updated = await storage.get("upstream", "ext-001")
    assert updated is not None
    assert updated.album_id == "album-99"
    assert updated.artist_id == "artist-1"


@pytest.mark.asyncio
async def test_migration_004_adds_columns_keeps_rows(tmp_path: Path) -> None:
    """A DB created before migration 004 gains the columns without losing rows."""
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE schema_version (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
        );
        INSERT INTO schema_version (version) VALUES (1), (2), (3);
        CREATE TABLE tracks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            provider TEXT NOT NULL,
            external_id TEXT NOT NULL,
            local_path TEXT NOT NULL,
            content_hash TEXT,
            file_size INTEGER,
            title TEXT NOT NULL,
            artist TEXT NOT NULL,
            album TEXT,
            album_artist TEXT,
            duration_seconds INTEGER,
            track_number INTEGER,
            disc_number INTEGER,
            year INTEGER,
            genre TEXT,
            artist_genres TEXT,
            isrc TEXT,
            explicit INTEGER,
            cover_url TEXT,
            downloaded_quality TEXT NOT NULL,
            bitrate INTEGER,
            codec TEXT,
            downloaded_at TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            state TEXT NOT NULL DEFAULT 'tmp',
            starred INTEGER NOT NULL DEFAULT 0,
            rating INTEGER NOT NULL DEFAULT 0,
            play_count INTEGER NOT NULL DEFAULT 0,
            last_played TEXT,
            UNIQUE (provider, external_id)
        );
        INSERT INTO tracks (provider, external_id, local_path, title, artist,
                            downloaded_quality, downloaded_at)
        VALUES ('yandex', 'legacy-1', 'legacy.flac', 'Legacy', 'Artist',
                'lossless', '2025-01-01T00:00:00Z');
        """
    )
    conn.commit()
    conn.close()

    index = SQLiteTrackIndex(str(db_path))
    await index.initialize()
    try:
        legacy = await index.get("yandex", "legacy-1")
        assert legacy is not None
        assert legacy.title == "Legacy"
        assert legacy.album_id is None
        assert legacy.artist_id is None

        columns = {
            row[1]
            for row in index._conn.execute("PRAGMA table_info(tracks)").fetchall()  # type: ignore[union-attr]
        }
        assert {"album_id", "artist_id"} <= columns
    finally:
        await index.close()


@pytest.mark.asyncio
async def test_fresh_db_has_no_playlist_tables(storage: SQLiteTrackIndex) -> None:
    """A fresh database creates neither playlists nor playlist_tracks."""
    assert storage._conn is not None
    names = {
        row["name"]
        for row in storage._conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE name IN ('playlists', 'playlist_tracks', "
            "'idx_playlist_tracks_playlist')"
        ).fetchall()
    }
    assert names == set()
    version = storage._conn.execute(
        "SELECT MAX(version) FROM schema_version"
    ).fetchone()
    assert version is not None
    assert version[0] == 8


@pytest.mark.asyncio
async def test_migration_005_drops_playlist_tables_keeps_other_data(
    tmp_path: Path,
) -> None:
    """A pre-005 DB with playlist rows migrates cleanly and keeps other data."""
    db_path = tmp_path / "legacy-playlists.db"
    index = SQLiteTrackIndex(str(db_path))
    await index.initialize()
    await index.upsert(
        TrackMapping(
            provider="yandex",
            external_id="legacy-1",
            local_path="legacy.flac",
            title="Legacy",
            artist="Artist",
            downloaded_quality="lossless",
            downloaded_at="2025-01-01T00:00:00Z",
        )
    )
    await index.upsert_album(
        provider="yandex",
        external_id="album-1",
        title="Album",
        artist="Artist",
        year=2020,
        genre=None,
        cover_url=None,
        track_count=1,
        duration_seconds=100,
    )
    await index.close()

    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE playlists (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            provider TEXT NOT NULL,
            external_id TEXT NOT NULL,
            name TEXT NOT NULL,
            description TEXT,
            owner TEXT,
            is_public INTEGER DEFAULT 0,
            track_count INTEGER DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            UNIQUE (provider, external_id)
        );
        CREATE TABLE playlist_tracks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            playlist_id INTEGER NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
            track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
            position INTEGER NOT NULL,
            added_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            UNIQUE (playlist_id, track_id)
        );
        CREATE INDEX idx_playlist_tracks_playlist
            ON playlist_tracks(playlist_id);
        INSERT INTO playlists (provider, external_id, name)
            VALUES ('yandex', 'p1', 'Old');
        INSERT INTO playlist_tracks (playlist_id, track_id, position)
            SELECT 1, id, 0 FROM tracks WHERE external_id = 'legacy-1';
        DELETE FROM schema_version WHERE version >= 5;
        """
    )
    conn.commit()
    conn.close()

    migrated = SQLiteTrackIndex(str(db_path))
    await migrated.initialize()
    try:
        names = {
            row["name"]
            for row in migrated._conn.execute(  # type: ignore[union-attr]
                "SELECT name FROM sqlite_master "
                "WHERE name IN ('playlists', 'playlist_tracks', "
                "'idx_playlist_tracks_playlist')"
            ).fetchall()
        }
        assert names == set()
        version = migrated._conn.execute(  # type: ignore[union-attr]
            "SELECT MAX(version) FROM schema_version"
        ).fetchone()
        assert version is not None
        assert version[0] == 8

        legacy = await migrated.get("yandex", "legacy-1")
        assert legacy is not None
        assert legacy.title == "Legacy"
        albums = migrated._conn.execute(  # type: ignore[union-attr]
            "SELECT COUNT(*) FROM albums WHERE external_id = 'album-1'"
        ).fetchone()
        assert albums is not None
        assert albums[0] == 1
    finally:
        await migrated.close()

    # Running the migrations again is safe.
    again = SQLiteTrackIndex(str(db_path))
    await again.initialize()
    try:
        still_there = await again.get("yandex", "legacy-1")
        assert still_there is not None
        assert still_there.title == "Legacy"
    finally:
        await again.close()


@pytest.mark.asyncio
async def test_migration_005_idempotent_without_playlist_tables(
    tmp_path: Path,
) -> None:
    """Migrating a DB at version 4 where the playlist tables are already gone."""
    db_path = tmp_path / "v4-no-playlists.db"
    index = SQLiteTrackIndex(str(db_path))
    await index.initialize()
    await index.upsert(
        TrackMapping(
            provider="yandex",
            external_id="keep-1",
            local_path="keep.flac",
            title="Keep",
            artist="Artist",
            downloaded_quality="high",
            downloaded_at="2025-01-01T00:00:00Z",
        )
    )
    assert index._conn is not None
    index._conn.execute("DELETE FROM schema_version WHERE version >= 5")
    index._conn.commit()
    await index.close()

    for _ in range(2):
        reopened = SQLiteTrackIndex(str(db_path))
        await reopened.initialize()
        try:
            assert reopened._conn is not None
            version = reopened._conn.execute(
                "SELECT MAX(version) FROM schema_version"
            ).fetchone()
            assert version is not None
            assert version[0] == 8
            kept = await reopened.get("yandex", "keep-1")
            assert kept is not None
            assert kept.title == "Keep"
        finally:
            await reopened.close()


@pytest.mark.asyncio
async def test_fresh_db_has_track_flags_and_no_flag_columns(
    storage: SQLiteTrackIndex,
) -> None:
    assert storage._conn is not None
    columns = {
        row["name"]
        for row in storage._conn.execute("PRAGMA table_info(tracks)").fetchall()
    }
    assert {"starred", "rating", "play_count", "last_played"} & columns == set()
    tables = {
        row["name"]
        for row in storage._conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }
    assert "track_flags" in tables


@pytest.mark.asyncio
async def test_migration_006_moves_flags_out_of_tracks(tmp_path: Path) -> None:
    """A version-5 DB keeps its flags after migration 006 and drops the columns."""
    db_path = tmp_path / "legacy-flags.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE schema_version (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
        );
        INSERT INTO schema_version (version) VALUES (1), (2), (3), (4), (5);
        CREATE TABLE tracks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            provider TEXT NOT NULL,
            external_id TEXT NOT NULL,
            local_path TEXT NOT NULL,
            content_hash TEXT,
            file_size INTEGER,
            title TEXT NOT NULL,
            artist TEXT NOT NULL,
            album TEXT,
            album_artist TEXT,
            album_id TEXT,
            artist_id TEXT,
            duration_seconds INTEGER,
            track_number INTEGER,
            disc_number INTEGER,
            year INTEGER,
            genre TEXT,
            artist_genres TEXT,
            isrc TEXT,
            explicit INTEGER,
            cover_url TEXT,
            downloaded_quality TEXT NOT NULL,
            bitrate INTEGER,
            codec TEXT,
            downloaded_at TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            state TEXT NOT NULL DEFAULT 'tmp',
            starred INTEGER NOT NULL DEFAULT 0,
            rating INTEGER NOT NULL DEFAULT 0,
            play_count INTEGER NOT NULL DEFAULT 0,
            last_played TEXT,
            UNIQUE (provider, external_id)
        );
        INSERT INTO tracks (
            provider, external_id, local_path, title, artist,
            downloaded_quality, downloaded_at, starred, rating,
            play_count, last_played
        ) VALUES
            ('yandex', 'flagged', 'flagged.flac', 'Flagged', 'Artist',
             'lossless', '2025-01-01T00:00:00Z', 1, 4, 2, '2025-02-01T00:00:00Z'),
            ('yandex', 'clean', 'clean.flac', 'Clean', 'Artist',
             'high', '2025-01-01T00:00:00Z', 0, 0, 0, NULL);
        """
    )
    conn.commit()
    conn.close()

    index = SQLiteTrackIndex(str(db_path))
    await index.initialize()
    try:
        assert index._conn is not None
        columns = {
            row["name"]
            for row in index._conn.execute("PRAGMA table_info(tracks)").fetchall()
        }
        assert {"starred", "rating", "play_count", "last_played"} & columns == set()
        version = index._conn.execute(
            "SELECT MAX(version) FROM schema_version"
        ).fetchone()
        assert version is not None
        assert version[0] == 8

        flagged = await index.get("yandex", "flagged")
        assert flagged is not None
        assert flagged.starred is True
        assert flagged.rating == 4
        assert flagged.play_count == 2
        assert flagged.last_played == "2025-02-01T00:00:00Z"

        clean = await index.get("yandex", "clean")
        assert clean is not None
        assert clean.starred is False
        assert clean.rating == 0
        assert clean.play_count == 0
        rows = index._conn.execute("SELECT external_id FROM track_flags").fetchall()
        assert [row["external_id"] for row in rows] == ["flagged"]
    finally:
        await index.close()


@pytest.mark.asyncio
async def test_star_track_does_not_create_partial_tracks_row(
    storage: SQLiteTrackIndex,
) -> None:
    await storage.star_track("yandex", "unknown-1")
    assert await storage.get("yandex", "unknown-1") is None
    assert await storage.count() == 0
    starred = await storage.list_starred()
    assert [record.external_id for record in starred] == ["unknown-1"]
    assert starred[0].starred is True


@pytest.mark.asyncio
async def test_extra_round_trip(storage: SQLiteTrackIndex) -> None:
    """TrackMapping.extra persists through upsert -> get (nested JSON)."""
    mapping = TrackMapping(
        provider="yandex",
        external_id="extra-1",
        local_path="Artist/Album/01 - Track.flac",
        title="Track",
        artist="Artist",
        downloaded_quality="lossless",
        downloaded_at="2026-01-01T00:00:00Z",
        extra={
            "r128_gain": -5.2,
            "format": "flac",
            "enrichment": {"source": "musicbrainz", "confidence": 0.94},
        },
    )
    await storage.upsert(mapping)

    retrieved = await storage.get("yandex", "extra-1")
    assert retrieved is not None
    assert retrieved.extra == {
        "r128_gain": -5.2,
        "format": "flac",
        "enrichment": {"source": "musicbrainz", "confidence": 0.94},
    }


@pytest.mark.asyncio
async def test_extra_defaults_to_none(storage: SQLiteTrackIndex) -> None:
    """A mapping without extra stores NULL and reads back as None."""
    mapping = TrackMapping(
        provider="yandex",
        external_id="extra-2",
        local_path="Artist/Album/01 - Track.flac",
        title="Track",
        artist="Artist",
        downloaded_quality="high",
        downloaded_at="2026-01-01T00:00:00Z",
    )
    await storage.upsert(mapping)

    retrieved = await storage.get("yandex", "extra-2")
    assert retrieved is not None
    assert retrieved.extra is None


@pytest.mark.asyncio
async def test_extra_is_replaced_by_re_upsert(storage: SQLiteTrackIndex) -> None:
    """Re-upserting with different extra replaces the previous value."""
    mapping = TrackMapping(
        provider="yandex",
        external_id="extra-3",
        local_path="Artist/Album/01 - Track.flac",
        title="Track",
        artist="Artist",
        downloaded_quality="high",
        downloaded_at="2026-01-01T00:00:00Z",
        extra={"a": 1},
    )
    await storage.upsert(mapping)

    mapping.extra = {"b": 2}
    await storage.upsert(mapping)

    retrieved = await storage.get("yandex", "extra-3")
    assert retrieved is not None
    assert retrieved.extra == {"b": 2}


@pytest.mark.asyncio
async def test_migration_007_adds_extra_column_keeps_rows(tmp_path: Path) -> None:
    """A DB at version 6 gains the extra column without losing existing rows."""
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE schema_version (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
        );
        INSERT INTO schema_version (version) VALUES (1), (2), (3), (4), (5), (6);
        CREATE TABLE tracks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            provider TEXT NOT NULL,
            external_id TEXT NOT NULL,
            local_path TEXT NOT NULL,
            content_hash TEXT,
            file_size INTEGER,
            title TEXT NOT NULL,
            artist TEXT NOT NULL,
            album TEXT,
            album_artist TEXT,
            album_id TEXT,
            artist_id TEXT,
            duration_seconds INTEGER,
            track_number INTEGER,
            disc_number INTEGER,
            year INTEGER,
            genre TEXT,
            artist_genres TEXT,
            isrc TEXT,
            explicit INTEGER,
            cover_url TEXT,
            downloaded_quality TEXT NOT NULL,
            bitrate INTEGER,
            codec TEXT,
            downloaded_at TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            state TEXT NOT NULL DEFAULT 'tmp',
            starred INTEGER NOT NULL DEFAULT 0,
            rating INTEGER NOT NULL DEFAULT 0,
            play_count INTEGER NOT NULL DEFAULT 0,
            last_played TEXT,
            UNIQUE (provider, external_id)
        );
        INSERT INTO tracks (provider, external_id, local_path, title, artist,
                            downloaded_quality, downloaded_at)
        VALUES ('yandex', 'legacy-1', 'legacy.flac', 'Legacy', 'Artist',
                'lossless', '2025-01-01T00:00:00Z');
        """
    )
    conn.commit()
    conn.close()

    index = SQLiteTrackIndex(str(db_path))
    await index.initialize()
    try:
        legacy = await index.get("yandex", "legacy-1")
        assert legacy is not None
        assert legacy.title == "Legacy"
        assert legacy.extra is None

        columns = {
            row[1]
            for row in index._conn.execute("PRAGMA table_info(tracks)").fetchall()  # type: ignore[union-attr]
        }
        assert "extra" in columns

        version = index._conn.execute(  # type: ignore[union-attr]
            "SELECT MAX(version) FROM schema_version"
        ).fetchone()
        assert version is not None
        assert version[0] == 8
    finally:
        await index.close()


@pytest.mark.asyncio
async def test_fresh_db_has_extra_column(tmp_path: Path) -> None:
    """A fresh database creates the extra column and lands at version 8."""
    db_path = tmp_path / "fresh.db"
    index = SQLiteTrackIndex(str(db_path))
    await index.initialize()
    try:
        assert index._conn is not None
        columns = {
            row["name"]
            for row in index._conn.execute("PRAGMA table_info(tracks)").fetchall()
        }
        assert "extra" in columns

        version = index._conn.execute(
            "SELECT MAX(version) FROM schema_version"
        ).fetchone()
        assert version is not None
        assert version[0] == 8

        # Round-trip still works on a fresh DB.
        mapping = TrackMapping(
            provider="yandex",
            external_id="fresh-1",
            local_path="fresh.flac",
            title="Fresh",
            artist="Artist",
            downloaded_quality="lossless",
            downloaded_at="2026-01-01T00:00:00Z",
            extra={"k": "v"},
        )
        await index.upsert(mapping)
        got = await index.get("yandex", "fresh-1")
        assert got is not None
        assert got.extra == {"k": "v"}
    finally:
        await index.close()
