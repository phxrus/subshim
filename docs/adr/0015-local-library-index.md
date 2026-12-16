# 0015 Local Library Index in SQLite

Status: Accepted

Date: 2026-12-16

## Context

3.1 classifies every file in the library as missing, untracked or modified.
`library.db` (ADR-0004) records what was fetched and where it should be, but
not what the filesystem looks like now: its size, mtime and bytes. Reading and
hashing the whole library on every scan is the cost the index exists to avoid.

The download index is the durable record; the library roots are the two
directories it uses (`download.downloads_dir`, and `download.persisted_dir`
after promotion). The new index is a cache of observations with its own
lifecycle: it may be deleted and rebuilt, and it must never be able to lose a
mapping. 3.1.3 defines `content_hash` as sha256 over the streamed bytes;
3.1.5's `--fix` must never touch the library; 3.4.1 exports a versioned record
that must agree with this one.

## Decision

A separate SQLite database, `<data_dir>/library-index.db`, disposable and
rebuilt from the filesystem plus `library.db`.

This is not the `TrackIndex` ABC of architecture §4.4: that interface is the
durable mapping store, and this cache implements no service-layer interface.
Only the `library` CLI opens it; the server never does. ADR-0004's one-file
rule covers the durable store, and a second file is justified because this one
must be deletable without touching a mapping.

The tables:

```sql
PRAGMA user_version = 1;

CREATE TABLE meta (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);
-- 'root.downloads' / 'root.persisted': absolute paths, diagnostics only
-- 'last_scan_id', 'last_scan_at'

CREATE TABLE library_files (
    root          TEXT NOT NULL CHECK (root IN ('downloads', 'persisted')),
    local_path    TEXT NOT NULL,       -- relative to that root, POSIX separators
    provider      TEXT,                -- NULL until attributed
    external_id   TEXT,                -- NULL until attributed
    file_size     INTEGER NOT NULL,
    mtime_ns      INTEGER NOT NULL,
    content_hash  TEXT,                -- lowercase sha256 hex, NULL until hashed
    first_seen_at TEXT NOT NULL,       -- ISO8601 UTC
    last_seen_at  TEXT NOT NULL,
    last_scan_id  INTEGER NOT NULL,
    PRIMARY KEY (root, local_path)
);

CREATE INDEX library_files_attribution
    ON library_files(provider, external_id) WHERE provider IS NOT NULL;
CREATE INDEX library_files_hash
    ON library_files(content_hash) WHERE content_hash IS NOT NULL;
CREATE INDEX library_files_scan ON library_files(last_scan_id);
```

`file_size` and `mtime_ns` make the common case one stat instead of one read;
`mtime_ns` rather than seconds because a one-second edit is real.
`content_hash` is the authority when the cheap pair moves, and the content key
3.3 will use. `provider` and `external_id` are attribution copied from
`library.db`, not identity.

The index stores observations only. The expected set stays in `library.db`;
3.1.4 computes missing (expected, not observed), untracked (observed, not
expected) and modified (both, and the observation disagrees) as a set
difference over `local_path`. Presence is any current observation of that
path, preferring `persisted_dir` over `downloads_dir` as the resolver does, so
a promotion is a change of root, not a missing/untracked pair. Storing the
expectations here would duplicate the download index and let the two drift.

Classification inputs: if `file_size` and `mtime_ns` match the row, the file is
unchanged and is not read; if either differs, the scan hashes the file and
compares `content_hash` — equal means a touch or a copy (update the pair, not
modified), different means modified. A NULL hash is hashed once before the
comparison.

### Identity

- **A row is identified by `(root, local_path)`.** That pair is what a walk can
  establish without a provider.
- **A track is attributed by `(provider, external_id)`**, copied from the
  `library.db` row that claims the same `local_path` at scan time. The pair is
  indexed, not unique: the download index owns uniqueness, and a duplicate
  file may carry the same attribution.
- **Bytes are identified by `content_hash`**, which is not unique and is what
  3.3 dedupes on.

What that survives:

- **Rescans:** a row is updated in place. A file moved inside a root is missing
  at the old path and untracked at the new one; the index does not guess
  renames, because a rename and a delete-plus-add are indistinguishable from
  the filesystem and guessing wrong hides a deletion. `content_hash` lets 3.3
  or a restore match the two; 3.1 reports them.
- **Provider swaps:** the path does not change and the attribution is refreshed
  from `library.db`; nothing is re-keyed. A swap that also changes the path is
  a move and is reported as one.
