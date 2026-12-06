# 0004 SQLite for the Download Index and Caches

Status: Accepted

Date: 2026-12-06

## Context

Subshim needs to remember what it has already fetched: which track belongs to
which provider ID, where the file is on disk, when it was downloaded and in
what quality. It also needs small caches for metadata and cover art. In the
C# predecessor (`octo-fiesta`) this lived in `.mappings.json`, which does not
survive concurrent writes and has no query ability.

The deployment target is a single container on a VPS or NAS (ADR-0006), so a
separate database server is unwanted.

## Decision

Use **SQLite** in WAL mode as the single storage backend, at
`<data_dir>/library.db`, with the schema in `docs/storage-schema.sql` and
migrations tracked in a `schema_version` table applied at startup.

Reasons:

- Transactions: a half-written mapping cannot corrupt the index.
- Indexes allow lookup by provider/external ID, ISRC, artist, album and date
  without loading everything into memory.
- Zero operations: one file, backup is a file copy, no server process.
- WAL with `synchronous=NORMAL` and `busy_timeout=5000` allows concurrent
  readers while a stream is being served.
- The `TrackIndex` ABC (ADR-0002 boundary) keeps the rest of the code free of
  SQL, so a different backend stays possible.

## Consequences

- One instance owns one database file; sharing a `data_dir` between instances
  is out of scope.
- Any schema change goes through `docs/storage-schema.sql` plus a versioned
  migration, never an ad-hoc `ALTER` in code.
- Audio files stay on the filesystem: the database stores paths and hashes,
  never blobs. Cover art follows the same rule (file plus a cache row).
- `.mappings.json` is imported once by `subshim migrate-mappings`
  (`docs/migration.md`), not read at runtime.
