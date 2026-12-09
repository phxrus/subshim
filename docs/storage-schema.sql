-- Subshim Storage Schema
-- Version: 1
-- Applied at startup via the schema_version table

-- Schema version table (for migrations)
CREATE TABLE IF NOT EXISTS schema_version (
    version     INTEGER PRIMARY KEY,
    applied_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

-- Main tracks table (index of downloaded/proxied tracks)
CREATE TABLE IF NOT EXISTS tracks (
    -- Primary key
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,

    -- Provider identification
    provider            TEXT NOT NULL,              -- "yandex", "subsonic_upstream", "local"
    external_id         TEXT NOT NULL,              -- ID in the external system

    -- Local storage
    local_path          TEXT NOT NULL,              -- path relative to downloads_dir
    content_hash        TEXT,                       -- SHA-256 of content (for dedup)
    file_size           INTEGER,                    -- file size in bytes

    -- Track metadata (14 fields plus bookkeeping)
    title               TEXT NOT NULL,
    artist              TEXT NOT NULL,
    album               TEXT,
    album_artist        TEXT,                       -- album artist (differs from artist for VA)
    album_id            TEXT,                       -- external album ID at the provider, no prefix
    artist_id           TEXT,                       -- external artist ID at the provider, no prefix
    duration_seconds    INTEGER,
    track_number        INTEGER,
    disc_number         INTEGER,
    year                INTEGER,
    genre               TEXT,
    artist_genres       TEXT,                       -- JSON array of strings
    isrc                TEXT,
    explicit            INTEGER,                    -- 0/1 (bool)
    cover_url           TEXT,

    -- Quality and source
    downloaded_quality  TEXT NOT NULL,              -- "lossless" | "high" | "medium" | "low" | "unknown"
    bitrate             INTEGER,                    -- bitrate in bit/s (if known)
    codec               TEXT,                       -- "flac" | "mp3" | "aac" | "ogg" | ...

    -- Timestamps
    downloaded_at       TEXT NOT NULL,              -- ISO8601, when downloaded/indexed
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),

    -- Cached track state
    state               TEXT NOT NULL DEFAULT 'tmp',-- 'tmp' | 'ready' | 'error' | ...
    starred             INTEGER NOT NULL DEFAULT 0, -- 0/1 (bool)
    rating              INTEGER NOT NULL DEFAULT 0, -- 0-5 or a similar scale

    -- Uniqueness: one external ID per provider
    UNIQUE (provider, external_id)
);

-- Indexes for common queries
CREATE INDEX IF NOT EXISTS idx_tracks_provider_external
    ON tracks(provider, external_id);

CREATE INDEX IF NOT EXISTS idx_tracks_isrc
    ON tracks(isrc) WHERE isrc IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_tracks_artist
    ON tracks(artist);

CREATE INDEX IF NOT EXISTS idx_tracks_album
    ON tracks(album);

CREATE INDEX IF NOT EXISTS idx_tracks_downloaded_at
    ON tracks(downloaded_at);

CREATE INDEX IF NOT EXISTS idx_tracks_content_hash
    ON tracks(content_hash) WHERE content_hash IS NOT NULL;

-- Albums table (aggregated, to speed up getAlbum / getMusicDirectory)
CREATE TABLE IF NOT EXISTS albums (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    provider            TEXT NOT NULL,
    external_id         TEXT NOT NULL,
    title               TEXT NOT NULL,
    artist              TEXT,                       -- album artist
    year                INTEGER,
    genre               TEXT,
    cover_url           TEXT,
    track_count         INTEGER DEFAULT 0,
    duration_seconds    INTEGER DEFAULT 0,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    UNIQUE (provider, external_id)
);

CREATE INDEX IF NOT EXISTS idx_albums_provider_external
    ON albums(provider, external_id);

CREATE INDEX IF NOT EXISTS idx_albums_artist
    ON albums(artist);

-- Artists table (aggregated)
CREATE TABLE IF NOT EXISTS artists (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    provider            TEXT NOT NULL,
    external_id         TEXT NOT NULL,
    name                TEXT NOT NULL,
    genres              TEXT,                       -- JSON array of strings
    cover_url           TEXT,
    album_count         INTEGER DEFAULT 0,
    track_count         INTEGER DEFAULT 0,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    UNIQUE (provider, external_id)
);

CREATE INDEX IF NOT EXISTS idx_artists_provider_external
    ON artists(provider, external_id);

CREATE INDEX IF NOT EXISTS idx_artists_name
    ON artists(name);

-- Metadata cache (optional, to reduce load on the upstream)
CREATE TABLE IF NOT EXISTS metadata_cache (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    provider            TEXT NOT NULL,
    entity_type         TEXT NOT NULL,              -- "track" | "album" | "artist"
    external_id         TEXT NOT NULL,
    payload             TEXT NOT NULL,              -- JSON with the full data
    expires_at          TEXT NOT NULL,              -- ISO8601
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    UNIQUE (provider, entity_type, external_id)
);

CREATE INDEX IF NOT EXISTS idx_metadata_cache_expires
    ON metadata_cache(expires_at);

-- Cover cache (metadata only; files live on disk in cover_cache_dir)
CREATE TABLE IF NOT EXISTS cover_cache (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    url_hash            TEXT NOT NULL,              -- SHA-256 of the URL
    url                 TEXT NOT NULL,
    local_path          TEXT NOT NULL,              -- path to the file in cover_cache_dir
    content_type        TEXT,                       -- "image/jpeg", "image/png", ...
    file_size           INTEGER,
    width               INTEGER,
    height              INTEGER,
    accessed_at         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    UNIQUE (url_hash)
);

CREATE INDEX IF NOT EXISTS idx_cover_cache_accessed
    ON cover_cache(accessed_at);

-- Playlists (if the provider supports them)
CREATE TABLE IF NOT EXISTS playlists (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    provider            TEXT NOT NULL,
    external_id         TEXT NOT NULL,
    name                TEXT NOT NULL,
    description         TEXT,
    owner               TEXT,
    is_public           INTEGER DEFAULT 0,
    track_count         INTEGER DEFAULT 0,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    UNIQUE (provider, external_id)
);

-- Tracks in playlists
CREATE TABLE IF NOT EXISTS playlist_tracks (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    playlist_id         INTEGER NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
    track_id            INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    position            INTEGER NOT NULL,
    added_at            TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    UNIQUE (playlist_id, track_id)
);

CREATE INDEX IF NOT EXISTS idx_playlist_tracks_playlist
    ON playlist_tracks(playlist_id);

-- Triggers to maintain updated_at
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

-- PRAGMA settings (executed on every connection)
-- PRAGMA journal_mode = WAL;
-- PRAGMA synchronous = NORMAL;
-- PRAGMA busy_timeout = 5000;
-- PRAGMA foreign_keys = ON;
-- PRAGMA temp_store = MEMORY;