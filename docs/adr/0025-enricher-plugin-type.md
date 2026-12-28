# 0025 Enricher Plugin Type

Status: Accepted

Date: 2026-12-21

Amended: 2026-12-28 (owner-approved 1.8.0 amendment: built-in MusicBrainz
`EnricherProvider` and additive `ProviderFeature` members; see
"Amendment 2026-12-28" below)

## Context

Metadata enrichment in Subshim is today a single hardcoded service,
`MusicBrainzEnricher` in `src/subshim/services/enrichment.py`, gated by
`enrichment.enabled` (default `false`). It is not a plugin type. Milestone
1.1.0 (item 33) asks for a first-class Enricher plugin type so external
metadata, fingerprinting, and audio-analysis providers can be installed as
plugins without changing core. The first planned enrichers are AcoustID
fingerprinting (`fpcalc`/chromaprint) and AI auto-tagging
(sense-music/essentia), both as plugins rather than core code. The roadmap's
non-goals also say AcoustID fingerprinting and AI auto-tagging (BPM, mood) are
not done without an ADR.

Music Assistant solves the same problem with a `MetadataProvider` plugin type
separate from its music providers: it enriches a track and returns a metadata
patch, declares capabilities, has a priority, a `rate_limited` flag, and a
refresh interval (90 days). Subshim already has a provider plugin system
(`subshim.providers`, [ADR-0008](0008-provider-plugins.md),
[ADR-0011](0011-plugin-system-contract.md)), but `MusicProvider` is frozen as
plugin_api v1.0 under semantic versioning ([ADR-0016](0016-provider-contract-semantics.md),
[docs/plugin-governance.md](../plugin-governance.md)). An enricher is not a
music source, so adding an enricher type must be additive to that contract.

This decision touches several contracts: a new entry-point group and ABC,
`ProviderFeature` additions, additive `config.yaml` keys, and where enriched
metadata is stored (`Track.extra`, [ADR-0009](0009-provider-fields-in-extra.md)).
This ADR records the design for Phase 2 implementation; the PR carrying this
ADR is docs-only.

## Decision

### Separate plugin type and entry-point group

- Enrichers are a separate plugin type, `EnricherProvider`, in a new module
  `src/subshim/core/enricher.py`. It is the Subshim counterpart of Music
  Assistant's `MetadataProvider` and is **not** a subclass of `MusicProvider`.
  `MusicProvider` gains no methods or attributes.
- Enrichers register in their own entry-point group `subshim.enrichers`:

  ```toml
  [project.entry-points."subshim.enrichers"]
  acoustid = "subshim_enricher_acoustid:AcoustIDEnricher"
  ai_tagger = "subshim_enricher_ai:AIEnricher"
  ```

- Enricher packages use the existing plugin_api v1.0 compatibility handshake:
  exactly one `Provides-Extra: subshim-plugin-api-1` matched against
  `PLUGIN_API_VERSION = "1"` ([ADR-0011](0011-plugin-system-contract.md)). No
  new version token is introduced, and a community enricher declares the same
  extra as a community music provider. Built-in enrichers (if any ship with
  core) are compatible by definition; the initial first-party enrichers are
  external packages, not built into core.
- Load isolation matches providers. Import, instantiation, or capability
  validation failures mark the candidate failed/skipped, are logged, and do not
  abort startup or prevent other enrichers or providers from loading. Phase 2
  adds an enricher candidate registry analogous to `ProviderCandidateRegistry`
  and reports enricher status alongside providers in the plugin listing CLI.

### Enricher contract

```python
class AudioSource:
    """Audio access for fingerprinting and analysis enrichers."""

    track_id: str
    local_path: str | None
    content_type: str | None

    async def open_stream(self) -> AsyncIterator[bytes]: ...


class EnricherProvider(ABC):
    id: ClassVar[str]
    name: ClassVar[str]
    capabilities: ClassVar[frozenset[ProviderFeature]]
    priority: ClassVar[int] = 100
    rate_limited: ClassVar[bool] = False
    refresh_interval_seconds: ClassVar[int] = 90 * 24 * 60 * 60
    requires_audio: ClassVar[bool] = False

    @abstractmethod
    async def enrich(
        self,
        track: Track,
        *,
        audio: AudioSource | None = None,
    ) -> MetadataPatch: ...

    async def close(self) -> None: ...
```

