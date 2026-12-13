---
modified: 2026-12-06T20:00:00+05:00
---
# Migrating from `.mappings.json` to SQLite

In `octo-fiesta` (the C# version), the download index lived in
`.mappings.json`. Subshim uses SQLite. This document describes the
migration process.

---

## `.mappings.json` format (old)

```json
{
  "version": 1,
  "tracks": [
    {
      "provider": "yandex",
      "externalId": "12345",
      "localPath": "Artist/Album/01 - Track.flac",
      "contentHash": "sha256:...",
      "title": "Track",
      "artist": "Artist",
      "album": "Album",
      "durationSeconds": 180,
      "trackNumber": 1,
      "discNumber": 1,
      "year": 2020,
      "genre": "Electronic",
      "isrc": "ABC123456789",
      "explicit": false,
      "coverUrl": "https://...",
      "downloadedAt": "2025-01-15T10:30:00Z",
      "downloadedQuality": "lossless"
    }
  ]
}
```

---

## CLI migration command

```bash
subshim migrate-mappings --input /data/.mappings.json --db /data/library.db
```

**Options:**
- `--input` / `-i` - path to `.mappings.json` (required)
- `--db` / `-d` - path to the SQLite database (default `/data/library.db`)
- `--dry-run` - only show what will be done (do not write)
- `--force` - overwrite existing records (default: skip)
- `--batch-size` - batch size (default 1000)

There is no `--backup` flag: after migration, `.mappings.json` is not
renamed or deleted automatically. The operator may keep it or delete it
manually after verification.

---

## Migration algorithm

1. **Read and validate the input JSON**: require `version == 1`.
2. **Open SQLite** (create tables if missing - schema from
   `storage-schema.sql`).
3. **For each track in the JSON**:
   - Upsert the record into `tracks`; a present record with `--force`
     overwrites it, otherwise it is skipped.
4. **Commit** the transaction.
5. **Output**: statistics (migrated, skipped, errors).

No file-existence checks are performed on `localPath`, no
`content_hash` is recomputed from the file (`--recompute-hash` is not
implemented), and no `albums`/`artists` aggregate entries are created
(`--force-missing` is not implemented).

---

## Example output

```text
$ subshim migrate-mappings --input /data/.mappings.json --db /data/library.db
Reading /data/.mappings.json...
Version 1, 1247 tracks found
Opening DB /data/library.db...
Migrating...
  Processed 1000/1247...
Migration complete:
  Success: 1247
  Skipped: 0
  Errors: 0
```

---

## Post-migration checks

```bash
# Count tracks in the DB
sqlite3 /data/library.db "SELECT COUNT(*) FROM tracks;"
# Inspect a few records
sqlite3 /data/library.db "SELECT provider, external_id, title, artist FROM tracks LIMIT 5;"
# List indexes
sqlite3 /data/library.db ".indexes"
```

---

## Common problems

|Problem|Solution|
|---|---|
|`UNIQUE constraint failed`|Run with `--force`, or clean up duplicates in the JSON by hand|
|File not found|The migration does not check file existence; paths are stored as-is|

---

## Windows: data_dir fallback

On Windows, `SUBSHIM_DATA_DIR` defaults to `/data/library.db`-style paths only when set explicitly.
When `SUBSHIM_DATA_DIR` is not set at all, Subshim falls back to `%LOCALAPPDATA%/Subshim`
(e.g. `C:\Users\<user>\AppData\Local\Subshim`) so the database, covers, and downloads
land in a user-writable location instead of `/data/`. Startup logs a warning naming both paths.

If you run Subshim on Windows without setting `SUBSHIM_DATA_DIR`, point migrations at
`%LOCALAPPDATA%/Subshim/library.db` instead of `/data/library.db`:

```bash
subshim migrate-mappings --input %LOCALAPPDATA%\Subshim\.mappings.json --db %LOCALAPPDATA%\Subshim\library.db
```
