# 0021 Playlist Sync

Status: Accepted

Date: 2026-12-20

## Context

Milestone 0.5.0, epic 4.1 ("Playlist Sync: config, diff, m3u8, auto_update")
connects a provider playlist to a local extended-M3U8 file that media players
can open. A provider such as Yandex exposes playlists read-only, and the local
library only holds the tracks that have actually been downloaded.

Two decisions from earlier work constrain the design:

- The `TrackIndex` (ADR-0004) records downloaded/persisted tracks, not remote
  playlists. It stores each track's `local_path` relative to the downloads or
  persisted library root.
- `library.db` still carries the `playlists` and `playlist_tracks` tables from
  the initial schema. No code has written to them since 0.1. `playlist_tracks`
  has `track_id INTEGER NOT NULL REFERENCES tracks(id)` and
  `UNIQUE (playlist_id, track_id)`: a remote playlist entry that is not in the
  local library cannot be stored at all, and a playlist that repeats a track
  is forbidden.

The foundation round must define the storage/state model and the diff core
without adding configuration, a CLI command or the background update loop.

## Decision

### Direction and scope

Playlist sync is **pull-only**. A sync job takes a provider, a playlist id and
an output `.m3u8` path. It fetches the playlist from the provider, resolves
each entry to a local file via the `TrackIndex`, and writes the M3U8 file.

- No write-back to the provider: Yandex playlists are read-only.
- No downloading of missing tracks: entries without a local file are reported
  as `missing_local` and are not rendered.
- `StreamService` is not touched.
- No new dependencies are introduced.

### Dead playlist tables are dropped, not revived

The `playlists` and `playlist_tracks` tables are removed from the schema and
dropped by migration `_migration_005_drop_playlist_tables`:

- `playlist_tracks.track_id` has `REFERENCES tracks(id)`, so a remote playlist
  entry that is not in the local library cannot be stored.
- `UNIQUE (playlist_id, track_id)` forbids a playlist that repeats a track.
- The tables were never written by any code since 0.1.

A fresh database no longer creates them, an existing database drops both
tables and their index in migration 5, and the migration is idempotent when
the tables are already absent. `docs/storage-schema.sql` is updated and
`schema_version` advances to 5.

### The M3U8 file is the state

Sync state has no database table and no JSON snapshot. The previous sync is
the current content of the output `.m3u8`:

- The service renders the freshly computed entry list and parses the existing
  file into path lines (`parse_m3u8`).
- A missing file means previous sync = empty, so every rendered entry is
  "added".
- The diff compares the new entries with those path lines: `added`, `removed`,
  `moved` (relative order changed), `unchanged_count`, and `missing_local`
  (entries excluded from the file).
- The output is rewritten atomically: a temporary file in the same directory
  followed by `os.replace`, creating parent directories as needed.
- A sync whose rendered content equals the existing file reports
  `changed=False` and writes nothing.

### Modules and contracts

- `src/subshim/adapters/m3u8.py`: `render_m3u8(entries, base_dir=None)`,
  `parse_m3u8(text)`, `path_line(local_path, base_dir=None)` and
  `write_m3u8_atomic(path, text)`. Extended M3U8: `#EXTM3U` first, then
  `#EXTINF:<duration_seconds or -1>,<artist> - <title>` and a POSIX path line
  relative to the M3U8 file's parent directory (file name only when relative
  computation is impossible); newlines in artist/title are replaced with a
  space; entries without a local path are skipped.
- `src/subshim/services/playlist_sync.py`: frozen dataclasses
  `PlaylistSyncJob`, `SyncEntry`, `PlaylistDiff`, `SyncResult`; module-level
  async functions `compute_playlist_sync` and `sync_playlist`; structlog
  logger `playlist_sync`; explicit dependencies (provider registry, track
  index, optional library roots) injected by the caller. No `get_settings()`
  in this module. Provider and playlist errors raise `PlaylistSyncError`
  (`RuntimeError` subclass).
- The track index lookup is `TrackIndex.get(provider, external_id)`. The
  caller injects the downloads/persisted roots; the persisted root is
  preferred, matching the stream resolver and ADR-0015. Without roots the
  index `local_path` is used as-is.

### Round 2 (deferred)

The remaining 4.1 work is deferred to a follow-up so it can be reviewed
together with the configuration documentation:

- configuration section `playlist_sync`;
- CLI command for playlist sync (dry run and apply);
- `auto_update` background loop in the FastAPI lifespan.

## Consequences

- Sync state is inspectable and portable: players read the M3U8 directly, and
  deleting the file resets the next diff to "all added".
- Playlist entries that repeat a track work because the M3U8 lists path lines
  and no unique constraint applies.
- Entries without a downloaded local file are reported but never written; a
  later download makes them appear as added on the next sync.
- `library.db` loses two unused tables; no data that the application used is
  affected. Other tables and their rows are preserved by migration 5.
- Round 2 can add config/CLI/auto-update without changing the core service
  contract.

## Alternatives considered

- **Revive the `playlists` / `playlist_tracks` tables** — rejected. The
  `track_id` foreign key can only reference tracks already in the local
  library, so remote entries that are not downloaded cannot be stored;
  `UNIQUE (playlist_id, track_id)` rejects playlists that repeat a track;
  and no code has written these tables since 0.1.
- **Keep a JSON snapshot as sync state** — rejected. The M3U8 file is both the
  product and the state; a second snapshot can drift from the file players
  actually read.
- **Download missing tracks during sync** — rejected as out of scope for 4.1.
  Sync only reports `missing_local` and leaves downloading to the existing
  download flow.
