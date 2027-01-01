from __future__ import annotations

import json
import logging
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from subshim.core.storage import AlbumMapping, ArtistMapping, TrackIndex, TrackMapping

logger = logging.getLogger("subshim.storage.sqlite")


def _now_iso() -> str:
    """Monotonically increasing ISO timestamp (nanoseconds) for LRU ordering."""
    return datetime.fromtimestamp(time.time_ns() / 1e9, UTC).isoformat()


def _encode_extra(extra: dict[str, Any] | None) -> str | None:
    """JSON-serialise ``extra`` for storage, or ``None`` when empty/absent."""
    if not extra:
        return None
    return json.dumps(extra)


def _decode_extra(value: str | None) -> dict[str, Any] | None:
    """JSON-deserialise ``extra`` from storage, or ``None`` when absent."""
    if value is None:
        return None
    try:
        return cast("dict[str, Any] | None", json.loads(value))
    except json.JSONDecodeError:
        # A corrupt payload must not kill reads; return None rather than clobber.
        return None


def _encode_quality_match(match: dict[str, Any] | None) -> str | None:
    """JSON-serialise ``quality_match`` for storage, or ``None`` when absent."""
    if match is None:
        return None
    return json.dumps(match)


def _decode_quality_match(value: str | None) -> dict[str, Any] | None:
    """JSON-deserialise ``quality_match``, returning ``None`` when invalid."""
    if value is None:
        return None
    try:
        decoded = json.loads(value)
    except json.JSONDecodeError:
        return None
    return decoded if isinstance(decoded, dict) else None


_TRACK_FLAG_COLUMNS = (
    "COALESCE(f.starred, 0) AS starred,"
    " COALESCE(f.rating, 0) AS rating,"
    " COALESCE(f.play_count, 0) AS play_count,"
    " f.last_played AS last_played"
)

_TRACK_SELECT = (
    "SELECT t.provider, t.external_id, t.local_path, t.content_hash,"
    " t.file_size, t.title, t.artist, t.album, t.album_artist, t.album_id,"
    " t.artist_id, t.duration_seconds, t.track_number, t.disc_number, t.year,"
    " t.genre, t.artist_genres, t.isrc, t.explicit, t.cover_url,"
    " t.downloaded_quality, t.bitrate, t.codec, t.downloaded_at,"
    " t.created_at, t.updated_at, t.state, t.extra,"
    " t.quality_checked_at, t.best_quality, t.best_provider, t.quality_match,"
    f" {_TRACK_FLAG_COLUMNS}"
    " FROM tracks t"
    " LEFT JOIN track_flags f"
    " ON f.provider = t.provider AND f.external_id = t.external_id"
)

# Flags-driven query so a star flag for a track with no local row still lists
# (with empty metadata) without creating a partial tracks row.
_FLAGGED_TRACK_SELECT = (
    "SELECT f.provider AS provider, f.external_id AS external_id,"
    " COALESCE(t.local_path, '') AS local_path, t.content_hash, t.file_size,"
    " COALESCE(t.title, '') AS title, COALESCE(t.artist, '') AS artist,"
    " t.album, t.album_artist, t.album_id, t.artist_id, t.duration_seconds,"
    " t.track_number, t.disc_number, t.year, t.genre, t.artist_genres, t.isrc,"
    " t.explicit, t.cover_url,"
    " COALESCE(t.downloaded_quality, 'unknown') AS downloaded_quality,"
    " t.bitrate, t.codec, t.downloaded_at, t.created_at,"
    " COALESCE(t.state, 'known') AS state,"
    " t.extra,"
    " t.quality_checked_at, t.best_quality, t.best_provider, t.quality_match,"
    " COALESCE(f.updated_at, t.updated_at) AS updated_at,"
    " f.starred AS starred, f.rating AS rating,"
    " f.play_count AS play_count, f.last_played AS last_played"
    " FROM track_flags f"
    " LEFT JOIN tracks t"
    " ON t.provider = f.provider AND t.external_id = f.external_id"
)


