from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path
from typing import cast


class LibraryIndexStore:
    """Library index store (ADR-0015).

    A disposable SQLite database at ``<data_dir>/library-index.db`` that maps
    downloaded/persisted files to providers. Only the ``library`` CLI opens it
    — the server never does. ``user_version`` = 1. Reopening at an older
    version follows the ADR rule; an unknown or corrupt version raises a clear
    error rather than silently rebuilding.
    """

    USER_VERSION = 1

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = str(db_path)
        self._conn: sqlite3.Connection | None = None

    @property
    def path(self) -> str:
        """Return the database path."""
        return self.db_path

    async def initialize(self) -> None:
        """Open the database, apply PRAGMAs, check version, create schema."""
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row

        # Enable WAL mode
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.execute("PRAGMA synchronous = NORMAL")
        self._conn.execute("PRAGMA busy_timeout = 5000")
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA temp_store = MEMORY")

        await self._check_version()
        await self._create_tables()

    async def _check_version(self) -> None:
        """Verify ``PRAGMA user_version``.

        - New/empty DB: set version to USER_VERSION and mark the meta table.
        - Matching USER_VERSION: proceed normally.
        - Lower (older) version: follow ADR rule — we do not auto-migrate;
          raise an error directing the operator to clear the index.
        - Higher/unknown/corrupt version: raise a clear error, never rebuild.
        """
        if self._conn is None:
            raise RuntimeError("Connection not initialized")

        # Empty DB check: brand new databases have user_version == 0 and no
        # meta table yet. An older index also reads 0 but already has tables.
        current = self._conn.execute("PRAGMA user_version").fetchone()
        current_version = int(current[0]) if current and current[0] is not None else 0

        row = self._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='meta'"
        ).fetchone()

        if current_version == 0 and row is None:
            # Brand new database — initialize version and schema meta.
            self._conn.execute(f"PRAGMA user_version = {self.USER_VERSION}")
            self._conn.commit()
            return

        # DB already exists — verify the version matches.
        if current_version == self.USER_VERSION:
            return

        if current_version < self.USER_VERSION:
            raise RuntimeError(
                f"Library index at {self.db_path} is at user_version "
                f"{current_version}, expected {self.USER_VERSION}. "
                "Older index versions are not migrated; remove "
                f"{self.db_path} and re-index."
            )

        raise RuntimeError(
            f"Library index at {self.db_path} is at user_version "
            f"{current_version}, expected {self.USER_VERSION}. "
            "Unknown or newer index version — refusing to open. Remove "
            f"{self.db_path} if you are sure it is safe to rebuild."
        )

    async def _create_tables(self) -> None:
        """Create tables and indexes if they do not yet exist."""
        if self._conn is None:
            raise RuntimeError("Connection not initialized")
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS library_files (
                root TEXT NOT NULL CHECK (root IN ('downloads', 'persisted')),
                local_path TEXT NOT NULL,
                provider TEXT,
                external_id TEXT,
                file_size INTEGER NOT NULL,
                mtime_ns INTEGER NOT NULL,
                content_hash TEXT,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                last_scan_id INTEGER NOT NULL,
                PRIMARY KEY (root, local_path)
            );

            CREATE INDEX IF NOT EXISTS library_files_attribution
                ON library_files(provider, external_id) WHERE provider IS NOT NULL;
            CREATE INDEX IF NOT EXISTS library_files_hash
                ON library_files(content_hash) WHERE content_hash IS NOT NULL;
            CREATE INDEX IF NOT EXISTS library_files_scan
                ON library_files(last_scan_id);
            """
        )
        self._conn.commit()

    async def close(self) -> None:
        """Close the connection if open."""
        if self._conn:
            self._conn.close()
            self._conn = None

    async def user_version(self) -> int:
        """Return ``PRAGMA user_version``."""
        if self._conn is None:
            raise RuntimeError("Connection not initialized")
        cursor = self._conn.execute("PRAGMA user_version")
        row = cursor.fetchone()
        return int(row[0]) if row and row[0] is not None else 0

    async def root_count(self, root: str) -> int:
        """Return the number of rows for a given root ('downloads' or 'persisted')."""
        if self._conn is None:
            raise RuntimeError("Connection not initialized")
        cursor = self._conn.execute(
            "SELECT COUNT(*) FROM library_files WHERE root = ?", (root,)
        )
        row = cursor.fetchone()
        return int(row[0]) if row else 0

    async def total_count(self) -> int:
        """Return the total number of indexed files across all roots."""
        if self._conn is None:
            raise RuntimeError("Connection not initialized")
        cursor = self._conn.execute("SELECT COUNT(*) FROM library_files")
        row = cursor.fetchone()
        return int(row[0]) if row else 0

    async def get_attribution(
        self, *, root: str, local_path: str
    ) -> tuple[str | None, str | None] | None:
        """Return ``(provider, external_id)`` for a row, or None when absent."""
        if self._conn is None:
            raise RuntimeError("Connection not initialized")
        row = self._conn.execute(
            "SELECT provider, external_id FROM library_files "
            "WHERE root = ? AND local_path = ?",
            (root, local_path),
        ).fetchone()
        if row is None:
            return None
        return str(row[0]) if row[0] is not None else None, (
            str(row[1]) if row[1] is not None else None
        )

    async def last_scan_id(self) -> int | None:
        """Return the last scan id from meta, or None if not set."""
        if self._conn is None:
            raise RuntimeError("Connection not initialized")
        cursor = self._conn.execute("SELECT value FROM meta WHERE key = 'last_scan_id'")
        row = cursor.fetchone()
        return int(row[0]) if row and row[0] is not None else None

    async def upsert_file(
        self,
        *,
        root: str,
        local_path: str,
        file_size: int,
        mtime_ns: int,
        provider: str | None,
        external_id: str | None,
        content_hash: str | None,
        first_seen_at: str,
        last_seen_at: str,
        last_scan_id: int,
    ) -> None:
        """Insert or update a single indexed file row."""
        if self._conn is None:
            raise RuntimeError("Connection not initialized")
        self._conn.execute(
            """
            INSERT INTO library_files (
                root, local_path, provider, external_id, file_size, mtime_ns,
                content_hash, first_seen_at, last_seen_at, last_scan_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(root, local_path) DO UPDATE SET
                provider = excluded.provider,
                external_id = excluded.external_id,
                file_size = excluded.file_size,
                mtime_ns = excluded.mtime_ns,
                content_hash = excluded.content_hash,
                last_seen_at = excluded.last_seen_at,
                last_scan_id = excluded.last_scan_id
            """,
            (
                root,
                local_path,
                provider,
                external_id,
                file_size,
                mtime_ns,
                content_hash,
                first_seen_at,
                last_seen_at,
                last_scan_id,
            ),
        )
        self._conn.commit()
        self._conn.execute(
            "INSERT INTO meta (key, value) VALUES ('last_scan_id', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(last_scan_id),),
        )
        self._conn.commit()

    CHUNK_SIZE = 64 * 1024  # 64 KiB — never read a whole file into memory

    async def cheap_check(
        self,
        *,
        root: str,
        local_path: str,
        file_size: int,
        mtime_ns: int,
    ) -> str | None:
        """Return the stored ``content_hash`` if the cheap check passes.

        Cheap check (ADR-0015): if a row exists for ``(root, local_path)`` whose
        ``file_size`` and ``mtime_ns`` match and whose ``content_hash`` is not
        NULL, the file is unchanged and is not read; the stored hash is
        returned. Returns None when there is no such row, the size/mtime differ,
        or the stored hash is NULL — meaning the file must be hashed (once if
        NULL).
        """
        if self._conn is None:
            raise RuntimeError("Connection not initialized")
        row = self._conn.execute(
            """
            SELECT content_hash FROM library_files
            WHERE root = ? AND local_path = ?
              AND file_size = ? AND mtime_ns = ?
            """,
            (root, local_path, file_size, mtime_ns),
        ).fetchone()
        if row is None:
            return None
        return cast(str | None, row[0])

    async def hash_file(self, path: str | Path) -> str | None:
        """Return the lowercase sha256 hex digest of ``path``.

        Reads the file in fixed-size chunks of ``CHUNK_SIZE`` bytes so the
        whole file is never held in memory. Returns None if the file cannot be
        read (unreadable): no hash is recorded and nothing is aborted, letting
        the caller decide how to treat it.
        """
        try:
            digest = hashlib.sha256()
            with open(path, "rb") as fh:
                for chunk in iter(lambda: fh.read(self.CHUNK_SIZE), b""):
                    digest.update(chunk)
            return digest.hexdigest()
        except OSError:
            return None
