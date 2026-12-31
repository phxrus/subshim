# ADR-0036: Provider-sourced ISRC and MusicBrainz ID in search3 song entries

Status: Proposed
Date: 2026-12-31
Deciders: owner (item 372)
Related: docs/adr/0025-enricher-plugin-type.md;
docs/adr/0033-unified-id-scheme.md;
docs/adr/0034-cross-provider-artist-aggregation.md;
docs/subsonic-api.md; docs/configuration.md.

## Context

`/rest/search3` song entries already have optional `isrc` and
`musicBrainzId` response fields, but the response builder exposes them only
while enrichment has filled `Track.extra["enrichment"]`:
`child_entry_from_track()` reads `EnrichmentValues.has_subsonic_values` and
skips both fields when it is false. Enrichment is optional and off by default,
so a provider-supplied `Track.isrc` or `Track.musicbrainz_trackid` is dropped
from search3 whenever enrichment is absent or has no Subsonic values.

The 1.15.0 quality upgrade and the planned subshim-doctor (1.16.0) need exact
matching on search candidates (ISRC first, then MusicBrainz recording ID).
Provider probe findings (item 375): Yandex upstream returns `isrc` on raw
track objects but the Yandex provider does not map it; Zvuk exposes no ISRC in
its queried schemas (unverified live); KION already maps `isrc` into `Track`
and loses it at the core gate; no provider supplies MusicBrainz IDs.

Constraints: ADR-0025 keeps enrichment optional and MusicBrainz enrichment
optional; the frozen plugin_api v1.0 contract (ADR-0016) allows no breaking
change to `MusicProvider`, `Track` fields, or existing `ProviderFeature`
members.

## Decision

### 1. Additive provider-sourced fields in search3 song entries

For song entries in `search3` (`/rest/search3` and `/rest/search3.view`)
only, emit `isrc` and `musicBrainzId` from the provider's existing `Track`
fields when the provider supplied them:

- `isrc` <- `Track.isrc`;
- `musicBrainzId` <- `Track.musicbrainz_trackid` (MusicBrainz recording ID,
  not artist `Artist.musicbrainz_id`).

Values are passed through trimmed. An absent, `None`, or whitespace-only
value means the field is omitted (JSON/XML `exclude_none` behavior); an empty
string is never emitted for either field.

### 2. Configuration switch, separate from enrichment

Add one boolean key under a new `subsonic` config section:

```yaml
subsonic:
  expose_provider_identifiers: true
```

Environment override follows the existing nested `SUBSHIM_` convention:
`SUBSHIM_SUBSONIC__EXPOSE_PROVIDER_IDENTIFIERS=false`.

- Default `true`: additive optional OpenSubsonic fields, no extra network
  calls or request-path work (providers already returned the values), and
  exact-match identifiers work without enabling enrichment. Operators can
  opt out to suppress provider-sourced identifiers from search3.
- The switch is independent of `enrichment.enabled`. It lifts the
  `has_subsonic_values` gate only for `isrc` and `musicBrainzId`; it does not
  make enrichment run and does not admit enrichment-only fields such as
  `genres`.
- `subsonic` names the inbound Subsonic response surface; it is unrelated to
  the `subsonic_upstream` provider.

### 3. Interaction with enrichment-provided values

Sources are resolved separately:

- Provider value: used when `subsonic.expose_provider_identifiers` is true and
  the `Track` field is a non-empty string.
- Enrichment value: read from validated `Track.extra["enrichment"]` as today
  and used only when the provider value is not emitted.

When both exist and the switch is true, the explicit provider `Track` value
wins over the enrichment value, preserving the precedence already documented
in `docs/subsonic-api.md`. When the switch is false, provider-sourced
identifiers are not emitted independently of enrichment; enrichment-sourced
values keep their existing (enrichment-gated) behavior. `genres` stays gated
on `enrichment.has_subsonic_values` and is unchanged.

### 4. Response shape: `isrc` stays a string

