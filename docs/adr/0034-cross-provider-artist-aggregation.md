# ADR-0034: Cross-provider artist aggregation (1.8.0)

Status: Accepted
Date: 2026-12-28
Deciders: owner (items 177, 178)
Amended: 2026-12-30 (owner-approved fair round-robin aggregation interleaving, item 224)
Amended: 2027-01-02 (owner-approved TTL metadata cache for getArtists/getAlbumArtists, item 344)
Related: docs/adr/0007-provider-selection.md;
docs/adr/0016-provider-contract-semantics.md;
docs/adr/0017-provider-capability-method-map.md;
docs/adr/0021-playlist-sync.md;
docs/adr/0023-subsonic-response-keys-and-artist-albums.md;
docs/adr/0027-subsonic-compatibility-fixes.md;
docs/adr/0033-unified-id-scheme.md.

## Context

`getArtists` and `getAlbumArtists` currently answer from one selected or
default provider only (ADR-0033 section 5). A deployment with several enabled
providers therefore shows only one provider's artist index, while search and
search3 already fan out across search-target providers. Aggregating the two
artist browse endpoints is the 1.8.0 follow-up recorded in ADR-0033.

The design is constrained by the frozen plugin_api v1.0 contract (no
`MusicProvider` ABC method, no new capability, no plugin surface change), the
Subsonic 1.16.1 response surface, and ADR-0021's pull-only playlist sync. The
provider-facing way to read an artist index is already `get_all_artists()`;
there is no per-provider album-artist method and no cross-provider entity
model.

## Decision

### 1. One shared aggregation helper

`getArtists` and `getAlbumArtists` both use one shared service-layer helper.
It selects participants, fans out to `get_all_artists()`, isolates failures,
applies the album-artist filter, dedupes and orders the result. The two
endpoints differ only in the album-artist role filter and the response
envelope.

### 2. Participants

The participant set is:

1. every **enabled and successfully loaded** provider with the existing
   `search_target: true` configuration flag, in configuration (registration)
   order;
2. plus the **default provider always included**, even when its
   `search_target` flag is `false`, in its configuration order position.

When no provider has `search_target: true`, the helper falls back to the
default provider only. If no provider is loaded at all, the existing
no-provider behavior is unchanged. Disabled or load-failed providers are not
registered and are never called.

This reuses the existing `search_target` and default-provider selection. No
new configuration key is introduced.

### 3. Provider calls and failure isolation

- The helper calls the existing `get_all_artists()` method on each
  participant. No new capability gate, ABC method, or plugin method is added;
  in particular `getArtists` / `getAlbumArtists` do not start requiring the
  `LIBRARY_TRACKS` capability (matching the 1.7.0 behavior).
- `NotImplementedError` / `UnsupportedOperation` from a provider is treated as
  an empty artist list, not as a failure.
- Fan-out concurrency follows the existing search fan-out pattern:
  participants are called concurrently, each call is bounded by the existing
  per-provider timeout, and calls go through the existing provider metadata
  path (singleflight, negative cache, and circuit breaker unchanged). No new
  timeout setting or concurrency configuration is added.
- A runtime failure, timeout, or open circuit breaker for one provider is
  skipped with a warning. Results from the remaining providers are returned
  in a normal `status: ok` envelope (partial results are valid results).
- Only when **all** participants fail (runtime failure, timeout, or open
  breaker) does the endpoint return the existing Subsonic error envelope —
  the same failed-envelope provider-unavailable error path used when all
  search providers fail, not an HTTP 500 and not a partial success. No new
  error code is introduced.

### 4. No cross-provider entity merge

Artist entities are not merged across providers. The same artist name on two
providers stays as two separate entries with provider-qualified canonical
ids `<provider>:artist:<external>` (ADR-0033). Deduplication is exact and
limited to identical canonical artist ids, keeping the first occurrence in
participant order. Same-name different-id or same-name different-provider
artists are preserved.

### 5. Per-provider role filter

- `getArtists` keeps all artists returned by each participant.
- `getAlbumArtists` applies the album-artist filter **per provider before
  merge**: keep an artist when its `roles` contains `albumartist`
  case-insensitively. A provider that supplies no `roles` metadata (`roles`
  is `None` or empty) cannot be filtered through plugin_api v1.0 and keeps its
  full artist list; this is the existing 1.7.0 deviation recorded in ADR-0033
  section 5, unchanged.

### 6. Envelopes, formats, and ordering