class SQLiteTrackIndex(TrackIndex):
    """SQLite implementation of TrackIndex."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        self._conn: sqlite3.Connection | None = None

    async def initialize(self) -> None:
        """Initialize database, create tables, run migrations."""
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row

        # Enable WAL mode
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.execute("PRAGMA synchronous = NORMAL")
        self._conn.execute("PRAGMA busy_timeout = 5000")
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA temp_store = MEMORY")

        await self._create_tables()
        await self._run_migrations()

    async def _create_tables(self) -> None:
        """Create all tables from schema."""
        schema = """
        CREATE TABLE IF NOT EXISTS schema_version (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
        );

        CREATE TABLE IF NOT EXISTS tracks (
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
            extra TEXT,
            quality_checked_at TEXT,
            best_quality TEXT,
            best_provider TEXT,
            quality_match TEXT,
            UNIQUE (provider, external_id)
        );

        CREATE INDEX IF NOT EXISTS idx_tracks_provider_external
            ON tracks(provider, external_id);
        CREATE INDEX IF NOT EXISTS idx_tracks_isrc
            ON tracks(isrc) WHERE isrc IS NOT NULL;
        CREATE INDEX IF NOT EXISTS idx_tracks_artist ON tracks(artist);
        CREATE INDEX IF NOT EXISTS idx_tracks_album ON tracks(album);
        CREATE INDEX IF NOT EXISTS idx_tracks_downloaded_at ON tracks(downloaded_at);
        CREATE INDEX IF NOT EXISTS idx_tracks_content_hash
            ON tracks(content_hash) WHERE content_hash IS NOT NULL;

        CREATE TABLE IF NOT EXISTS track_flags (
            provider TEXT NOT NULL,
            external_id TEXT NOT NULL,
            starred INTEGER NOT NULL DEFAULT 0,
            rating INTEGER NOT NULL DEFAULT 0,
            play_count INTEGER NOT NULL DEFAULT 0,
            last_played TEXT,
            updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            PRIMARY KEY (provider, external_id)
        );

        CREATE INDEX IF NOT EXISTS idx_track_flags_starred
            ON track_flags(starred) WHERE starred = 1;

        CREATE TABLE IF NOT EXISTS albums (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            provider TEXT NOT NULL,
            external_id TEXT NOT NULL,
            title TEXT NOT NULL,
            artist TEXT,
            year INTEGER,
            genre TEXT,
            cover_url TEXT,
            track_count INTEGER DEFAULT 0,
            duration_seconds INTEGER DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            UNIQUE (provider, external_id)
        );

        CREATE INDEX IF NOT EXISTS idx_albums_provider_external
            ON albums(provider, external_id);
        CREATE INDEX IF NOT EXISTS idx_albums_artist ON albums(artist);

        CREATE TABLE IF NOT EXISTS artists (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            provider TEXT NOT NULL,
            external_id TEXT NOT NULL,
            name TEXT NOT NULL,
            genres TEXT,
            cover_url TEXT,
            album_count INTEGER DEFAULT 0,
            track_count INTEGER DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            UNIQUE (provider, external_id)
        );

        CREATE INDEX IF NOT EXISTS idx_artists_provider_external
            ON artists(provider, external_id);
        CREATE INDEX IF NOT EXISTS idx_artists_name ON artists(name);

        CREATE TABLE IF NOT EXISTS metadata_cache (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            provider TEXT NOT NULL,
            entity_type TEXT NOT NULL,
            external_id TEXT NOT NULL,
            payload TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            UNIQUE (provider, entity_type, external_id)
        );

        CREATE INDEX IF NOT EXISTS idx_metadata_cache_expires
            ON metadata_cache(expires_at);

        CREATE TABLE IF NOT EXISTS cover_cache (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            url_hash TEXT NOT NULL,
            url TEXT NOT NULL,
            local_path TEXT NOT NULL,
            content_type TEXT,
            file_size INTEGER,
            width INTEGER,
            height INTEGER,
            accessed_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            UNIQUE (url_hash)
        );

        CREATE INDEX IF NOT EXISTS idx_cover_cache_accessed ON cover_cache(accessed_at);

        -- Triggers for updated_at
        CREATE TRIGGER IF NOT EXISTS trg_tracks_updated_at
        AFTER UPDATE ON tracks
        BEGIN
            UPDATE tracks SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
            WHERE id = NEW.id;
        END;

        CREATE TRIGGER IF NOT EXISTS trg_albums_updated_at
        AFTER UPDATE ON albums
        BEGIN
            UPDATE albums SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
            WHERE id = NEW.id;
        END;

        CREATE TRIGGER IF NOT EXISTS trg_artists_updated_at
        AFTER UPDATE ON artists
        BEGIN
            UPDATE artists SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
            WHERE id = NEW.id;
        END;
        """
        if self._conn is None:
            raise RuntimeError("DB not initialized")
        self._conn.executescript(schema)
        self._conn.commit()

    async def _run_migrations(self) -> None:
        """Run pending migrations."""
        # Get current version
        assert self._conn is not None, "Connection not initialized"
        cursor = self._conn.execute("SELECT MAX(version) FROM schema_version")
        row = cursor.fetchone()
        current_version = row[0] if row and row[0] is not None else 0

        # Define migrations
        migrations = {
            1: self._migration_001_initial,
            2: self._migration_002_cache_columns,
            3: self._migration_003_play_columns,
            4: self._migration_004_external_album_artist_ids,
            5: self._migration_005_drop_playlist_tables,
            6: self._migration_006_track_flags,
            7: self._migration_007_extra_column,
            8: self._migration_008_quality_columns,
        }

        for version in range(current_version + 1, max(migrations.keys()) + 1):
            if version in migrations:
                await migrations[version]()
                self._conn.execute(
                    "INSERT INTO schema_version (version) VALUES (?)", (version,)
                )
                self._conn.commit()

    async def _migration_001_initial(self) -> None:
        """Initial schema is already created in _create_tables."""

    async def _migration_002_cache_columns(self) -> None:
        """Add state, starred, rating columns to tracks table if missing."""
        assert self._conn is not None, "Connection not initialized"
        existing = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(tracks)").fetchall()
        }
        for column, ddl in (
            ("state", "state TEXT NOT NULL DEFAULT 'tmp'"),
            ("starred", "starred INTEGER NOT NULL DEFAULT 0"),
            ("rating", "rating INTEGER NOT NULL DEFAULT 0"),
        ):
            if column not in existing:
                self._conn.execute(f"ALTER TABLE tracks ADD COLUMN {ddl}")

    async def _migration_003_play_columns(self) -> None:
        """Add play_count and last_played columns to tracks table if missing."""
        assert self._conn is not None, "Connection not initialized"
        existing = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(tracks)").fetchall()
        }
        for column, ddl in (
            ("play_count", "play_count INTEGER NOT NULL DEFAULT 0"),
            ("last_played", "last_played TEXT"),
        ):
            if column not in existing:
                self._conn.execute(f"ALTER TABLE tracks ADD COLUMN {ddl}")

    async def _migration_004_external_album_artist_ids(self) -> None:
        """Add album_id and artist_id columns to tracks table if missing."""
        assert self._conn is not None, "Connection not initialized"
        existing = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(tracks)").fetchall()
        }
        for column, ddl in (
            ("album_id", "album_id TEXT"),
            ("artist_id", "artist_id TEXT"),
        ):
            if column not in existing:
                self._conn.execute(f"ALTER TABLE tracks ADD COLUMN {ddl}")

    async def _migration_005_drop_playlist_tables(self) -> None:
        """Drop the dead playlists and playlist_tracks tables (ADR-0021).

        The tables were never written and model a remote playlist poorly
        (mandatory local track FK, unique per-track constraint). Dropping them
        is idempotent: a database where they are already absent migrates to
        the same state.
        """
        assert self._conn is not None, "Connection not initialized"
        self._conn.execute("DROP INDEX IF EXISTS idx_playlist_tracks_playlist")
        self._conn.execute("DROP TABLE IF EXISTS playlist_tracks")
        self._conn.execute("DROP TABLE IF EXISTS playlists")

    async def _migration_006_track_flags(self) -> None:
        """Move starred/rating/play columns out of the tracks table.

        Flags live in ``track_flags`` keyed by (provider, external_id), so a
        flag never requires a partial tracks row. Existing flags are copied
        before the old columns are dropped; both steps are idempotent.
        """
        assert self._conn is not None, "Connection not initialized"
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS track_flags (
                provider TEXT NOT NULL,
                external_id TEXT NOT NULL,
                starred INTEGER NOT NULL DEFAULT 0,
                rating INTEGER NOT NULL DEFAULT 0,
                play_count INTEGER NOT NULL DEFAULT 0,
                last_played TEXT,
                updated_at TEXT NOT NULL DEFAULT
                    (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                PRIMARY KEY (provider, external_id)
            )
            """
        )
        self._conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_track_flags_starred
                ON track_flags(starred) WHERE starred = 1
            """
        )
        existing = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(tracks)").fetchall()
        }
        if {"starred", "rating", "play_count", "last_played"} <= existing:
            self._conn.execute(
                """
                INSERT INTO track_flags (
                    provider, external_id, starred, rating, play_count,
                    last_played, updated_at
                )
                SELECT provider, external_id, starred, rating, play_count,
                    last_played, updated_at
                FROM tracks
                WHERE starred <> 0 OR rating <> 0 OR play_count <> 0
                    OR last_played IS NOT NULL
                ON CONFLICT(provider, external_id) DO UPDATE SET
                    starred = excluded.starred,
                    rating = excluded.rating,
                    play_count = excluded.play_count,
                    last_played = excluded.last_played,
                    updated_at = excluded.updated_at
                """
            )
        for column in ("starred", "rating", "play_count", "last_played"):
            if column in existing:
                self._conn.execute(f"ALTER TABLE tracks DROP COLUMN {column}")

    async def _migration_007_extra_column(self) -> None:
        """Add nullable JSON ``extra`` column to the tracks table if missing.

        Existing rows get ``extra = NULL``; no data is lost. Fresh installs get
        the column via ``_create_tables`` (version 8 schema).
        """
        assert self._conn is not None, "Connection not initialized"
        existing = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(tracks)").fetchall()
        }
        if "extra" not in existing:
            self._conn.execute("ALTER TABLE tracks ADD COLUMN extra TEXT")

    async def _migration_008_quality_columns(self) -> None:
        """Add nullable quality-upgrade state columns (ADR-0038)."""
        assert self._conn is not None, "Connection not initialized"
        existing = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(tracks)").fetchall()
        }
        for column, ddl in (
            ("quality_checked_at", "quality_checked_at TEXT"),
            ("best_quality", "best_quality TEXT"),
            ("best_provider", "best_provider TEXT"),
            ("quality_match", "quality_match TEXT"),
        ):
            if column not in existing:
                self._conn.execute(f"ALTER TABLE tracks ADD COLUMN {ddl}")

    async def close(self) -> None:
        if self._conn:
            # Checkpoint the WAL so the database file is left consistent on
            # shutdown. A checkpoint failure must not prevent the connection
            # from being closed.
            try:
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error as exc:  # pragma: no cover - defensive
                logger.warning(
                    "sqlite_wal_checkpoint_failed path=%s error=%s",
                    str(self.db_path),
                    str(exc),
                )
            self._conn.close()
            self._conn = None

    def _row_to_mapping(self, row: sqlite3.Row) -> TrackMapping:
        return TrackMapping(
            provider=row["provider"],
            external_id=row["external_id"],
            local_path=row["local_path"],
            content_hash=row["content_hash"],
            file_size=row["file_size"],
            title=row["title"],
            artist=row["artist"],
            album=row["album"],
            album_artist=row["album_artist"],
            album_id=row["album_id"],
            artist_id=row["artist_id"],
            duration_seconds=row["duration_seconds"],
            track_number=row["track_number"],
            disc_number=row["disc_number"],
            year=row["year"],
            genre=row["genre"],
            artist_genres=row["artist_genres"],
            isrc=row["isrc"],
            explicit=bool(row["explicit"]) if row["explicit"] is not None else None,
            cover_url=row["cover_url"],
            downloaded_quality=row["downloaded_quality"],
            bitrate=row["bitrate"],
            codec=row["codec"],
            downloaded_at=row["downloaded_at"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            state=row["state"],
            starred=bool(row["starred"]),
            rating=row["rating"],
            play_count=row["play_count"],
            last_played=row["last_played"],
            extra=_decode_extra(row["extra"]),
            quality_checked_at=row["quality_checked_at"],
            best_quality=row["best_quality"],
            best_provider=row["best_provider"],
            quality_match=_decode_quality_match(row["quality_match"]),
        )

    async def get(self, provider: str, external_id: str) -> TrackMapping | None:
        assert self._conn is not None
        cursor = self._conn.execute(
            f"{_TRACK_SELECT} WHERE t.provider = ? AND t.external_id = ?",
            (provider, external_id),
        )
        row = cursor.fetchone()
        return self._row_to_mapping(row) if row else None

    async def upsert(self, record: TrackMapping) -> None:
        assert self._conn is not None
        self._conn.execute(
            """
            INSERT INTO tracks (
                provider, external_id, local_path, content_hash, file_size,
                title, artist, album, album_artist, album_id, artist_id,
                duration_seconds,
                track_number, disc_number, year, genre, artist_genres,
                isrc, explicit, cover_url, downloaded_quality,
                bitrate, codec, downloaded_at, state, extra,
                quality_checked_at, best_quality, best_provider, quality_match
            ) VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?
            )
            ON CONFLICT(provider, external_id) DO UPDATE SET
                local_path = excluded.local_path,
                content_hash = excluded.content_hash,
                file_size = excluded.file_size,
                title = excluded.title,
                artist = excluded.artist,
                album = excluded.album,
                album_artist = excluded.album_artist,
                album_id = excluded.album_id,
                artist_id = excluded.artist_id,
                duration_seconds = excluded.duration_seconds,
                track_number = excluded.track_number,
                disc_number = excluded.disc_number,
                year = excluded.year,
                genre = excluded.genre,
                artist_genres = excluded.artist_genres,
                isrc = excluded.isrc,
                explicit = excluded.explicit,
                cover_url = excluded.cover_url,
                downloaded_quality = excluded.downloaded_quality,
                bitrate = excluded.bitrate,
                codec = excluded.codec,
                downloaded_at = excluded.downloaded_at,
                state = excluded.state,
                extra = excluded.extra,
                quality_checked_at = excluded.quality_checked_at,
                best_quality = excluded.best_quality,
                best_provider = excluded.best_provider,
                quality_match = excluded.quality_match,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
        """,
            (
                record.provider,
                record.external_id,
                record.local_path,
                record.content_hash,
                record.file_size,
                record.title,
                record.artist,
                record.album,
                record.album_artist,
                record.album_id,
                record.artist_id,
                record.duration_seconds,
                record.track_number,
                record.disc_number,
                record.year,
                record.genre,
                record.artist_genres,
                record.isrc,
                1 if record.explicit else 0 if record.explicit is not None else None,
                record.cover_url,
                record.downloaded_quality,
                record.bitrate,
                record.codec,
                record.downloaded_at,
                record.state,
                _encode_extra(record.extra),
                record.quality_checked_at,
                record.best_quality,
                record.best_provider,
                _encode_quality_match(record.quality_match),
            ),
        )
        self._conn.commit()

    async def backfill_file_sizes(
        self, persisted_dir: Path, downloads_dir: Path
    ) -> tuple[int, int]:
        """Fill tracks.file_size from disk where NULL or stale.

        Returns ``(updated, missing)``: rows whose size was written and rows
        whose local file could not be found (skipped). No schema change.
        """
        assert self._conn is not None
        rows = self._conn.execute(
            "SELECT provider, external_id, local_path, file_size FROM tracks"
        ).fetchall()
        updated = 0
        missing = 0
        for row in rows:
            local_path = row["local_path"]
            if not local_path:
                missing += 1
                continue
            path: Path | None = None
            for root in (persisted_dir, downloads_dir):
                candidate = root / local_path
                if candidate.is_file():
                    path = candidate
                    break
            if path is None:
                missing += 1
                continue
            size = path.stat().st_size
            if row["file_size"] == size:
                continue
            self._conn.execute(
                "UPDATE tracks SET file_size = ? "
                "WHERE provider = ? AND external_id = ?",
                (size, row["provider"], row["external_id"]),
            )
            updated += 1
        self._conn.commit()
        return updated, missing

    async def claim_quality_check(
        self,
        provider: str,
        external_id: str,
        *,
        now: str,
        cutoff: str,
    ) -> bool:
        """Atomically claim a stale check under the TTL rule."""
        assert self._conn is not None
        cursor = self._conn.execute(
            """
            UPDATE tracks
            SET quality_checked_at = ?
            WHERE provider = ? AND external_id = ?
              AND (quality_checked_at IS NULL OR quality_checked_at < ?)
            """,
            (now, provider, external_id, cutoff),
        )
        self._conn.commit()
        return cursor.rowcount == 1

    async def update_quality_result(
        self,
        provider: str,
        external_id: str,
        *,
        best_quality: str | None,
        best_provider: str | None,
        quality_match: dict[str, Any] | None,
    ) -> None:
        """Store the best matched candidate without changing the claim time."""
        assert self._conn is not None
        self._conn.execute(
            """
            UPDATE tracks
            SET best_quality = ?, best_provider = ?, quality_match = ?
            WHERE provider = ? AND external_id = ?
            """,
            (
                best_quality,
                best_provider,
                _encode_quality_match(quality_match),
                provider,
                external_id,
            ),
        )
        self._conn.commit()

    async def update_quality_after_replace(
        self,
        provider: str,
        external_id: str,
        *,
        content_hash: str | None,
        file_size: int | None,
        bitrate: int | None,
        codec: str | None,
        quality_checked_at: str,
        best_quality: str | None,
        best_provider: str | None,
        quality_match: dict[str, Any] | None,
    ) -> None:
        """Refresh file facts and quality state after a successful swap."""
        assert self._conn is not None
        self._conn.execute(
            """
            UPDATE tracks
            SET content_hash = ?, file_size = ?, bitrate = ?, codec = ?,
                quality_checked_at = ?, best_quality = ?, best_provider = ?,
                quality_match = ?
            WHERE provider = ? AND external_id = ?
            """,
            (
                content_hash,
                file_size,
                bitrate,
                codec,
                quality_checked_at,
                best_quality,
                best_provider,
                _encode_quality_match(quality_match),
                provider,
                external_id,
            ),
        )
        self._conn.commit()

    async def reset_quality_state(self, provider: str, external_id: str) -> None:
        """Clear quality-upgrade state on a fresh download."""
        assert self._conn is not None
        self._conn.execute(
            """
            UPDATE tracks
            SET quality_checked_at = NULL, best_quality = NULL,
                best_provider = NULL, quality_match = NULL
            WHERE provider = ? AND external_id = ?
            """,
            (provider, external_id),
        )
        self._conn.commit()

    async def delete(self, provider: str, external_id: str) -> bool:
        assert self._conn is not None
        cursor = self._conn.execute(
            "DELETE FROM tracks WHERE provider = ? AND external_id = ?",
            (provider, external_id),
        )
        self._conn.commit()
        return cursor.rowcount > 0

    async def update_flags(
        self,
        provider: str,
        external_id: str,
        *,
        starred: bool | None = None,
        rating: int | None = None,
    ) -> None:
        """Update starred/rating flags for a track. No-op if record doesn't exist."""
        assert self._conn is not None
        if starred is None and rating is None:
            return  # Nothing to update

        starred_value = (1 if starred else 0) if starred is not None else None
        rating_value = rating
        self._conn.execute(
            """
            INSERT INTO track_flags (
                provider, external_id, starred, rating, updated_at
            )
            VALUES (?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%fZ','now'))
            ON CONFLICT(provider, external_id) DO UPDATE SET
                starred = COALESCE(?, track_flags.starred),
                rating = COALESCE(?, track_flags.rating),
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
            """,
            (
                provider,
                external_id,
                starred_value or 0,
                rating_value or 0,
                starred_value,
                rating_value,
            ),
        )
        self._conn.commit()

    async def record_play(
        self, provider: str, external_id: str, played_at: str
    ) -> None:
        """Increment the play counter. A missing record is not an error."""
        assert self._conn is not None, "Connection not initialized"
        self._conn.execute(
            """
            INSERT INTO track_flags (
                provider, external_id, play_count, last_played, updated_at
            )
            VALUES (?, ?, 1, ?, ?)
            ON CONFLICT(provider, external_id) DO UPDATE SET
                play_count = track_flags.play_count + 1,
                last_played = excluded.last_played,
                updated_at = excluded.updated_at
            """,
            (provider, external_id, played_at, played_at),
        )
        self._conn.commit()

    async def star_track(self, provider: str, external_id: str) -> None:
        """Mark a track as starred without creating a partial tracks row."""
        assert self._conn is not None, "Connection not initialized"
        self._conn.execute(
            """
            INSERT INTO track_flags (provider, external_id, starred, updated_at)
            VALUES (?, ?, 1, strftime('%Y-%m-%dT%H:%M:%fZ','now'))
            ON CONFLICT(provider, external_id) DO UPDATE SET
                starred = 1, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
            """,
            (provider, external_id),
        )
        self._conn.commit()

    async def count(self) -> int:
        assert self._conn is not None, "Connection not initialized"
        cursor = self._conn.execute("SELECT COUNT(*) FROM tracks")
        result = cursor.fetchone()
        return int(result[0]) if result else 0

    async def search(
        self,
        *,
        query: str | None = None,
        provider: str | None = None,
        artist: str | None = None,
        album: str | None = None,
        genre: str | None = None,
        year: int | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[TrackMapping]:
        assert self._conn is not None, "Connection not initialized"
        conditions = []
        params = []

        if provider:
            conditions.append("t.provider = ?")
            params.append(provider)
        if artist:
            conditions.append("t.artist LIKE ?")
            params.append(f"%{artist}%")
        if album:
            conditions.append("t.album LIKE ?")
            params.append(f"%{album}%")
        if genre:
            conditions.append("t.genre LIKE ?")
            params.append(f"%{genre}%")
        if year:
            conditions.append("t.year = ?")
            params.append(str(year))
        if query:
            conditions.append("(t.title LIKE ? OR t.artist LIKE ? OR t.album LIKE ?)")
            params.extend([f"%{query}%"] * 3)

        where_clause = " WHERE " + " AND ".join(conditions) if conditions else ""
        sql = (
            f"{_TRACK_SELECT}{where_clause} "
            "ORDER BY t.downloaded_at DESC, t.id ASC LIMIT ? OFFSET ?"
        )
        params.extend([str(limit), str(offset)])
        cursor = self._conn.execute(sql, params)
        return [self._row_to_mapping(row) for row in cursor.fetchall()]

    async def get_by_hash(self, content_hash: str) -> TrackMapping | None:
        assert self._conn is not None
        cursor = self._conn.execute(
            f"{_TRACK_SELECT} WHERE t.content_hash = ?", (content_hash,)
        )
        row = cursor.fetchone()
        return self._row_to_mapping(row) if row else None

    async def get_recent(self, limit: int = 20) -> list[TrackMapping]:
        assert self._conn is not None
        cursor = self._conn.execute(
            f"{_TRACK_SELECT} ORDER BY t.downloaded_at DESC LIMIT ?", (limit,)
        )
        return [self._row_to_mapping(row) for row in cursor.fetchall()]

    async def list_starred(
        self, limit: int = 100, offset: int = 0
    ) -> list[TrackMapping]:
        assert self._conn is not None
        cursor = self._conn.execute(
            f"{_FLAGGED_TRACK_SELECT} WHERE f.starred = 1 "
            "ORDER BY f.updated_at DESC, f.external_id, f.provider "
            "LIMIT ? OFFSET ?",
            (limit, offset),
        )
        return [self._row_to_mapping(row) for row in cursor.fetchall()]

    async def get_starred_map(
        self, keys: list[tuple[str, str]]
    ) -> dict[tuple[str, str], str | None]:
        """Return updated timestamps only for keys with starred=1."""
        assert self._conn is not None
        if not keys:
            return {}
        placeholders = ", ".join("(?, ?)" for _ in keys)
        flat = [item for pair in keys for item in pair]
        cursor = self._conn.execute(
            f"SELECT provider, external_id, updated_at FROM track_flags "
            f"WHERE starred = 1 AND (provider, external_id) IN ({placeholders})",
            flat,
        )
        return {
            (row["provider"], row["external_id"]): row["updated_at"]
            for row in cursor.fetchall()
        }

    async def list_starred_albums(
        self, limit: int = 100, offset: int = 0
    ) -> list[AlbumMapping]:
        """Starred albums (from tracks with starred=1), newest first.

        external_id takes the real t.album_id from the track if it is not NULL -
        then getMusicDirectory(id) resolves the album through provider.get_album.
        For old rows without album_id the fallback is f'{provider}:{title}' (such
        albums are not navigable; they are filled on the next track upsert).
        """
        assert self._conn is not None
        cursor = self._conn.execute(
            "SELECT t.provider as provider, MAX(f.updated_at) as updated_at,"
            " t.album as title, t.artist as artist,"
            " MAX(t.album_id) as album_id, MAX(t.artist_id) as album_artist_id,"
            " MIN(t.year) as year, MAX(t.genre) as genre,"
            " MAX(t.cover_url) as cover_url, COUNT(*) as track_count,"
            " MAX(t.duration_seconds) as duration_seconds,"
            " MAX(t.created_at) as created_at"
            " FROM tracks t"
            " JOIN track_flags f ON f.provider = t.provider"
            " AND f.external_id = t.external_id"
            " WHERE f.starred = 1 AND t.album IS NOT NULL AND t.album <> ''"
            " GROUP BY t.provider, t.album"
            " ORDER BY MAX(f.updated_at) DESC, t.album, t.provider"
            " LIMIT ? OFFSET ?",
            (limit, offset),
        )
        rows = cursor.fetchall()
        return [
            AlbumMapping(
                provider=t["provider"],
                external_id=t["album_id"] or f"{t['provider']}:{t['title']}",
                title=t["title"],
                artist=t["artist"],
                artist_id=t["album_artist_id"],
                year=t["year"],
                genre=t["genre"],
                cover_url=t["cover_url"],
                track_count=t["track_count"],
                duration_seconds=t["duration_seconds"],
                created_at=t["created_at"],
                updated_at=t["updated_at"],
            )
            for t in rows
        ]

    async def list_starred_artists(
        self, limit: int = 100, offset: int = 0
    ) -> list[ArtistMapping]:
        """Starred artists (from tracks with starred=1), newest first.

        external_id takes the real t.artist_id from the track if it is not NULL -
        then getMusicDirectory(id) resolves the artist through provider.get_artist.
        For old rows without artist_id the fallback is f'{provider}:{name}'
        (such artists are not navigable; they are filled on the next track upsert).
        """
        assert self._conn is not None
        cursor = self._conn.execute(
            "SELECT t.provider as provider, MAX(f.updated_at) as updated_at,"
            " t.artist as name,"
            " MAX(t.artist_id) as artist_id,"
            " MAX(t.genre) as genres, MAX(t.cover_url) as cover_url,"
            " COUNT(DISTINCT t.album) as album_count, COUNT(*) as track_count,"
            " MAX(t.created_at) as created_at"
            " FROM tracks t"
            " JOIN track_flags f ON f.provider = t.provider"
            " AND f.external_id = t.external_id"
            " WHERE f.starred = 1 AND t.artist IS NOT NULL AND t.artist <> ''"
            " GROUP BY t.provider, t.artist"
            " ORDER BY MAX(f.updated_at) DESC, t.artist, t.provider"
            " LIMIT ? OFFSET ?",
            (limit, offset),
        )
        rows = cursor.fetchall()
        return [
            ArtistMapping(
                provider=t["provider"],
                external_id=t["artist_id"] or f"{t['provider']}:{t['name']}",
                name=t["name"],
                genres=t["genres"],
                cover_url=t["cover_url"],
                album_count=t["album_count"],
                track_count=t["track_count"],
                created_at=t["created_at"],
                updated_at=t["updated_at"],
            )
            for t in rows
        ]

    async def list_expired_tmp(self, before_iso: str) -> list[TrackMapping]:
        """Return tmp tracks downloaded earlier than before_iso."""
        assert self._conn is not None
        cursor = self._conn.execute(
            f"{_TRACK_SELECT} WHERE t.state = 'tmp' AND t.downloaded_at < ?",
            (before_iso,),
        )
        return [self._row_to_mapping(row) for row in cursor.fetchall()]

    # Album methods
    async def upsert_album(
        self,
        provider: str,
        external_id: str,
        title: str,
        artist: str | None,
        year: int | None,
        genre: str | None,
        cover_url: str | None,
        track_count: int,
        duration_seconds: int,
    ) -> None:
        assert self._conn is not None
        self._conn.execute(
            """
            INSERT INTO albums (
                provider, external_id, title, artist, year, genre, cover_url,
                track_count, duration_seconds
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(provider, external_id) DO UPDATE SET
                title = excluded.title,
                artist = excluded.artist,
                year = excluded.year,
                genre = excluded.genre,
                cover_url = excluded.cover_url,
                track_count = excluded.track_count,
                duration_seconds = excluded.duration_seconds,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
        """,
            (
                provider,
                external_id,
                title,
                artist,
                year,
                genre,
                cover_url,
                track_count,
                duration_seconds,
            ),
        )
        self._conn.commit()

    async def upsert_artist(
        self,
        provider: str,
        external_id: str,
        name: str,
        genres: str | None,
        cover_url: str | None,
        album_count: int,
        track_count: int,
    ) -> None:
        assert self._conn is not None
        self._conn.execute(
            """
            INSERT INTO artists (
                provider, external_id, name, genres, cover_url, album_count,
                track_count
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(provider, external_id) DO UPDATE SET
                name = excluded.name,
                genres = excluded.genres,
                cover_url = excluded.cover_url,
                album_count = excluded.album_count,
                track_count = excluded.track_count,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
        """,
            (provider, external_id, name, genres, cover_url, album_count, track_count),
        )
        self._conn.commit()

    # Metadata cache
    async def cache_get(
        self, provider: str, entity_type: str, external_id: str
    ) -> str | None:
        assert self._conn is not None
        cursor = self._conn.execute(
            "SELECT payload FROM metadata_cache"
            " WHERE provider = ? AND entity_type = ? AND external_id = ?"
            " AND expires_at > datetime('now')",
            (provider, entity_type, external_id),
        )
        row = cursor.fetchone()
        return row["payload"] if row else None

    async def cache_set(
        self,
        provider: str,
        entity_type: str,
        external_id: str,
        payload: str,
        ttl_seconds: int,
    ) -> None:
        assert self._conn is not None
        from datetime import UTC, datetime, timedelta

        # Use SQLite-compatible format (YYYY-MM-DD HH:MM:SS)
        expires_at = (datetime.now(UTC) + timedelta(seconds=ttl_seconds)).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        self._conn.execute(
            """
            INSERT INTO metadata_cache (
                provider, entity_type, external_id, payload, expires_at
            )
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(provider, entity_type, external_id) DO UPDATE SET
                payload = excluded.payload,
                expires_at = excluded.expires_at
        """,
            (provider, entity_type, external_id, payload, expires_at),
        )
        self._conn.commit()

    async def cache_cleanup_expired(self) -> int:
        assert self._conn is not None
        cursor = self._conn.execute(
            "DELETE FROM metadata_cache WHERE expires_at <= datetime('now')"
        )
        self._conn.commit()
        return cursor.rowcount

    # Cover cache
    async def cover_get(self, url_hash: str) -> str | None:
        assert self._conn is not None
        cursor = self._conn.execute(
            "SELECT local_path FROM cover_cache WHERE url_hash = ?", (url_hash,)
        )
        row = cursor.fetchone()
        if row:
            await self.cover_update_accessed(url_hash)
            return str(row["local_path"])
        return None

    async def cover_set(
        self, url_hash: str, url: str, local_path: str, content_type: str, size: int
    ) -> None:
        assert self._conn is not None
        now = _now_iso()
        self._conn.execute(
            """
            INSERT INTO cover_cache (
                url_hash, url, local_path, content_type, file_size, accessed_at,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(url_hash) DO UPDATE SET
                url = excluded.url,
                local_path = excluded.local_path,
                content_type = excluded.content_type,
                file_size = excluded.file_size,
                accessed_at = excluded.accessed_at,
                created_at = excluded.created_at,
                id = excluded.id
        """,
            (url_hash, url, local_path, content_type, size, now, now),
        )
        self._conn.commit()

    async def cover_update_accessed(self, url_hash: str) -> None:
        assert self._conn is not None
        accessed_at = _now_iso()
        self._conn.execute(
            "UPDATE cover_cache SET accessed_at = ?, "
            "id = (SELECT MAX(id) + 1 FROM cover_cache) WHERE url_hash = ?",
            (accessed_at, url_hash),
        )
        self._conn.commit()

    async def cover_delete(self, url_hash: str) -> bool:
        assert self._conn is not None
        cursor = self._conn.execute(
            "DELETE FROM cover_cache WHERE url_hash = ?", (url_hash,)
        )
        self._conn.commit()
        return cursor.rowcount > 0

    async def cover_total_size(self) -> int:
        assert self._conn is not None
        cursor = self._conn.execute(
            "SELECT COALESCE(SUM(file_size), 0) FROM cover_cache"
        )
        row = cursor.fetchone()
        return int(row[0]) if row else 0

    async def cover_evict_lru(self, limit: int) -> list[str]:
        """Delete up to `limit` records with the smallest accessed_at.

        Returns:
            Local paths of the deleted records (to delete the files from disk).
        """
        assert self._conn is not None
        if limit <= 0:
            return []
        cursor = self._conn.execute(
            "SELECT url_hash, local_path FROM cover_cache "
            "ORDER BY accessed_at ASC, id ASC LIMIT ?",
            (limit,),
        )
        rows = cursor.fetchall()
        if not rows:
            return []
        self._conn.executemany(
            "DELETE FROM cover_cache WHERE url_hash = ?",
            [(str(row["url_hash"]),) for row in rows],
        )
        self._conn.commit()
        return [str(row["local_path"]) for row in rows]
