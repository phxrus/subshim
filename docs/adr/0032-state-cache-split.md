# ADR-0032: State/cache split (`/data` state, `/cache` media)

Status: Accepted
Date: 2026-12-27
Deciders: owner (item 162)
Related: docs/adr/0004-sqlite-storage.md; docs/adr/0015-local-library-index.md

## Context

Milestone 1.5.0 moved downloaded media under `/data` (`/data/downloads` and
`/data/downloads-persisted`), tying disposable media to the state volume that
contains `library.db`. Backups and volume sizing became coupled: state needs
reliable backups, while media cache can be deleted and re-downloaded. The
default persisted directory name (`downloads-persisted`) also drifted from the
other download defaults.

The owner asked for a clear state/cache layout: `/data` keeps state only and
is backed up, `/cache` holds disposable media and is safe to delete.
`tracks.local_path` must stay relative so metadata survives deleting `/cache`,
and missing local files must not corrupt the library or return HTTP 500.

## Decision

1. **Volumes** — `/data` holds state (`library.db`/WAL/SHM and covers);
   `/cache` holds media: `/cache/downloads` (TTL-swept temp cache) and
   `/cache/persisted` (promoted tracks, never swept by the TTL sweeper).
2. **Configuration** — add top-level `cache_dir` (env `SUBSHIM_CACHE_DIR`);
   `download.downloads_dir` and `download.persisted_dir` default to
   `{cache_dir}/downloads` and `{cache_dir}/persisted` (the old
   `downloads-persisted` default is renamed `persisted`). Explicit
   `cache_dir`, `downloads_dir`, and `persisted_dir` values in YAML or env win.
3. **Resolution and compatibility** — effective `cache_dir` is explicit
   `cache_dir` when set; otherwise `/cache` when it exists and is writable;
   otherwise the effective data directory. This keeps deployments that set
   only `SUBSHIM_DATA_DIR=/data` working when `/cache` is absent. On Windows
   the existing `%LOCALAPPDATA%/Subshim` data fallback also receives media when
   `/cache` is absent.
4. **State independence** — `tracks.local_path` stays relative to the
   configured downloads/persisted roots (never absolute, never joined with
   `data_dir`). Deleting `/cache` leaves metadata intact.
5. **Missing local file semantics** — when the cache-hit path finds that the
   indexed local file is missing, the stream request returns HTTP 404 with
   Subsonic error code 70 (`Local file not found`). With
   `download.enabled=true`, a background re-download is scheduled so a later
   request is served from the restored file.
6. **Preflight** — startup creates effective download/persisted directories
   and checks writable directories, reporting the path, uid 1000 hint, and
   errno. `download.min_free_bytes` is checked on each writable runtime
   directory's filesystem; read-only `SUBSHIM_PLUGINS_DIR` is excluded.
   `config validate` reports invalid/read-only explicitly configured paths by
   key and never creates directories.
7. **Image and docs** — the image creates `/data` and `/cache/{downloads,
   persisted}`; `docker/config.default.yaml`, `docker-compose.yml`, examples,
   Makefile, CI smoke mounts, README, and docs use the split layout and state
   that `/data` must be backed up while `/cache` is disposable.

## Consequences

- Operators can back up only `/data` and safely delete `/cache`; promoted files
  stay under `/cache/persisted` and can be backed up separately if desired.
- Existing `/data/downloads` deployments keep working without `/cache`, and can
  migrate mounts or set explicit download directory overrides; moving files
  does not rewrite SQLite paths, so re-scan after moving.
- Missing media after cache deletion yields 404 code 70 instead of a 500 and
  recovers via background download when downloads are enabled.
- No new dependencies; plugin API and unrelated storage behavior are unchanged.
