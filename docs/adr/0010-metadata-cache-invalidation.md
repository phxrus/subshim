# 0010 Metadata Cache Invalidation — TTL + Content Hash

Status: Accepted

Date: 2026-12-10

## Context

The MusicBrainz-enricher (эпик 2.5) caches enriched metadata so that repeated
lookups for the same track/provider/entity are cheap. The
`metadata_cache` table and `cache_get`/`cache_set` methods already exist in
`src/subshim/storage/sqlite.py` (table at line 124, TTL config
`metadata_cache_ttl: int = 3600` in `src/subshim/core/config.py:52`).

The problem: TTL-only invalidation means up to one hour of stale data if a
provider changes a track after it was cached. `LibraryService.search` does not
use the cache layer yet, but when it does, stale results would be returned
until TTL expires.

## Decision

Invalidation happens under two conditions, both of which must hold for a cache
hit:

1. **TTL not expired** — `expires_at > datetime('now')` (existing behaviour).
2. **Payload hash unchanged** — a `content_hash` column is added to
   `metadata_cache`. It stores `sha256` of the canonical JSON payload that was
   cached. On read, the cache layer recomputes the hash from the current
   provider payload and compares it with the stored hash. On mismatch → cache
   miss + entry is refreshed.

### Schema change

A new column `content_hash TEXT NOT NULL DEFAULT ''` is added to
`metadata_cache` via a schema migration (`schema_version` bumped by 1). Existing
rows get `content_hash = ''`, which forces a cache miss on first read after
migration and repopulates with a hash.

### Where the layer lives

The cache layer lives in `src/subshim/storage/sqlite.py` (the `SQLiteTrackIndex`
class). `cache_get` and `cache_set` are extended to accept and verify
`content_hash`. Services (`src/subshim/services/`) call the storage layer;
they do not compute hashes themselves.

### config.py changes

No new config keys are strictly required — `metadata_cache_ttl` already exists.
If operators need to disable hash-based invalidation, a future config flag can
be added; this ADR does not introduce one.

## Consequences

- **Pros**: Provider-side changes are detected within one cache read, not up to
  an hour later. Stale enriched metadata cannot be served after a provider
  update.
- **Cost**: One `sha256` computation per cached read (negligible vs. a network
  call to the provider).
- **Provider unavailable**: if the provider cannot be reached to recompute the
  hash, the cache entry is served as-is (stale but available) rather than
  returning emptiness. Degraded mode keeps the system responsive.
- **Migration**: `schema_version` bump required; existing rows are backfilled
  lazily on first access.

## Verification

```bash
uv run pytest tests/test_storage.py -q -o addopts='' -k cache
```
exercises `cache_get`/`cache_set` with `content_hash` mismatch → cache miss.