- Response envelopes keep their existing shape: `getArtists` returns
  `artists` (`lastModified`, `index`) and `getAlbumArtists` returns
  `albumArtists` (`ignoredArticles`, `index`); `ignoredArticles` stays the
  empty string. Artist record fields and the `index` grouping (A-Z plus `#`
  for non-Latin letters and digits) stay unchanged.
- JSON remains the default format; `f=xml` and the `.view` route variants work
  as on the other native browse endpoints.
- Ordering is deterministic: letter first (A-Z, then `#` as today), then
  casefolded artist name, then canonical artist id.
- There is no new response schema, and the existing provider cache, singleflight,
  and circuit breaker behavior stay unchanged. Aggregated results for `getArtists`
  and `getAlbumArtists` are cached in the existing SQLite `metadata_cache` under
  the 2027-01-02 amendment below (fully successful unfiltered requests only;
  TTL-based invalidation; no new config key, plugin, provider, or response
  contract).

### 7. Constraints

- Subsonic API version stays 1.16.1 and the envelope `version` is unchanged.
- plugin_api v1.0 is frozen: no ABC change, no new capability, no new plugin
  method, no frozen-model change.
- ADR-0021 playlist sync stays pull-only; this ADR changes nothing in
  playlist sync.
- No new dependency and no new configuration key.

### 8. Tests (implementation item 178)

Implementation tests cover: shared helper used by both endpoints; participant
selection with `search_target` and default-provider inclusion/order and
fallback; disabled/load-failed providers not called; no `LIBRARY_TRACKS`
requirement; `NotImplementedError` / `UnsupportedOperation` as empty;
per-provider role filtering and the no-roles 1.7.0 deviation; no cross-provider
merge and same-name artists kept separate with canonical ids; duplicate exact
canonical id removed; partial failure returns `status: ok` with warning; all
providers failing returns the existing Subsonic error envelope; deterministic
ordering; JSON, XML, and `.view` envelopes with empty `ignoredArticles`.

## Consequences

- Multi-provider deployments see every search-target provider's artists in
  `getArtists` and `getAlbumArtists`, while the default provider is never
  hidden even when it is not a search target.
- Provider failures degrade gracefully to partial success; a total provider
  outage returns the existing Subsonic error instead of an unexplained empty
  list.
- Artist ids are opaque and provider-qualified, so clients route follow-up
  `getArtist` / cover requests through the existing ADR-0007 / ADR-0033
  provider-prefix rules. Same-name artists across providers appear separately
  until a future cross-provider merge design (out of scope for 1.8.0).
- No new plugin, provider, config key, cache subsystem, or response contract is
  required. Under the 2027-01-02 amendment, the existing SQLite metadata cache
  and `storage.metadata_cache_ttl` are reused for aggregated artist lists.

## Deferred / out of 1.8.0

- Aggregation for `getAlbumList`, `search` / `search3` beyond existing
  behavior, and `getMusicDirectory`.
- Disc covers and non-primary covers.
- Native `getTopTracks`.
- Enrichment consumers (reading `Track.extra["enrichment"]`) and any tag
  writer / Subsonic response enrichment wiring.
- Cross-provider entity merge (collapsing same-name artists across providers).

## Amendment 2026-12-30: Fair round-robin aggregation interleaving

Status: Accepted (owner-approved 2026-12-30; item 224)

Owner decision (2026-12-30): wherever ADR-0034 aggregation truncates a
merged multi-provider per-type list, the merged list is interleaved
round-robin across participants instead of filled in priority order. The
goal is fairness: one provider returning a full quota can no longer crowd
later participants out of `search`/`search2`/`search3` or
`getAlbumList`/`getAlbumList2`. This amendment supersedes the earlier
priority-order truncation for those endpoints; the rest of this ADR is
unchanged.

### Amended rules

- **Interleave rule.** Per type (albums, artists, tracks), take the first
  item from participant 1, the first from participant 2, ..., then the
  second item from participant 1, the second from participant 2, and so on.
  Participant order is the seed order and each participant's internal item
  order is preserved. Truncation to the requested per-type count happens
  after interleaving.
- **Dedupe unchanged.** Exact canonical-id dedupe keeps the first occurrence
  in participant order (the existing rule), so the higher-priority
  participant's duplicate still wins. Track dedupe remains the existing
  ADR-0007 §4 `dedupe_tracks` pass (first occurrence wins); search artists
  and albums are still not deduplicated. Album-list dedupe stays exact
  canonical album ID, first occurrence in participant order wins.