- **A provider changing its id scheme** — the Yandex example: ids are opaque
  strings owned by the provider, not local paths. `library.db` is the authority
  for them and this index never translates an id. When Yandex 0.2.0 changes
  ids, `library.db` gets new `(provider, external_id)` rows for the same files
  and the next scan copies the new attribution by `local_path`; no file becomes
  missing, untracked or modified because of an id change. If the change also
  moves the file, the path rule above applies.
- **A rebuild:** every field is re-derivable from the filesystem and
  `library.db`, so nothing is carried across by hand.

### Rebuild

A rebuild is deleting the file and scanning; `subshim library index rebuild`
(3.1.2) does exactly that. It is required, not a migration, when the schema
change is not additive (a key, type or CHECK changes, or the table must be
rewritten), when `user_version` is newer than the binary, or when the file is
corrupt or is not this format. A migration is allowed only for additive
changes — a new nullable column, table or index — applied in one transaction
on open.

The user loses `first_seen_at`/`last_seen_at` history and the hash cache (one
full read of the library to recompute). The missing list survives: it is
re-derived from `library.db` on the next scan. The download index and the
audio files are untouched. A rebuild costs one full hash of the library, so it
is the documented escape hatch, not a routine scan.

### Placement and concurrency

`<data_dir>/library-index.db`, next to `library.db` and outside both library
roots. The roots may be read-only or network mounts; the walk must not observe
its own file; a disposable cache must not sit on the volume it describes; and
`data_dir` is the writable mount ADR-0004 already names. Rows are relative to
their root, so the absolute paths are diagnostics in `meta`, not keys.

`journal_mode=WAL`, `synchronous=NORMAL`, `busy_timeout=5000`, matching
ADR-0004. The scan commits in batches (about 1000 rows) and holds no
transaction while it stats or hashes. SQLite allows one writer: a second scan
waits up to five seconds, then exits with a clear "index busy" message, and
the rows the first scan committed remain valid observations. Readers
(`library index status`) see the last committed snapshot.

If the file is deleted, it is created empty on the next open and `status`
reports "no index yet". If it is corrupt, it is renamed to
`library-index.db.corrupt-<timestamp>`, recreated empty, and the command logs a
warning and continues. Neither is fatal: no durable data lives here.

### Versioning and the 3.4 export

`PRAGMA user_version` is the schema integer: absent or 0 creates the schema, a
lower value migrates forward, a higher value rebuilds (an older binary never
migrates a newer cache down). It is preferred over a `schema_version` table
because a disposable cache has no migration history worth auditing, and the
integer is set in the same transaction as the DDL, so it cannot drift. The
download index keeps `schema_version` (ADR-0004).

3.4 adds a jsonl export with a documented schema and a version. The names and
meanings of the shared fields are fixed here and are what that schema must
use: `provider`, `external_id`, `local_path`, `file_size`, `content_hash`. The
index-only fields (`root`, `mtime_ns`, `first_seen_at`, `last_seen_at`,
`last_scan_id`) are not part of the track record: if 3.4 exports this cache,
they are omitted or marked index-only, and its version covers the difference.
A change to a shared field bumps the export's documented version and this
`user_version`; a change to an index-only field bumps only `user_version`.
3.4.1 owns the documentation; this ADR fixes the field set it must document,
so the two stores cannot disagree about what a track record is.

### What this ADR refuses

- **No writes to the library.** The index layer never renames, deletes, moves
  or tags a file. `--fix` rewrites index rows, never the library.
- **No provider calls.** No search, get, stream or metadata call; a remote
  provider's ids arrive through `library.db`, never through the index.
- **No metadata as truth.** The index has no title, artist or tag columns and
  never reads tags to decide what a track is. The provider and `library.db`
  remain the source of truth.
- **No dedupe, upgrade or trash decisions.** 3.3 and 3.2 own those; the index
  only records `content_hash`.
- **No request path.** The server never opens this database; only the
  `library` CLI does, so the index cannot slow a stream or fail a request.
- **No second library.** One index per instance for the two configured roots;
  a second library, or a remote index, is a new ADR.
- **Not a metadata scanner.** It observes files; it does not discover metadata.

## Consequences

- `<data_dir>` gains one disposable file; backups keep covering `library.db`
  only.
- 3.1.2 implements the store and `library index status`; 3.1.3 fixes the hash
  and the size/mtime rules; 3.1.4 classifies; 3.1.5's `--fix` stays index-only.
- 3.4.1 documents the shared record; the two version numbers move together for
  shared fields.
- A provider swap or an id-scheme change costs one scan's attribution refresh,
  not a rebuild.
- A scan costs one stat per file plus a hash for new or changed files; a
  rebuild costs one full hash of the library.
