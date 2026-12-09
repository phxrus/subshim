-- Subshim Storage Schema
-- Версия: 1
-- Применяется при старте через schema_version таблицу

-- Таблица версий схемы (для миграций)
CREATE TABLE IF NOT EXISTS schema_version (
    version     INTEGER PRIMARY KEY,
    applied_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

-- Основная таблица треков (индекс скачанного/проксированного)
CREATE TABLE IF NOT EXISTS tracks (
    -- Первичный ключ
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,

    -- Идентификация провайдера
    provider            TEXT NOT NULL,              -- "yandex", "subsonic_upstream", "local"
    external_id         TEXT NOT NULL,              -- ID во внешней системе

    -- Локальное хранение
    local_path          TEXT NOT NULL,              -- относительный путь от downloads_dir
    content_hash        TEXT,                       -- SHA-256 контента (для дедупа)
    file_size           INTEGER,                    -- размер файла в байтах

    -- Метаданные трека (14 полей + служебные)
    title               TEXT NOT NULL,
    artist              TEXT NOT NULL,
    album               TEXT,
    album_artist        TEXT,                       -- album artist (отличается от artist для VA)
    album_id            TEXT,                       -- external ID альбома у провайдера, без префикса
    artist_id           TEXT,                       -- external ID артиста у провайдера, без префикса
    duration_seconds    INTEGER,
    track_number        INTEGER,
    disc_number         INTEGER,
    year                INTEGER,
    genre               TEXT,
    artist_genres       TEXT,                       -- JSON array строк
    isrc                TEXT,
    explicit            INTEGER,                    -- 0/1 (bool)
    cover_url           TEXT,

    -- Качество и источник
    downloaded_quality  TEXT NOT NULL,              -- "lossless" | "high" | "medium" | "low" | "unknown"
    bitrate             INTEGER,                    -- битрейт в бит/с (если известен)
    codec               TEXT,                       -- "flac" | "mp3" | "aac" | "ogg" | ...

    -- Временные метки
    downloaded_at       TEXT NOT NULL,              -- ISO8601 когда скачан/проиндексирован
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),

    -- Кэш состояния трека
    state               TEXT NOT NULL DEFAULT 'tmp',-- 'tmp' | 'ready' | 'error' | ...
    starred             INTEGER NOT NULL DEFAULT 0, -- 0/1 (bool)
    rating              INTEGER NOT NULL DEFAULT 0, -- 0-5 или аналогичная шкала

    -- Уникальность: один внешний ID на провайдера
    UNIQUE (provider, external_id)
);

-- Индексы для частых запросов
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

-- Таблица альбомов (агрегированная, для ускорения getAlbum / getMusicDirectory)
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

-- Таблица исполнителей (агрегированная)
CREATE TABLE IF NOT EXISTS artists (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    provider            TEXT NOT NULL,
    external_id         TEXT NOT NULL,
    name                TEXT NOT NULL,
    genres              TEXT,                       -- JSON array строк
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

-- Кэш метаданных (опционально, для снижения нагрузки на upstream)
CREATE TABLE IF NOT EXISTS metadata_cache (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    provider            TEXT NOT NULL,
    entity_type         TEXT NOT NULL,              -- "track" | "album" | "artist"
    external_id         TEXT NOT NULL,
    payload             TEXT NOT NULL,              -- JSON с полными данными
    expires_at          TEXT NOT NULL,              -- ISO8601
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    UNIQUE (provider, entity_type, external_id)
);

CREATE INDEX IF NOT EXISTS idx_metadata_cache_expires
    ON metadata_cache(expires_at);

-- Кэш обложек (метаданные, файлы лежат на диске в cover_cache_dir)
CREATE TABLE IF NOT EXISTS cover_cache (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    url_hash            TEXT NOT NULL,              -- SHA-256 от URL
    url                 TEXT NOT NULL,
    local_path          TEXT NOT NULL,              -- путь к файлу в cover_cache_dir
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

-- Плейлисты (если провайдер поддерживает)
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

-- Треки в плейлистах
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

-- Триггер для обновления updated_at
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

-- Настройки PRAGMA (выполняются при каждом подключении)
-- PRAGMA journal_mode = WAL;
-- PRAGMA synchronous = NORMAL;
-- PRAGMA busy_timeout = 5000;
-- PRAGMA foreign_keys = ON;
-- PRAGMA temp_store = MEMORY;