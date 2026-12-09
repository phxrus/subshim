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
# Inside the container
subshim migrate-mappings --input /data/.mappings.json --db /data/library.db
# Or via docker
docker run --rm -v "$PWD/data:/data" ghcr.io/<owner>/subshim:latest \
  migrate-mappings --input /data/.mappings.json --db /data/library.db
```

**Options:**
- `--input` - path to `.mappings.json` (required)
- `--db` - path to SQLite DB (default `/data/library.db`)
- `--dry-run` - show what would happen without writing
- `--force` - overwrite existing records (default: skip)
- `--batch-size` - batch size (default 1000)

---

## Migration algorithm

1. **Validate the input JSON**: check the schema and version.
2. **Open SQLite** (create tables if missing - schema from  
    `storage-schema.sql`).
3. **For each track in the JSON**:
    - Check that the file exists at `localPath` (relative to  
        `downloads_dir`).
    - If the file is missing - warning, skip (or `--force-missing`).
    - Compute the file's `content_hash` (SHA-256) if it is missing or  
        `--recompute-hash` is set.
    - Check `(provider, external_id)` uniqueness in the DB.
        - Present with `--force` - update.
        - Present without `--force` - warning, skip.
    - Insert or update the record in `tracks`.
    - If `album`/`artist` are present - update or create entries in  
        `albums`/`artists` (aggregates).
4. **Commit** the transaction.
5. **Output**: statistics (migrated, skipped, errors).

---

## Example output

```text
$ subshim migrate-mappings --input /data/.mappings.json --db /data/library.db
Reading /data/.mappings.json...
Version 1, 1247 tracks found
Opening DB /data/library.db...
Checking files...
   1240 files found
   7 files not found (skipped)
Migrating...
   1240 records inserted into tracks
   89 albums created in albums
   234 artists created in artists
Elapsed: 2.3 sec
Migration completed successfully
```

---

## Backward compatibility

After migration, `.mappings.json` is **not** deleted automatically. The  
operator may:
- Keep it as a backup.
- Delete it manually after verification.
- Use the `--backup` flag to have it automatically renamed to  
    `.mappings.json.bak`.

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
|File not found|Check `downloads_dir`; paths in the JSON are relative to it|
|Wrong `content_hash`|Run with `--recompute-hash`|
|JSON encoding error|Make sure the file is UTF-8|

---

## Automation in Docker

You can add auto-migration on first start to `entrypoint.sh`:

```bash
#!/bin/bash
set -e
DB_PATH="/data/library.db"
MAPPINGS_PATH="/data/.mappings.json"
if [ ! -f "$DB_PATH" ] && [ -f "$MAPPINGS_PATH" ]; then
    echo "Found .mappings.json, running migration..."
    subshim migrate-mappings --input "$MAPPINGS_PATH" --db "$DB_PATH"
    mv "$MAPPINGS_PATH" "$MAPPINGS_PATH.migrated"
    echo "Migration complete, old file renamed"
fi
exec "$@"
```

On the first start of a new container, migration then happens  
transparently.