- **`enrich(track, *, audio=None) -> MetadataPatch`** — returns a patch, not a
  mutated track. `MetadataPatch` is the patch form of `TrackMetadata`: the same
  field names, all optional/unset by default, so only fields the enricher
  supplies are populated; absent or `None` fields mean "no value" and never
  clear an existing provider or enriched value. The enricher must not mutate
  `track`. `audio` is supplied by the core when it can make the track's audio
  available (a local/downloaded file path, or a stream from the track's
  provider); metadata-only enrichers ignore it. When `requires_audio` is true
  and the core cannot supply audio for a track, the pipeline skips that
  enricher for that track rather than failing.
- **`capabilities`** — the enricher declares the features it supplies as a
  `frozenset[ProviderFeature]` drawn from the enricher features below, the same
  declared-capability style as [ADR-0012](0012-provider-capabilities-as-class-attribute.md).
  The enricher load check rejects an empty set, an unknown feature, a
  provider-only feature, or a declared enricher feature with no `enrich`
  implementation. Capabilities are queryable on the class/instance without an
  extra call.
- **`priority`** — integer, lower number wins, default `100`; an operator
  config value overrides the class default. It orders multiple enrichers that
  supply the same feature. Ties are broken deterministically by enricher `id`
  in ascending lexicographic order.
- **`rate_limited`** — when true, the core treats the enricher as subject to an
  external rate limit: calls to that enricher are serialized (no concurrent
  in-flight calls) and backed off on rate-limit responses (for example HTTP
  429 / `Retry-After`). When false, the enricher is responsible for its own
  pacing. The flag is declared by the plugin, not set in config.