- **Scope.** Applies to `search`/`search2`/`search3` songs, artists and
  albums and to `getAlbumList`/`getAlbumList2` (including `type=random`).
  The shared helper is used by `LibraryService.search`,
  `LibraryService.search_all` and `LibraryService.get_album_list`.
- **Single participant.** With one aggregation participant, results are
  unchanged: the provider's order is preserved, single-participant track
  dedupe is still skipped, and truncation matches the prior behavior.
- **Unchanged paths.** `getArtists`, `getAlbumArtists` and `getIndexes`
  keep their deterministic letter/name/id ordering (no truncation, no
  interleave change). `getMusicDirectory` stays single-provider per
  ADR-0007/ADR-0035. Search `musicFolderId` scope, provider contracts /
  plugin API, and `get_album_list` provider behavior are out of scope for
  this amendment.
- **No new config or contract.** No new config keys, provider methods,
  plugin_api changes or response schema changes.

### Consequences

- Output is deterministic and fair: within the requested quota, each
  participant with results contributes its first items before any
  participant's later items.
- Truncating after interleaving means small quotas share slots across
  participants instead of filling from the highest-priority provider first.
- Pagination across multiple participants remains approximate (ADR-0026),
  and exact for a single participant.

## Amendment 2027-01-02: TTL metadata cache for artist aggregation

Status: Accepted (owner-approved 2027-01-02; item 344)

Owner decision (2027-01-02): revise ADR-0034 to record the accepted TTL
metadata cache for `getArtists` and `getAlbumArtists` aggregation results. This
amendment supersedes the original per-request-only statement in section 6
("Aggregation is per request. There is no new response schema, no new
cross-request artist cache, and the existing provider cache and circuit breaker
stay unchanged.") and the "No new plugin, provider, config, cache, or response
contract is required" sentence in Consequences. The original 1.8.0 aggregation
decision and the 2026-12-30 interleaving amendment remain otherwise unchanged.

### Amended rules

- **Cache location and keys.** Fully successful, unfiltered aggregation results
  for `getArtists` and `getAlbumArtists` are cached in the existing SQLite
  `metadata_cache` table for `storage.metadata_cache_ttl` seconds (default
  3600). The cache keys are `("__aggregate__", "artists", "all")` for
  `getArtists` and `("__aggregate__", "album_artists", "all")` for
  `getAlbumArtists`, so the two envelopes do not collide.
- **Eligibility and failure behavior.** Only responses where every participant
  completed with no provider failures are cached. Partial provider failures
  still return the successful subset in a normal `status: ok` envelope as
  before, but are not cached so the next request retries the providers. When
  all providers fail, the existing failed-envelope behavior (raising
  `ProviderUnavailableError` and returning the existing Subsonic error) is
  unchanged and nothing is written to the cache.
- **Filtered requests.** Requests with `music_folder_ids` are not cached and
  bypass the cache read/write path, so filtered results cannot collide with the
  unfiltered aggregate keys.
- **Payload validation.** Cached payloads are decoded strictly and validated as
  expected artist-index JSON (`list` of objects with `name` and `artists`
  matching the `Artist` model). Malformed, invalid, or wrong-type cached
  payloads are treated as cache misses and refreshed from the providers.
- **TTL and invalidation.** `storage.metadata_cache_ttl` controls both the cache
  lifetime and expiration; a non-positive TTL disables cache reads and writes.
  Invalidation is TTL-based only: artist data comes from provider APIs and
  upstream library changes, and no local mutation endpoint changes artist
  lists, so no additional invalidation hook or config key is added. Upstream
  changes become visible within the TTL window (or after expiry/restart).
- **Preserved behavior.** The existing concurrent `asyncio.gather` fan-out,
  per-provider `call_metadata_timed` singleflight, provider cache, circuit
  breaker, participant selection, per-provider role filtering, canonical-id
  deduplication, deterministic ordering, and JSON/XML response contracts stay
  unchanged. Cold cache misses still fan out concurrently; only repeat requests
  within the TTL skip provider calls.

### Constraints

- No new configuration key, plugin, provider, ABC/capability, dependency, or
  Subsonic response contract is introduced. The existing
  `storage.metadata_cache_ttl` setting and `metadata_cache` table are reused.

### Consequences

- Repeat `getArtists`/`getAlbumArtists` calls and warm restarts within the TTL
  avoid the provider fan-out; the first cold call remains provider-latency
  bound.
- Staleness is bounded by `storage.metadata_cache_ttl` (default one hour); the
  cache does not detect upstream changes before TTL expiry.
