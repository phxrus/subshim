# ADR-0038: Library quality upgrade on playback and in batches (1.15.0)

Status: Proposed
Date: 2026-12-31
Deciders: owner (items 369, 370, 372)
Related: docs/adr/0007-provider-selection.md;
docs/adr/0016-provider-contract-semantics.md;
docs/adr/0020-lossless-quality-request.md;
docs/adr/0025-enricher-plugin-type.md;
docs/adr/0032-state-cache-split.md;
docs/adr/0033-unified-id-scheme.md;
docs/adr/0034-cross-provider-artist-aggregation.md;
docs/adr/0036-provider-identifiers-in-search3.md;
docs/adr/0037-access-log.md; docs/library.md; docs/configuration.md;
docs/storage-schema.sql; docs/roadmap.md (milestone 1.15.0).

## Context

Milestone 1.15.0 adds a "smart" library quality upgrade (items 369 and 370).
The existing `subshim library upgrade` command is manual, has no memory of
when a track was checked, and finds a better copy by a free-text
`artist + title` search. It does not use provider identifiers and it scans
`library-index.db` (the disposable local index) rather than the server's
state database.

Downloaded tracks are stored with the facts of the file that was actually
written: `tracks.bitrate` and `tracks.codec` come from `read_audio_info`
after tagging (falling back to the provider's values), while
`tracks.downloaded_quality` records the *requested* generic `Quality`
enum (`low|medium|high|lossless|unknown`). The one common quality
comparison is `src/subshim/core/quality.py`: `quality_rank(name)` orders
named provider qualities with lossless above all lossy, and
`TrackQuality(bitrate, codec).rank()` orders reported audio descriptors
with the same lossless-first rule. `is_upgrade_candidate()`,
`library.min_quality` validation and the current `library upgrade` command
all use it.

Two pre-existing facts matter for this ADR and are not silently changed:

- The generic `Quality` enum values `high`, `medium`, `low` and `unknown`
  are not names in `QUALITY_NAMES` (`MP3_320`, `AAC_192`, `FLAC`,
  `LOSSLESS`, ...). `TrackQuality.from_quality_name()` therefore turns
  `downloaded_quality="high"` into an unreported descriptor, while
  `downloaded_quality="lossless"` happens to work because `quality_rank`
  uppercases its input. The current `library upgrade` command reads only
  `downloaded_quality`, not the stored `bitrate`/`codec`.
- The matching/dedupe rule "title + artist + album + duration bucket" is
  ADR-0007 section 4 (implemented in `src/subshim/services/dedupe.py`).
  ADR-0034 section 4 is the separate rule that providers are never merged
  into one cross-provider entity. The 1.15.0 fallback uses ADR-0007's
  normalization style for title/artist and explicitly keeps ADR-0034
  section 4: no cross-provider merge.

Owner decisions already made (items 372, 2026-12-31):

- Exact matching uses provider-sourced ISRC and MusicBrainz recording ID.
  ADR-0036 (PR #540, implementation PR #541) exposes
  `subsonic.expose_provider_identifiers` (default `true`) for search3;
  providers map ISRC/MBID where available (yandex 0.6.6 ISRC, kion 0.2.3,
  zvuk 0.3.1).
- Title + artist + duration fallback is allowed only in 1.15.0, only with
  the guards in this ADR, only when the match mode permits it, and never as
  a fuzzy match. Mode values are `exact` (default) and `exact+fallback`.
  Both exact and fallback identities are recorded in state.
- `subshim-doctor` v1 (1.16.0) remains exact-only and is a separate
  repository/product. MusicBrainz enrichment stays optional; the quality
  upgrade must not require or trigger it.
- No fuzzy/remix upgrade: by default a remix with a different ISRC/MBID is
  not upgraded.
- Item 370 follows in 1.15.0: a periodic batch library quality re-check
  reusing the same DB fields and logic (`quality_checked_at`,
  `best_quality`, `best_provider`, TTL 30 days). Its schedule mechanism is
  decided here.

The change must preserve the frozen plugin_api v1.0 contract (no
`MusicProvider` ABC change, no new provider capability, no plugin-facing
surface change), must not change Subsonic responses, and must not make
playback depend on quality-upgrade work. Item 344 established the
precedent that heavy synchronous work does not belong on the playback
path.

## Decision

### 1. Trigger, scope, and playback latency

The feature is opt-in: `library.quality_upgrade.enabled` defaults to
`false`. When it is `false`, no quality check runs, no provider is queried
for quality and no quality-upgrade state is written.

Scope is cached, locally present tracks: rows in the main state database
(`/data/library.db`, `tracks` table) that have a local file in
`downloads` or `persisted`. Tracks that are only proxied and have no local
file are not checked; their normal download path may create the local file
and trigger a later check.

Triggers, when the master switch is enabled:

1. **Playback (`/stream` and `/stream.view`)**: after the stream handle is
   opened and the response is ready to be returned, schedule a background
   quality-check task for the track. Never await the search or download in
   the request handler.
2. **Download (`/download`)**: same rule, after the response/handle is
   established; if the request causes a new local file to be written by
   the background download task, schedule the check after that download
   completes and the row is indexed.
3. **Batch (item 370)**: periodic or manual CLI runs use the same shared
   service and DB path (section 7).

Decision on latency: **asynchronous/background only**. There is no
bounded synchronous search on the playback or download response path, not
even a short one. The check uses the existing fire-and-forget task pattern
used for enrichment and lyrics: a tracked `asyncio` task with a done
callback, named per track so it can be logged and deduplicated, and
wrapped so every failure is logged without propagating to the request.
The response bytes and Subsonic headers do not wait for the check.

`library.quality_upgrade.on_playback` (proposed default `true`; see
section 5) controls the two request-triggered paths. With
`on_playback: false`, `/stream` and `/download` do not schedule checks;
only the batch command and an explicit check run do. The background task
first claims the track under the TTL rule (section 4) and returns
immediately without a network call when the row is already fresh.

The per-request trigger only applies to local cache hits or completed
downloads. A stream that remains a pure provider proxy with no local file
does not create a quality-upgrade task.

### 2. Candidate providers and matching rule

**Candidate providers.** The check queries the other providers already
available in the deployment: the enabled and loaded providers in the
existing search/aggregation participant order (ADR-0034 section 2:
`search_target` providers in configuration order, plus the default
provider), excluding the track's own provider. A participant is eligible
only when it declares both `SEARCH` and `STREAM`, and that membership is
fixed by existing provider configuration; this ADR adds no provider list
and no new capability. The current provider's track ID is never an
upgrade candidate.

Providers are queried through the existing frozen
`MusicProvider.search(query, limit=...)` and `open_stream(track_id,
quality=...)` methods only. There is no provider search-by-identifier
filter in plugin_api v1.0, so identifiers are passed as query strings and
the returned `Track` objects are verified locally. Providers that do not
map ISRC/MBID simply return no exact identifier match; they are not
failures. The search result limit is a fixed internal limit (proposed
10), not a new config key.

**Current-track identity.** The current track's snapshot is built without
enrichment:

- `title`, `artist`, `duration_seconds`, `isrc`, `bitrate`, `codec` come
  from the state `tracks` row.
- `musicbrainz_trackid` is not a `tracks` column. When the MBID phase is
  needed, or when an exact-match field is missing from the row, the check
  may call the current provider's existing `get_track(external_id)` to
  read the provider-supplied `isrc`/`musicbrainz_trackid` (and fill a
  missing title/artist/duration snapshot). A failure there skips only the
  affected phase; it never blocks playback and never triggers enrichment.
- If the current track has no usable identifier for a phase, that phase
  yields no match. Missing identifiers are never guessed and never cause
  an error.

**Matching phases, in strict order.** Phase 1 is ISRC exact match, phase 2
is MusicBrainz recording ID exact match, phase 3 is the guarded fallback.

1. **Exact ISRC (phase 1).** Normalize an ISRC by stripping leading and
   trailing whitespace and uppercasing it (same rule as ADR-0007 section 4
   and `services/dedupe.py`); internal characters are not changed. A
   candidate matches only when both non-empty normalized ISRCs are equal.
   If both sides have non-empty but different ISRCs, that candidate is
   rejected and is not rescued by another identifier (a conflicting ISRC
   vetoes the match, as in ADR-0007 section 4).
2. **Exact MusicBrainz recording ID (phase 2).** Normalize by stripping
   whitespace and case-folding (MBIDs are UUIDs). Match only on equal
   non-empty normalized values, and only when the ISRC comparison did not
   already produce an exact match. A conflicting ISRC again vetoes.
3. **Guarded fallback (phase 3).** Only when
   `library.quality_upgrade.match_mode` is `exact+fallback`, and only when
   phases 1 and 2 produced **no exact match at all** among the candidate
   providers. A single exact match found in either exact phase ends the
   search: if that exact copy is not better, the track is not upgraded via
   fallback. In `exact` mode (the default) phase 3 never runs.

Fallback normalization follows the existing style of
`services/dedupe.py`: `title` and `artist` are stripped, internal runs of
whitespace collapsed to one space, and case-folded; punctuation and
version words (`remix`, `live`, `edit`, ...) are not removed. Duration is
mandatory on both sides and must satisfy
`abs(current.duration_seconds - candidate.duration_seconds) <= 2`; if
either duration is missing, the candidate is skipped. Album, track
number, disc number and year are not used as signals and cannot rescue a
failed title/artist/duration check. There is no fuzzy matching
(Levenshtein, token overlap, prefix/suffix, remix aware or otherwise), no
alternate-spelling matching, and no fallback to a lower-signal identity
after an exact query returned results that did not match.

For every phase, query each participant in participant order, verify the
match against the returned `Track` (the query string alone is not proof),
and collect all verified matches. **Exact first always**: phase 2 runs
only if phase 1 produced no exact match across all participants; phase 3
runs only if both exact phases produced no match. The process is
sequential across participants and phases, bounded by the existing
provider timeout/circuit breaker, and failure or circuit-open on one
provider is isolated and skipped.

**Best-candidate selection.** Among matched candidates with a known,
strictly better quality rank than the current local file (section 3),
choose the highest rank. Ties are resolved deterministically by
participant/configuration order, then search result order (first wins).
If the best candidate is equal or worse than the current quality, take no
action: no download, no replacement, no downgrade. A matched candidate
whose quality is unreported is not eligible.

**No cross-provider merge.** Matching only selects which provider can
supply better bytes for one existing local cache row. The track's
`provider` and `external_id` remain unchanged, no album/artist/track
entity is merged, no new logical library item is created, and providers
keep their separate catalogs (ADR-0034 section 4). The supplier is
recorded as `best_provider` (and in the match JSON), not by rewriting the
track's identity.

**Recording both identities.** The state row records the identity that
actually produced the match (`isrc`, `musicbrainz`, or
`title_artist_duration`) together with the values used for verification
and the matched candidate's provider/external ID (section 4). The
`quality_match` JSON records normalized values, so an exact match always
carries its ISRC or MBID and a fallback match always carries the
normalized title, normalized artist and both durations. One row stores
the kind actually used; it never claims an exact ID when the fallback was
used.

### 3. Quality model and `best_quality` / `min_quality` encoding

No new quality scale is introduced. All comparisons use
`src/subshim/core/quality.py`:

- `quality_rank(name)` / `TrackQuality.from_quality_name(name)` for named
  provider qualities and for the configured threshold;
- `TrackQuality(bitrate, codec).rank()` for audio facts reported by a
  provider or read from the local file.

Both produce the existing total order: lossless (rank prefix `1`) is above
every lossy quality (rank prefix `0`); among lossy qualities a higher
bitrate wins; `None` means "not reported", never "worst".

**Current quality of the cached track.** Resolve it from the stored
`tracks.bitrate` and `tracks.codec` (the facts of the actual file, written
by the existing download path) via `TrackQuality.rank()`. If the stored
descriptor is absent, fall back to `TrackQuality.from_quality_name()` only
when `downloaded_quality` is a recognized named quality; the generic
`high|medium|low|unknown` enum values without audio facts remain
unreported. This deliberately avoids turning old `downloaded_quality`
labels into a new ranking. If the current rank is unknown, no upgrade
action is taken (unknown is never "below everything", so it can never
trigger a replacement or a downgrade).

**Threshold.** The effective threshold is
`library.quality_upgrade.min_quality` when set, otherwise the existing
`library.min_quality`. Both use the existing named-quality vocabulary
from `QUALITY_NAMES` (`MP3_128`, `MP3_192`, `MP3_256`, `MP3_320`,
`AAC_64`, `AAC_192`, `AAC_256`, `FLAC`, `LOSSLESS`), validated
case-insensitively and stored uppercase, exactly like the existing
`library.min_quality` validator. If neither is set, the automatic check
is a no-op (no eligible tracks), matching the existing rule that an unset
threshold means no candidates. For an eligible track, a candidate must
rank strictly above the current file; the proposed default also requires
the candidate to rank at or above the effective threshold (see open
question 1).

**Candidate quality.** From the matched provider `Track`: if it carries a
named quality (for example via `TrackQuality.from_quality_name` at the
provider boundary) or audio facts (`bitrate`/`codec`), resolve its rank
with the same `TrackQuality` logic. A candidate with an unreported rank is
skipped. The rank comparison is strict: `candidate_rank > current_rank`
is required. Equal rank or lower rank is "no action"; a downgrade is never
performed. This also means a tie on a named quality (two MP3_320 copies)
does not trigger a download.

**Encoding.**

- `min_quality` (and the fallback `library.min_quality`): canonical
  uppercase named quality from `QUALITY_NAMES`, parsed with
  `quality_rank()`. Unset or `null` means no threshold.
- `best_quality` (state column): the serialized descriptor of the best
  matched candidate, in the stable text form
  `<lowercase-codec>` or `<lowercase-codec>:<bitrate-bps>` (for example
  `flac`, `mp3:320000`, `aac:256000`). It reconstructs
  `TrackQuality(bitrate=..., codec=...)` and is compared with
  `TrackQuality.rank()`; it is not parsed by `quality_rank()`. `NULL`
  means no usable candidate was found (including unknown quality and no
  match). The column stores the best *candidate* found even when that
  candidate was not better than the current file; the strict comparison
  decides whether an action happens, and the report can show why.
- `best_provider` (state column): the provider ID (for example `yandex`)
  of the `best_quality` candidate, or `NULL` when `best_quality` is
  `NULL`. The full candidate identity is in `quality_match`.
- `downloaded_quality` keeps its existing generic `Quality` enum meaning
  and is not redefined by this ADR.

**Provider quality preference.** When fetching an upgrade, the existing
provider-quality preference is reused rather than bypassed. The candidate
stream is requested with `quality=Quality.LOSSLESS` as the highest hint
in the frozen enum: per ADR-0020 this is a request, not a mandate, so a
provider that can serve lossless returns it and one that cannot falls back
to its best available stream (often controlled by the provider's existing
`extra.quality`/`SUBSHIM_*_QUALITY` setting). The implementation does not
add a provider-specific quality option or assume the hint was honored.

### 4. Data model, TTL, and invalidation

Quality-upgrade state lives in the main state database
`/data/library.db` (`tracks` table, `SQLiteTrackIndex`), not in the
disposable `library-index.db` (`LibraryIndexStore`), which is rebuilt by
scans and has no quality memory. A migration (schema version 7 -> 8;
`docs/storage-schema.sql` updated in the implementation PR) adds nullable
columns to `tracks`:

| Column | Type | Meaning |
|---|---|---|
| `quality_checked_at` | TEXT (ISO 8601 UTC), nullable | When the last check attempt claimed/completed for this track; `NULL` means never checked. |
| `best_quality` | TEXT, nullable | Serialized best candidate descriptor (`<codec>[:<bitrate>]`) or `NULL`. |
| `best_provider` | TEXT, nullable | Provider ID of the best candidate or `NULL`. |
| `quality_match` | TEXT (JSON object), nullable | The match kind, normalized values used, and matched candidate identity; `NULL` when no usable match. |

`quality_match` schema (proposed):

```json
{
  "kind": "isrc | musicbrainz | title_artist_duration",
  "provider": "yandex",
  "external_id": "12345",
  "isrc": "USXXXX0000000",
  "musicbrainz_trackid": "00000000-0000-0000-0000-000000000000",
  "title": "normalized title",
  "artist": "normalized artist",
  "duration_seconds": 215,
  "candidate_duration_seconds": 216
}
```

Only the fields relevant to `kind` are required, but all non-null
identifiers/values used to verify the match are recorded; for a fallback
match the normalized title, normalized artist and both durations are
recorded, and no exact identifier is claimed. `best_provider` and
`quality_match.provider` are duplicated intentionally so queries and
diagnostics do not need to parse JSON. No new table is required.

**TTL and claims.** `library.quality_upgrade.ttl_days` defaults to 30
(owner-fixed). A track is fresh while
`quality_checked_at` is at or after `now - ttl_days`; fresh tracks are
skipped without querying providers. `ttl_days` must be an integer >= 1
(negative, zero, float and boolean values fail startup).

The atomic claim for a check is a conditional SQLite update on the
`tracks` row:

```sql
UPDATE tracks
SET quality_checked_at = :now
WHERE provider = :provider AND external_id = :external_id
  AND (quality_checked_at IS NULL
       OR quality_checked_at < :cutoff)
```

Only the caller whose update changes one row performs the search. This is
the cross-process single-flight guard: concurrent `/stream` requests,
`/download` requests and a cron batch process cannot query the same track
twice. In-process, the task registry also deduplicates the same track
before the SQL claim. The claim timestamp is kept for a completed attempt
(including "no better copy", unknown quality, and provider errors after
the claim), so a broken provider or a no-match result does not cause a
query storm; the track becomes eligible again after the TTL. A request
whose conditional update changes zero rows returns without any provider
call. (If the implementation needs retryability for failed downloads, it
may restore the previous timestamp on a failed attempt while keeping the
same conditional-claim semantics; the default is TTL suppression for any
completed attempt.)

**Writing the result.** After a claimed check finishes (no better copy),
write `best_quality`, `best_provider`, `quality_match` and leave
`quality_checked_at` as the claim time. After a successful replacement,
the same transaction/update refreshes `quality_checked_at = now`, sets
`best_quality`/`best_provider`/`quality_match` to the identity of the
copy now in place (with `best_quality` reflecting the actual file
quality), and updates the audio facts (`bitrate`, `codec`, file metadata
via the existing replacement path). Invalidations:

- Deleting or re-downloading a track row resets the four quality columns to
  `NULL` (a fresh download starts the TTL clock at the next check; an
  initial download that triggers a check simply claims it).
- Replacing a file always resets the TTL clock so the same track is not
  re-queried immediately.
- A manual library reset/delete of local media resets the columns as part
  of the existing row cleanup; no separate cleanup job is introduced.
- If a write of quality metadata fails after the file swap, the file
  remains valid and the null/stale check state only causes a later
  re-check; it never corrupts playback.

### 5. Configuration keys, defaults, and validation

All keys live under the existing `library` section, nested in
`quality_upgrade`. Environment names follow the existing
`SUBSHIM_<SECTION>__<SUBSECTION>__<KEY>` convention.

| Key | Env | Type | Default | Meaning |
|---|---|---|---|---|
| `library.quality_upgrade.enabled` | `SUBSHIM_LIBRARY__QUALITY_UPGRADE__ENABLED` | bool | `false` | Master switch; off means no checks, no provider queries, no writes. |
| `library.quality_upgrade.on_playback` | `SUBSHIM_LIBRARY__QUALITY_UPGRADE__ON_PLAYBACK` | bool | `true` (proposed) | When enabled, schedule background checks on `/stream` and `/download`; when false, only batch/explicit checks run. |
| `library.quality_upgrade.match_mode` | `SUBSHIM_LIBRARY__QUALITY_UPGRADE__MATCH_MODE` | `exact` \| `exact+fallback` | `exact` (owner-fixed) | Exact ISRC/MBID only, or exact first plus guarded title/artist/duration fallback. |
| `library.quality_upgrade.ttl_days` | `SUBSHIM_LIBRARY__QUALITY_UPGRADE__TTL_DAYS` | int >= 1 | `30` (owner-fixed) | Days a completed check is reused before re-querying. |
| `library.quality_upgrade.min_quality` | `SUBSHIM_LIBRARY__QUALITY_UPGRADE__MIN_QUALITY` | named quality or null | `null` (inherit `library.min_quality`) (proposed) | Threshold for eligible tracks; named quality from `QUALITY_NAMES`, case-insensitive. |
| `library.quality_upgrade.keep_original_days` | `SUBSHIM_LIBRARY__QUALITY_UPGRADE__KEEP_ORIGINAL_DAYS` | int >= 0 | `30` (proposed) | Retention for originals moved to `.trash/`; `0` keeps them forever. |

Validation rules: `enabled`/`on_playback` must be booleans; `match_mode`
must be exactly `exact` or `exact+fallback` (unknown value fails startup
with a `ValidationError` naming the key); `ttl_days` is an integer >= 1;
`min_quality` is `null` or a known named quality normalized to uppercase;
`keep_original_days` is an integer >= 0, with `0` disabling purge. The
implementation must also add the new keys to `docs/config.schema.json`
and `docs/configuration.md` as part of the feature PR.

Example:

```yaml
library:
  min_quality: "MP3_320"
  quality_upgrade:
    enabled: false
    on_playback: true
    match_mode: "exact"
    ttl_days: 30
    min_quality: null
    keep_original_days: 30
```

Existing `library.min_quality`, `library.trash_retention_days` and
`playlist_sync` keys keep their current meanings. `quality_upgrade` is
additive and absent by default; deployments that do not enable it see no
behavior change.

### 6. Upgrade execution, replacement safety, and trash

When a better candidate is selected, the upgrade reuses the existing
verified download/replace units (`services/upgrade_apply.py` and
`services/replace.py`) rather than inventing a second file path:

1. **Download to temp.** Download the candidate stream into a sibling
   `<destination>.part-<suffix>` file in the same library root (same
   filesystem), hashing SHA-256 while writing. If tagging is enabled, tag
   the temp file with the existing tagger before verification/swap; the
   existing local path and filename are not changed by an upgrade (path
   templates apply to initial downloads only).
2. **Verify.** Check declared `content_length`/maximum size and the
   SHA-256 hash of the temp file, then check the actual downloaded audio
   facts/`content_type` via the existing audio probe/tagging path. The
   actual quality must be strictly above the current quality; if the
   actual stream is not strictly better, or quality cannot be established
   as strictly better, discard the temp file and keep the current file.
   This is the no-downgrade guarantee at the byte level, not only on the
   provider's search-time claim.
3. **Trash old, atomically publish new.** Move the old local file into
   `<library_root>/.trash/` using the existing trash mechanism, then move
   the verified temp file into the old path with a same-filesystem atomic
   rename. Use the non-clobbering trash naming from `services/trash.py`
   (`<stem>-copy<N><suffix>`) rather than a direct overwriting move, so a
   second upgrade cannot destroy an earlier trashed original; stamp the
   trashed entry's mtime to the replacement time so retention is measured
   from the upgrade, not from the old file's original download date. The
   existing replacement rollback restores the old file if the new file
   cannot land; a double fault is reported as `ReplaceError`/rollback
   outcome and never leaves a partial file in the library.
4. **Update state.** Update the library index/file metadata and the
   `tracks` row (`file_size`, `content_hash`, `bitrate`, `codec`,
   `quality_checked_at`, `best_quality`, `best_provider`,
   `quality_match`) as in section 4. Preserve the existing sidecar files
   (`.lrc` lyrics, cover sidecars) next to the local path; they stay tied
   to the same destination and are not moved to trash.

**Failure isolation.** Any failure in search, quality resolution, stream
open/read, size/hash check, audio-quality verification, tagging, trash
move, or replacement is logged with the track identity and leaves the
existing library file and playback behavior intact. No quality-upgrade
exception may propagate into `/stream` or `/download`; the existing file
remains playable and the temp file is removed when safe. Batch runs report
the failure per track and continue.

**Trash retention.** The old file goes through the existing
`<library_root>/.trash/` mechanism, not a new directory. The proposed
default `keep_original_days` is 30, matching the existing
`library.trash_retention_days` default; `0` means keep originals forever.
Because the existing purge command has one retention setting per library
root, this ADR proposes that when `library.quality_upgrade.keep_original_days`
is explicitly set it is the effective retention for `.trash/` purges,
otherwise `library.trash_retention_days` applies; both still use the one
`library trash purge` sweep and no second purge command. This interaction
is called out in open question 2.

**Tags and naming.** No path template or filename change is performed by
an upgrade. If tagging is on, the new bytes are tagged with the existing
tag mapping before they are published; existing lyrics/cover sidecars
are kept. `content_hash` and the audio facts are refreshed so duplicate
detection and future quality comparisons see the new file.

**Subsonic response.** No new or changed Subsonic fields are added for the
quality upgrade. `getSong`, `search3`, stream/download responses and
headers remain as they are; the state columns are internal. No new
endpoint, no API version bump, and no change to `StreamHandle` or
`Quality`.

**Concurrency.** Concurrent requests for the same track are single-flight
both in-process (task registry per provider/external ID) and across
processes (conditional SQLite claim in section 4). A batch run and the
server share the same `tracks` rows and claim, so they cannot both
download/replace the same track at once. An upgrade never blocks a
different track and never blocks serving the current file.

### 7. Batch/periodic re-check (item 370)

Item 370 reuses the same state fields, claim, matching, quality comparison
and replacement service as the playback trigger. Selection criteria are:
tracks with a local file (`downloads` or `persisted`) whose current
quality is below the effective threshold, whose `quality_checked_at` is
`NULL` or older than `ttl_days`, ordered oldest-checked first (`NULL`
first), bounded by `--max-candidates` (existing default 20). The batch
uses the configured `match_mode` and threshold; it does not invent a
second match mode.

**Scheduling decision:** the batch is a CLI command plus external
`cron`/systemd timer, not an in-process scheduler or Orca automation.

- `subshim library upgrade` is the existing library upgrade entry point
  and is extended/reimplemented in the item 370 PR to use this shared
  service and the main state DB, keeping `--config`, `--apply`,
  `--max-candidates`, `--json` and exit-code conventions. Without
  `--apply` it remains a dry run (no claims, no provider streams, no
  writes; it may search to report availability). With `--apply` it claims
  eligible rows and performs the same verified replacement as above.
- An operator schedules it externally, for example a daily/weekly cron
  entry running `subshim library upgrade --config /etc/subshim/config.yaml
  --apply` (the documentation will show a cron/systemd example, as the
  existing trash-purge recipe already does). No new daemon loop is added
  to the API server; the server stays free of batch scheduling work.
- Orca automation is rejected as the product mechanism because Subshim is
  deployed outside Orca and the feature must not depend on Orca. An
  in-process scheduler (like `playlist_sync`'s loop) is rejected for this
  change: external scheduling is explicit, survives/avoids server-lifetime
  coupling, is observable in the operator's scheduler, and matches the
  existing trash purge pattern.

**Rate limiting and idempotency.** Runs are sequential across tracks by
default, bounded by `--max-candidates`, use the existing provider
timeout/circuit breaker and skip open circuits; they never fan out a
burst of provider requests. The conditional SQLite claim plus TTL makes
overlapping cron runs, playback-triggered checks and repeated manual runs
idempotent: a track already claimed/fresh is skipped, and a successful
replacement refreshes `quality_checked_at` so it is not rechecked until
the TTL expires. A run interrupted after claiming leaves the row claimed
until TTL (same trade-off as other completed attempts). The dry-run mode
never claims.

**subshim-doctor v1.** The planned 1.16.0 `subshim-doctor` remains a
separate repository/product and is exact-only; it consumes the exact
identity semantics but does not gain the batch scheduler or fallback
behavior from this ADR.

### 8. Contracts and compatibility

This ADR changes no public contracts:

- No `MusicProvider` ABC change, no new `ProviderFeature`, no
  `StreamHandle`/`Quality` enum change, and no plugin_api v1.0 bump. Only
  existing `search`, `get_track`, and `open_stream` calls are used.
- No Subsonic response or endpoint change; the upgrade state is internal
  to `/data/library.db`. ADR-0036's search3 identifier exposure remains
  independent and enrichment stays optional.
- No cross-provider merge: the cached row keeps its original
  `provider`/`external_id`; the supplying provider is recorded in
  `best_provider`/`quality_match` only.
- Works when provider identifiers are absent: `exact` mode skips tracks/
  candidates without ISRC/MBID; `exact+fallback` still requires complete
  normalized title/artist and durations on both sides and otherwise
  skips. Missing duration never falls back to album/track number or
  fuzzy matching.
- No new dependency; no storage behavior change outside the additive
  migration and the upgrade path; `library-index.db` keeps its disposable
  v1 schema.

## Consequences

- Cached high-quality libraries can be upgraded in the background without
  adding latency to `/stream`, `/stream.view` or `/download`; item 344's
  rule is respected.
- Provider identifiers now have a consumer beyond display: exact ISRC/MBID
  matches can replace a track with a better copy while unknown or missing
  qualities stay untouched.
- The worker reuses the verified `apply_candidate`/`replace_track` path,
  existing `.trash/` storage and existing quality ranking; operators get
  an additive opt-in config section and one shared CLI/batch path.
- State schema grows by four nullable columns and a migration (v7 -> v8);
  old rows have no quality memory until checked. Extra provider searches
  and downloads happen only for eligible fresh-stale tracks and are
  bounded by TTL, single-flight claims and provider circuit breakers.
- Failed or no-match checks suppress retries for the TTL; a provider
  outage can therefore delay an upgrade until the next TTL/batch cycle.
- `library upgrade` gains the new shared behavior (and its DB selection
  moves to the main state DB) in item 370; its existing tests/docs must
  be updated together.
- The two pre-existing drifts noted in Context (generic
  `downloaded_quality` values vs named qualities; direct trash path in
  `replace_track` vs non-clobbering `move_to_trash`) are not silently
  fixed as unrelated refactors: the new quality resolver uses stored
  audio facts, and the upgrade path must meet the non-clobbering trash
  requirement in section 6; other callers of the old behavior remain
  unchanged unless a test proves the shared replacement helper can be
  reused safely.
- No contract, plugin API, or Subsonic compatibility break; existing
  deployments with defaults see no new provider traffic.

## Alternatives considered

- **Exact-only forever.** Simpler and highest precision, but leaves the
  owner-approved 1.15.0 fallback for tracks whose providers do not map
  ISRC/MBID unused. Rejected because the owner decision explicitly allows
  the guarded `exact+fallback` mode, defaulting to `exact` until enabled.
- **Fuzzy matching (Levenshtein, token overlap, remix aware).** Would
  upgrade wrong recordings/remixes and creates a new ranking/matching
  contract with no provider signal; rejected. Fallback is strictly
  normalized title+artist plus mandatory duration ±2s, no third signal.
- **Cross-provider merge.** Deduplicating or merging entities across
  providers changes IDs, catalogs and playlist semantics and violates
  ADR-0034 section 4. Rejected: only bytes for one existing cache row
  may be replaced, with supplier recorded in state.
- **Always-on background enrichment (MusicBrainz) to get identifiers.**
  Enrichment is optional, off by default and an outbound pipeline with
  its own costs; quality upgrade must work without it. Rejected:
  provider identifiers first, optional enrichment never required.
- **Synchronous bounded search on the playback path.** Even a bounded
  provider search adds latency to every eligible stream and competes with
  playback; item 344 establishes no heavy synchronous work there.
  Rejected in favor of fire-and-forget tasks and TTL claims.
- **In-process scheduler or Orca automation.** Couples batch work to the
  server lifetime or to Orca (not available in arbitrary deployments);
  rejected for external cron/systemd plus CLI, consistent with trash
  purge.
- **Store quality state in `library-index.db`.** It is disposable and
  rebuilt by scans; TTL/claims would vanish. Rejected for the main
  `/data/library.db` `tracks` table.
- **New provider capability/search-by-ISRC API or changing
  `MusicProvider`.** Not allowed under frozen plugin_api v1.0; existing
  free-text search plus local verification is sufficient.

## Out of scope

- Implementation code, tests, schema migration files, config schema/docs
  changes, and the item 370 CLI batch PR itself.
- Provider ISRC/MBID mapping changes (separate provider repositories;
  ADR-0036 implementation already landed).
- `subshim-doctor` v1 (1.16.0, separate product, exact-only).
- Fuzzy/remix matching, cross-provider entity merge, MusicBrainz
  enrichment changes, new Subsonic fields/endpoints, or changes to the
  plugin API.
- Fixing unrelated quality/trash behavior outside the new upgrade path;
  the implementation PR may share helpers only where needed and must
  keep the scope of the new feature.

## Open questions for owner

1. **`min_quality` semantics and precedence.** This ADR proposes
   `library.quality_upgrade.min_quality` as an override for
   `library.min_quality`; both select tracks strictly below the threshold,
   and a replacement must be strictly better than the current file and at
   or above the threshold. If both are unset, automatic checks do
   nothing. Should an upgrade be allowed to a strictly better copy that is
   still below the threshold (for example MP3_192 -> MP3_256 under
   MP3_320), or must the candidate reach the threshold? (Proposed: must
   reach the threshold, preserving existing `library upgrade` semantics.)
2. **Trash retention precedence.** The existing `library trash purge`
   reads one retention (`library.trash_retention_days`) for `.trash/`.
   Proposed: `quality_upgrade.keep_original_days` defaults to 30 and,
   when explicitly set, is the effective `.trash/` retention for the
   shared purge; otherwise `library.trash_retention_days` applies. Is a
   single retention acceptable, or should quality-upgrade originals have
   a retention independent of duplicate-moved files?
3. **`on_playback` default.** Proposed `true` when
   `quality_upgrade.enabled: true` (the background task does not affect
   playback latency and the master switch remains `false`); alternatively
   default `false` so enabling the feature only enables batch until the
   operator opts into request-triggered checks.
4. **Existing `library upgrade` CLI evolution.** Proposed to extend the
   existing `subshim library upgrade` as the item 370 batch entry point
   (shared service, main state DB, existing flags) rather than adding a
   second command. Confirm that changing its current free-text behavior
   in 1.15.0 is acceptable.

## Tests (implementation PR)

Cover: migration v7 -> v8 and nullable defaults; existing rows/never
checked TTL; exact ISRC normalization/conflicts and MBID fallback;
fallback only when exact yields no match, required duration ±2s, missing
duration skip, no album/track-number/fuzzy rescue; candidate selection
ties/no-worse/unknown quality/no downgrade; `best_quality`/`min_quality`
encoding and existing `core.quality` ranks; config defaults, env
overrides and validation failures; background `/stream`/`/download`
trigger does not block responses and is single-flight/claimed; playback
never raises on upgrade failure; temp/hash/size/actual-quality
verification; atomic replace rollback and non-clobbering trash with
retention/mtime; sidecars preserved; Subsonic responses unchanged;
batch selection oldest-first, TTL skip, `--apply` dry-run behavior,
sequential rate limiting/circuit isolation and idempotent overlapping
runs; exact mode works with missing identifiers; no plugin_api/ABC/
response changes.