- **`refresh_interval_seconds`** — freshness window for enriched values,
  default 90 days (Music Assistant's metadata refresh interval). See
  "Priority, refresh, and failure isolation" below.
- **`close()`** — optional cleanup hook, mirroring `MusicProvider.close()`.

### Enricher features and patch keys

`ProviderFeature` gains four enricher-only members, using the existing
`UPPER = "lower"` naming style:

```python
ACOUSTID = "acoustid"
BPM = "bpm"
MOOD = "mood"
GENRE = "genre"
```

Existing `ProviderFeature` members keep their names and values. The patch
keys produced by each feature are:

| Feature | Patch keys | Meaning |
|---|---|---|
| `ACOUSTID` | `acoustid_id`, `acoustid_fingerprint` | AcoustID recording ID and Chromaprint fingerprint |
| `BPM` | `bpm` | Tempo in beats per minute (`int`) |
| `MOOD` | `mood` | Mood label (`str`) |
| `GENRE` | `genre` | Genre label (`str`) |

The new features are enricher-only. `CAPABILITY_METHOD_MAP` stays the
`MusicProvider` map unchanged (same keys and values, per
[ADR-0017](0017-provider-capability-method-map.md)); a new
`ENRICHER_CAPABILITY_MAP` in `core/enricher.py` maps the four enricher
features to `["enrich"]`, with `ENRICHER_FEATURES = frozenset(...)`. As a
result a `MusicProvider` that mistakenly declares one of the new members still
fails its existing load check ("no mapped method"), so existing provider
behavior does not change, and an `EnricherProvider` that declares a
provider-only feature fails the enricher load check.

### Storage: patch in `Track.extra`

Enriched metadata is stored as a patch inside `Track.extra`
([ADR-0009](0009-provider-fields-in-extra.md)), not in explicit `Track` fields
such as `genre`, `bpm`, `mood`, or `acoustid_*`. No `Track` / `Album` /
`Artist` field is added, removed, or renamed, and provider-owned fields keep
their provider meaning. ADR-0009's rules apply: values are JSON-compatible,
keys are `snake_case`, and `extra` does not participate in `content_hash`.

`Track.extra` reserves one top-level key, `enrichment`:

```json
{
  "enrichment": {
    "version": 1,
    "fields": {
      "acoustid_id": "6f5b...",
      "acoustid_fingerprint": "AQADt...",
      "bpm": 124,
      "mood": "energetic",
      "genre": "electronic"
    },
    "sources": {
      "bpm": {
        "enricher": "ai_tagger",
        "enriched_at": "2026-12-21T12:00:00Z",
        "refresh_after": "2027-03-21T12:00:00Z"
      }
    }
  }
}
```

- The `enrichment` object holds `version` (schema version, initially `1`),
  `fields` (the merged patch keyed by the canonical field names above), and
  `sources` (per-field provenance: enricher `id`, `enriched_at`, and
  `refresh_after`).
- The nested namespace keeps top-level `extra` keys free of collisions with
  explicit `Track` fields (the ADR-0009 exclusion rule) and with
  provider-specific `extra` keys, while carrying the provenance that priority
  and refresh need without changing the model. The `enrichment` key is
  reserved for the enrichment subsystem; providers must not write it. All
  other `extra` keys remain provider-owned and uninterpreted by core.
- The core does not write the patch into explicit `TrackMetadata` fields. The
  tag writer and other consumers read `extra["enrichment"]["fields"]`
  explicitly in Phase 2. Existing `/rest/*` payloads, models, and provider code
  are not changed by this ADR.
- **Persistence gap:** ADR-0009 records that `Track.extra` is currently
  transient because `TrackMapping` has no `extra` and the SQLite `tracks`
  table has no `extra` column. Durable enrichment therefore depends on the two
  changes ADR-0009 lists (`TrackMapping.extra` plus a nullable JSON
  `tracks.extra` column through a `schema_version` migration). That storage
  work is Phase 2 implementation; until it lands, the enrichment patch is
  in-memory for the track lifecycle only.
- The existing pre-plugin `MusicBrainzEnricher` is unchanged by this ADR and
  remains unwired at runtime. Migrating it onto the plugin type, at which point
  its output would use the same `Track.extra` patch rule, is a separate
  follow-up deferred to 1.8.0 (backlog item 175).

### Priority, refresh, and failure isolation

- **Per-feature priority and merge.** For each feature independently, the
  fresh value from the highest-priority enabled enricher (lowest `priority`
  number, then lowest `id`) wins. A lower-priority enricher supplies a field
  only when no higher-priority fresh value exists, and does not overwrite a
  fresh higher-priority value. If the highest-priority enricher fails or
  returns no value, the next enricher in priority order may supply that track;
  a later higher-priority success wins the field back on refresh. Merge only
  considers fields mapped to the enricher's declared capabilities and rejects
  or logs malformed, non-JSON, or out-of-scope values.
- **Refresh semantics.** When a field is written, the pipeline records
  `enriched_at` and `refresh_after = enriched_at + refresh_interval_seconds`
  (default 90 days). A fresh value is not re-queried. A stale value is still
  served (stale-while-revalidate) while a refresh is attempted in the
  background; a failed refresh keeps the last good value and retries with
  backoff. Negative results (no match) are cached with a shorter TTL so
  repeated misses do not hammer the upstream, consistent with the existing
  MusicBrainz negative-cache pattern and the `metadata_cache` TTL/hash rules of
  [ADR-0010](0010-metadata-cache-invalidation.md).
- **Failure isolation.** Enricher errors never break playback, browse, search,
  or download:
  - Discovery/startup failures follow the provider load-isolation model: a
    broken enricher is reported as failed/skipped and other plugins load.
  - Every runtime `enrich` call runs under a timeout and an exception boundary.
    Failures are logged with the enricher id, track id, error, and duration; the
    enricher is marked for retry/backoff; other enrichers still run; the
    existing provider metadata and any last good enrichment are served.
  - Enrichment never runs on the request critical path. Phase 2 schedules it
    asynchronously (after a track is fetched/downloaded or on explicit CLI
    invocation); `rate_limited` enrichers run through a serialized queue, not
    inside a client request.
  - Persisting an enrichment patch never clears or overwrites provider-managed
    `extra` keys.

### Configuration (additive keys)

`enrichment.enabled` keeps its current meaning as the global master switch
(default `false`). The `enrichment` section gains an optional `enrichers`
mapping keyed by enricher `id`, with two per-enricher keys (`enabled` and
`priority`):

```yaml
enrichment:
  enabled: false
  enrichers:
    acoustid:
      enabled: true
      priority: 50
    ai_tagger:
      enabled: false
      priority: 100
```

- **Enablement:** an installed enricher runs only when `enrichment.enabled` is
  true and its `enrichment.enrichers.<id>.enabled` is true. The per-enricher
  `enabled` defaults to `true`, so enabling the global switch uses installed
  enrichers and an operator can opt individual ones out.
- **Priority:** `enrichment.enrichers.<id>.priority` overrides the plugin's
  declared `priority`; when absent, the class default is used.
- An `enrichers` entry for a plugin that is not installed is ignored with a
  warning, not a startup error (AGENTS.md §6: unknown config is a warning).
  Invalid values (non-boolean `enabled`, non-integer `priority`) fail startup
  with a clear validation error. Environment overrides use the existing nested
  delimiter, for example
  `SUBSHIM_ENRICHMENT__ENRICHERS__ACOUSTID__ENABLED=true`.
- Existing configurations without `enrichers` keys keep working unchanged.

### plugin_api v1.0 compatibility

The contract is frozen under semantic versioning at plugin_api v1.0
([ADR-0011](0011-plugin-system-contract.md),
[ADR-0016](0016-provider-contract-semantics.md),
[docs/plugin-api/CHANGELOG.md](../plugin-api/CHANGELOG.md), and
[docs/plugin-api/deprecation.md](../plugin-api/deprecation.md)). This design is
additive only:

- `MusicProvider` ABC, `PLUGIN_API_VERSION = "1"`, `CAPABILITY_METHOD_MAP`,
  `SearchResult`, `Quality`, `StreamHandle`, `Track` / `Album` / `Artist`
  fields, the `subshim.providers` entry-point group, existing `ProviderFeature`
  members, existing `config.yaml` keys, and the Subsonic `/rest/*` surface are
  unchanged. No `PLUGIN_API_VERSION` bump is needed.
- Added surface: new module `core/enricher.py` and `EnricherProvider` /
  `MetadataPatch` / `AudioSource`, the `subshim.enrichers` entry-point group,
  four new `ProviderFeature` members, and optional additive `enrichment.enrichers`
  config keys. Existing installed providers declaring `subshim-plugin-api-1`
  keep loading with no code change.
- `ProviderFeature` additions follow the same additive rule as the
  `plugin_api v1.0` additions already recorded in the CHANGELOG (the contract
  stays backwards compatible and `PLUGIN_API_VERSION` stays `"1"`). However,
  `scripts/check_plugin_api.py` currently compares `ProviderFeature` members
  with set equality and would fail on any addition. The Phase 2 implementation
  PR that adds the members must therefore update the guard to allow additive
  members (base members must be a subset of head members; removals, renames,
  and value changes still fail) and record the additive change in
  `docs/plugin-api/CHANGELOG.md`. Owner approval of this ADR authorizes that
  additive extension; this docs-only PR leaves the guard, the frozen surface,
  and `PLUGIN_API_VERSION` untouched.

### Scope boundaries

**Decided by this ADR (normative for Phase 2):**

- Separate `EnricherProvider` plugin type, `subshim.enrichers` entry-point
  group, existing `subshim-plugin-api-1` handshake, and load isolation.
- `enrich(track, *, audio=None) -> MetadataPatch` contract, `AudioSource`,
  capability declaration, `priority`, `rate_limited`, `refresh_interval_seconds`
  (90-day default), and `requires_audio`.
- `ProviderFeature` additions `ACOUSTID`, `BPM`, `MOOD`, `GENRE`, their patch
  keys, and the separate enricher capability map.
- Storage as the reserved `extra["enrichment"]` patch with per-field provenance,
  priority/refresh merge rules, and failure isolation.
- Additive `enrichment.enrichers.<id>.enabled` and `.priority` config keys.
- plugin_api v1.0 additive compatibility and the required guard/CHANGELOG
  update.

**Deferred to Phase 2 implementation (separate PRs, not this docs-only PR):**

- Code: `core/enricher.py`, enricher registry/discovery/candidate status,
  `EnricherConfig` and `ProviderFeature` members, the enrichment pipeline and
  scheduler (triggers, bounded concurrency, `rate_limited` queue, backoff
  timings, negative caching), merge/apply logic, and tests.
- Persistence: `TrackMapping.extra` and the SQLite `tracks.extra` column
  migration from ADR-0009, so enriched patches survive restarts.
- CLI: enricher status listing (for example in `subshim plugins list` or a new
  command) and an explicit enrichment trigger command; exact command names are
  left to Phase 2. CLI and HTTP behavior must keep enrichment off the request
  critical path.
- Consumers: tag writer and Subsonic response mapping reading
  `extra["enrichment"]["fields"]` when appropriate; docs updates in
  `docs/configuration.md` and an enricher plugin guide/template.
- Guard and documentation: `scripts/check_plugin_api.py` additive-enum support
  with tests, and the additive `docs/plugin-api/CHANGELOG.md` entry.
- First enrichers, as external plugin packages (no core dependency or image
  growth): an AcoustID enricher using `fpcalc`/chromaprint (declares
  `ACOUSTID`, `requires_audio = true`, `rate_limited = true`) and an AI
  auto-tagging enricher using sense-music/essentia (declares `BPM`, `MOOD`,
  `GENRE`, `requires_audio = true`). External binaries and models stay in the
  plugins, respecting the core image size budget
  ([ADR-0006](0006-image-size.md)).

## Amendment 2026-12-28: Built-in MusicBrainz EnricherProvider (1.8.0)

Status: Accepted (owner-approved 2026-12-28; items 175, 177, 179)

This amendment supersedes the earlier statements that the initial
first-party enrichers are external packages only and that migrating the
legacy `MusicBrainzEnricher` onto the enricher plugin type is deferred. The
rest of the `EnricherProvider` contract — `EnricherProvider`, `MetadataPatch`,
`AudioSource`, the `subshim.enrichers` entry-point group, load isolation,
priority/refresh/failure isolation, and the `Track.extra["enrichment"]`
storage rule — is unchanged.

### Plugin alternative and built-in exception

External enricher plugins remain the alternative for third-party enrichers:
they are installed packages implementing `EnricherProvider` and registering
in the `subshim.enrichers` entry-point group with the existing
`subshim-plugin-api-1` extra. As an explicit exception to the initial
external-only rule, MusicBrainz metadata parity ships as a **built-in
`EnricherProvider` in core** with id `musicbrainz`; it is part of the
`EnricherProvider` contract and does not require a separately installed
package. The deferred external first-party enrichers (AcoustID
fingerprinting, AI auto-tagging) remain external plugins, not core code.

### Additive enricher features and patch keys

`ProviderFeature` gains four additive enricher-only members, using the
existing `UPPER = "lower"` naming style:

```python
ISRC = "isrc"
ARTIST_GENRES = "artist_genres"
YEAR = "year"
MUSICBRAINZ = "musicbrainz"
```

Existing `ProviderFeature` members keep their names and values, and
`CAPABILITY_METHOD_MAP` stays the `MusicProvider` map unchanged (ADR-0017).
The new members join `ENRICHER_CAPABILITY_MAP` mapped to `["enrich"]` and
`ENRICHER_FEATURES`, and their patch keys join `ENRICHER_PATCH_KEYS`:

| Feature | Patch keys | Meaning |
|---|---|---|
| `ISRC` | `isrc` | International Standard Recording Code (`str`) |
| `ARTIST_GENRES` | `artist_genres` | Artist genre labels (`list[str]`) |
| `YEAR` | `year` | Release year (`int`) |
| `MUSICBRAINZ` | `musicbrainz_trackid`, `musicbrainz_albumid`, `musicbrainz_artistid`, `musicbrainz_albumartistid` | MusicBrainz recording / release / artist / album-artist IDs (`str`); one feature covers all four IDs |

`MetadataPatch` already carries the matching fields (`isrc`,
`artist_genres`, `year`, `musicbrainz_trackid`, `musicbrainz_albumid`,
`musicbrainz_artistid`, `musicbrainz_albumartistid`) on the current frozen
surface; no field, annotation, or default is added or changed for this
amendment. `EnricherProvider` and `AudioSource` are also unchanged.

### plugin_api v1.0 compatibility and guard

- `PLUGIN_API_VERSION` stays `"1"`; `MusicProvider`, `MetadataPatch`,
  `EnricherProvider`, `AudioSource`, existing `ProviderFeature` members, and
  existing `config.yaml` keys are unchanged.
- The plugin API guard remains **additive only** for `ProviderFeature` (new
  members are permitted with an ADR and a `docs/plugin-api/CHANGELOG.md`
  entry; removals, renames, and value changes still fail), while the frozen
  `EnricherProvider` / `MetadataPatch` / `AudioSource` surface stays strictly
  frozen. No guard relaxation, no version bump, and no new escape hatch is
  introduced.
- The implementation PR for item 179 adds the enum members, extends
  `ENRICHER_CAPABILITY_MAP` / `ENRICHER_FEATURES` / `ENRICHER_PATCH_KEYS`,
  records the additive entry in `docs/plugin-api/CHANGELOG.md`, and covers
  the additions in tests; the guard already permits additive
  `ProviderFeature` members.

### Built-in MusicBrainz contract and configuration

- **Identity and attributes:** `id = "musicbrainz"`, `requires_audio = false`
  (metadata-only; no `AudioSource` needed), `priority = 100`,
  `refresh_interval_seconds = 90 days`, and `rate_limited = true`.
  Capabilities are `frozenset({ISRC, ARTIST_GENRES, YEAR, MUSICBRAINZ})`.
- **Rate limiting:** MusicBrainz requests are paced at most one request per
  second. As a `rate_limited` enricher it runs through the existing
  serialized queue (no concurrent in-flight calls) and honors the existing
  429 `Retry-After` / exponential backoff behavior; it does not add a new
  rate-limit mechanism.
- **Configuration:** existing `enrichment.enabled` remains the master switch
  (default `false`). `enrichment.enrichers.musicbrainz.enabled` defaults to
  `true`, so enabling the master switch runs the built-in enricher unless the
  operator opts out; the existing per-enricher `priority` override also
  applies. No new configuration key is added.
- **Behavior and parity:** search MusicBrainz recordings by title + artist
  (and album when available), accept the best match at or above the 75/100
  match-score cutoff, look up the recording by MBID to fill recording-level
  fields (`isrc`, year, MusicBrainz track/album/album-artist IDs), and look up
  the artist to fill artist genres (`artist_genres` and MusicBrainz artist
  ID). Misses and lookup failures are negative-cached for 300 seconds so
  repeated calls do not hammer MusicBrainz; positive values follow the
  existing refresh/cache rules.
- **Failure isolation:** timeout, transport, HTTP, parse, or rate-limit
  failures degrade to no patch (or the last good value on refresh) without
  failing playback, browse, search, or download; failures are logged and
  backed off as for any enricher under this ADR.
- **Persistence:** the built-in enricher returns a `MetadataPatch` and its
  values are persisted only under `Track.extra["enrichment"]` using the
  existing `version` / `fields` / `sources` schema. It never writes explicit
  provider-owned `TrackMetadata` fields and does not change `/rest/*`
  payloads or models.
- **Legacy replacement:** the legacy pre-plugin `MusicBrainzEnricher` class in
  `src/subshim/services/enrichment.py` is replaced by this built-in
  `EnricherProvider`. It is currently unwired at runtime and there is no live
  persisted enrichment data from it to migrate, so no data migration is
  performed (unwired code is replaced, not legacy data transformed).

### Scope boundaries for 1.8.0

- Item 179 implements the additive `ProviderFeature` members and guard/
  CHANGELOG coverage; item 175 implements the built-in MusicBrainz
  `EnricherProvider` and replaces the legacy class. Item 177 records this
  amendment and ADR-0034 as docs only.
- Enrichment **consumers** — tag writer and Subsonic response mapping reading
  `Track.extra["enrichment"]["fields"]`, and any other consumer of enriched
  values — remain out of 1.8.0 and keep their existing deferred status.
- No external plugin package is required for the built-in MusicBrainz
  enricher; no new dependencies or subsystem are introduced beyond what the
  legacy MusicBrainz parity component already used.

## Consequences

- Metadata, fingerprinting, and AI-analysis capabilities can be added as
  installable plugins without touching core providers, the `MusicProvider`
  ABC, models, or the `/rest/*` API. The core image stays free of `fpcalc` /
  chromaprint and AI model dependencies.
- The plugin contract is extended additively: existing providers, configs,
  and clients are unaffected, and no plugin_api major version bump is needed.
  The Phase 2 PR must still update the contract guard for additive enum members
  and record the change in the plugin_api CHANGELOG.
- Enriched data follows ADR-0009 and lives in `Track.extra` under the reserved
  `enrichment` namespace, with per-field provenance and schema version. It does
  not collide with explicit `Track` fields or provider `extra` keys, but
  durable enrichment requires closing the ADR-0009 storage gap in Phase 2.
- Operators control enrichment cost, network use, and plugin selection through
  the existing global switch plus per-enricher enablement and priority. The
  90-day refresh interval avoids repeated lookups, stale values remain
  available while refreshing, and `rate_limited` protects upstream quotas.
- Enricher failures are isolated at discovery and at runtime: playback,
  browse, search, and download never depend on an enricher being healthy, and
  the last good provider/enriched metadata continues to be served.
- Risks: AI-generated tags can be inaccurate, and fingerprinting depends on an
  external `fpcalc` binary and plugin-maintained models. Enrichment is additive
  metadata in a separate namespace and never overwrites provider-owned fields,
  so operators can ignore or disable it. The `version` field inside the
  `enrichment` object allows the patch schema to evolve.

## Alternatives considered

- **Extend `MusicProvider` with an `enrich` method or enricher capabilities** —
  rejected. `MusicProvider` is the frozen plugin_api v1.0 ABC
  ([ADR-0011](0011-plugin-system-contract.md),
  [ADR-0016](0016-provider-contract-semantics.md)); adding required methods
  would break installed providers and require an ADR plus a plugin_api major
  bump. Enrichment is also orthogonal to being a music source: a track's
  provider and its metadata enrichers have different lifecycles, rate limits,
  and refresh semantics.
- **Keep enrichers hardcoded in core (grow `MusicBrainzEnricher`)** — rejected.
  AcoustID needs `fpcalc`/chromaprint and AI auto-tagging needs models and
  inference libraries; shipping them in core would grow the image, add
  optional binary/model dependencies, and require a core change for every new
  enrichment provider. Item 33 explicitly asks for plugins, not core.
- **Store enriched values in explicit `Track` fields** (`genre`, `bpm`,
  `mood`, `acoustid_*`) — rejected. Those fields are part of the frozen model
  and provider-owned metadata; writing derived data there mixes provenance,
  makes priority/refresh/last-good semantics hard to represent, and conflicts
  with ADR-0009's separation of provider fields. The reserved `Track.extra`
  patch keeps the model unchanged and carries provenance.
- **Put flattened enrichment keys directly in `Track.extra`** — rejected.
  ADR-0009 forbids top-level keys that conflict with explicit `Track` fields
  (`genre`, `bpm`, `mood` are explicit field names), and flat keys cannot carry
  per-field timestamps and source enricher cleanly. The nested `enrichment`
  object avoids collisions and keeps one schema version.
- **Add a separate `EnricherFeature` enum instead of extending
  `ProviderFeature`** — rejected for this ADR. Item 33 asks for
  `ProviderFeature` additions (`ACOUSTID`, `BPM`, `MOOD`, `GENRE`) matching the
  existing style, and one feature vocabulary keeps capability declarations and
  docs consistent. It requires the additive-enum guard update noted above; if
  a future decision forbids that, a separate enum remains the fallback.
- **Include the plugin_api guard comparison in this docs-only PR** — rejected.
  This PR changes no code; the guard update ships with the Phase 2 PR that
  adds the enum members, so the frozen surface stays unchanged until the
  additive members actually land.
- **Run enrichers synchronously in the browse/stream path** — rejected. A slow
  or rate-limited external service would add latency to client requests and
  risk playback failures; enrichment belongs in an asynchronous,
  failure-isolated pipeline backed by cached values.
- **Use higher integer = higher priority** — rejected in favour of lower number
  wins (default `100`): a config override promotes an enricher by lowering its
  number, and the same "smaller number first" rule applies to ordering the
  remaining enrichers.