search3 emits `isrc` as a single string, matching Subshim's existing
enrichment-sourced shape (`ChildEntry.isrc: str | None` and the current
`docs/subsonic-api.md` contract). OpenSubsonic defines `Child.isrc` as an
array of strings and Navidrome returns an array, but changing the existing
field type from string to array is not additive and would break clients that
consume current enrichment-sourced values. This ADR records the deviation;
array migration or a separate OpenSubsonic-conformant field is a separate
breaking-change decision, out of scope here. `musicBrainzId` stays a string;
both fields are omitted when absent, never emitted as `""` or `[]`.

### 5. plugin_api v1.0 unchanged

`Track.isrc` and `Track.musicbrainz_trackid` already exist, and
`ProviderFeature.ISRC` and `ProviderFeature.MUSICBRAINZ` already exist as
enricher-only features (ADR-0025 amendment, no `CAPABILITY_METHOD_MAP`
entries). No new `ProviderFeature`, no ABC method, no `Track` field, no
`PLUGIN_API_VERSION` bump, and no plugin_api break are needed. A provider
exposes identifiers by populating the existing `Track` fields.

### 6. Scope

Only `search3` song entries change. `search`, `search2`, `getSong`, album
songs, `getMusicDirectory` children, starred/random/genre songs, playlist
entries, similar songs, and relayed responses keep their current behavior.
Because they share `child_entry_from_track()`, the implementation must make
the provider-identifier emission opt-in for the search3 route (for example a
builder parameter or search3-only projection), not a blanket change to the
shared mapper. Search artist and album entries are unchanged.

## Consequences

- search3 song entries carry provider-supplied `isrc` (for example from KION
  today, and Yandex once item 377 maps upstream `isrc`) and
  `musicBrainzId` when available, without enabling enrichment.
- `musicBrainzId` stays absent until a provider maps a recording MBID; no
  provider supplies one today.
- Provider identifiers are unverified third-party data. Subshim does not
  validate ISRC format/checksum or resolve conflicts; clients using them for
  exact matching must tolerate duplicate or incorrect ISRCs. Duplicate ISRCs
  can legitimately occur across releases/recordings or from upstream errors;
  search3 does not deduplicate by identifier beyond existing track dedupe
  (ADR-0007/ADR-0034).
- Existing enrichment-sourced behavior is unchanged when the switch is true
  (the default): `isrc` stays a string and provider values keep precedence.
  Operators setting the switch false get no new provider-sourced emission.
- No storage, cache, provider-selection, or dependency change; no new
  network call.

## Alternatives considered

- **Reuse `enrichment.enabled` or expose provider values through enrichment.**
  Rejected: enrichment is an optional outbound pipeline; provider values are
  already on `Track`, and the two must be controllable separately.
- **Add a provider capability (`ProviderFeature`) for identifiers.**
  Rejected: `ISRC`/`MUSICBRAINZ` already exist (enricher-only) and the
  `Track` model already carries the fields; adding a provider feature would
  expand the frozen contract for no gain.
- **Emit `isrc` as an OpenSubsonic string array.**
  Rejected here as a non-additive wire-type change for existing consumers;
  see Decision 4.
- **Apply the mapping in every song-bearing endpoint.**
  Rejected for this change: the owner decision targets search3 for
  candidate matching; broader exposure can be a follow-up after client
  behavior is observed.
- **Map Yandex/Zvuk upstream fields here.**
  Rejected as out of scope: provider mappings are separate provider PRs
  (items 377 and 378).

## Out of scope

Provider ISRC mapping in `subshim-provider-yandex` (item 377) and
`subshim-provider-zvuk` (item 378); MusicBrainz ID sourcing from any
provider; endpoints other than search3; ISRC array response shape; searching
or filtering by ISRC/MBID; persistence/schema changes.

## Tests (implementation PR)

Cover: provider-only `isrc` and `musicbrainz_trackid` emitted in search3 with
enrichment off; switch false suppresses provider-only emission; provider
value wins over enrichment when both exist; enrichment-only behavior and
`genres` gate unchanged; absent/empty/whitespace values omit the fields;
search3 JSON and XML; `search`, `search2`, and other shared-builder endpoints
unchanged; config default/env override.
