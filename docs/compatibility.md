# Subsonic API Compatibility Matrix

Compatibility of Subshim's Subsonic API v1.16.1 implementation with common Subsonic clients.

Source of truth for Subshim support: `src/subshim/api/routers/` and `docs/subsonic-api.md`.
Client support is marked `unknown` where the repository does not contain data on that client's capabilities — no client capabilities are invented here.

## Clients

| Client | Platform | Notes |
|---|---|---|
| Symfonium | Android | — |
| DSub | Android | — |
| Feishin | Web / Desktop | — |
| substreamer | — | — |

## Feature coverage

Response source: `native` = Subshim serves the endpoint itself; `relayed` =
Subshim does not implement it natively and relays it to the configured Subsonic
upstream (only when an upstream exists); `unsupported` = Subshim neither
implements nor relays it.

All 35 natively implemented endpoints are marked `native`. The 10 missing
client calls below are marked `relayed` where an upstream exists; without an
upstream they return the Subsonic error envelope instead of 404
([ADR-0013](adr/0013-deployment-modes-and-passthrough.md)).
The endpoint-named response keys and the additive `Artist.albums` model
extension are recorded in
[ADR-0023](adr/0023-subsonic-response-keys-and-artist-albums.md).

| Feature | Subshim endpoints | Response source | subshim (server) | Symfonium | DSub | Feishin | substreamer |
|---|---|---|---|---|---|---|---|
| Ping | `GET /rest/ping` | native | supported | unknown | unknown | unknown | unknown |
| License | `GET /rest/getLicense` | native | supported | unknown | unknown | unknown | unknown |
| Music folders | `GET /rest/getMusicFolders` | native | supported | unknown | unknown | unknown | unknown |
| Current user | `GET /rest/getUser` | native | supported | unknown | unknown | unknown | unknown |
| Authenticate | `GET /rest/authenticate` | native | supported | unknown | unknown | unknown | unknown |
| Indexes | `GET /rest/getIndexes` | native | supported | unknown | unknown | unknown | unknown |
| Artists | `GET /rest/getArtists` | native | supported | unknown | unknown | unknown | unknown |
| Album artists | `GET /rest/getAlbumArtists` | native | supported | unknown | unknown | unknown | unknown |
| Music directory | `GET /rest/getMusicDirectory` | native | supported | unknown | unknown | unknown | unknown |
| Album | `GET /rest/getAlbum` | native | supported | unknown | unknown | unknown | unknown |
| Artist | `GET /rest/getArtist` | native | supported | unknown | unknown | unknown | unknown |
| Song | `GET /rest/getSong` | native | supported | unknown | unknown | unknown | unknown |
| Album list | `GET /rest/getAlbumList`, `GET /rest/getAlbumList2` | native | supported | unknown | unknown | unknown | unknown |
| Random songs | `GET /rest/getRandomSongs` | native | supported | unknown | unknown | unknown | unknown |
| Songs by genre | `GET /rest/getSongsByGenre` | native | supported | unknown | unknown | unknown | unknown |
| Genres | `GET /rest/getGenres` | native | supported | unknown | unknown | unknown | unknown |
| Search | `GET /rest/search`, `GET /rest/search2`, `GET /rest/search3` | native | supported | unknown | unknown | unknown | unknown |
| Stream | `GET /rest/stream` | native | supported | unknown | unknown | unknown | unknown |
| Download | `GET /rest/download` | native | supported | unknown | unknown | unknown | unknown |
| Cover art | `GET /rest/getCoverArt` | native | supported | unknown | unknown | unknown | unknown |
| Playlists | `GET/POST /rest/getPlaylists`, `GET /rest/getPlaylist`, `GET/POST /rest/createPlaylist`, `GET/POST /rest/updatePlaylist`, `GET /rest/deletePlaylist` | native | supported | unknown | unknown | unknown | unknown |
| Starred / ratings | `GET /rest/star`, `GET /rest/unstar`, `GET /rest/setRating`, `GET /rest/getStarred2`, `GET /rest/getStarred` | native | supported | unknown | unknown | unknown | unknown |
| Scrobble | `GET /rest/scrobble` | native | supported | unknown | unknown | unknown | unknown |
| getAlbumInfo | `GET /rest/getAlbumInfo` | relayed | — | unknown | unknown | unknown | unknown |
| getAlbumInfo2 | `GET /rest/getAlbumInfo2` | relayed | — | unknown | unknown | unknown | unknown |
| getArtistInfo | `GET /rest/getArtistInfo` | relayed | — | unknown | unknown | unknown | unknown |
| getArtistInfo2 | `GET /rest/getArtistInfo2` | relayed | — | unknown | unknown | unknown | unknown |
| getTopSongs | `GET /rest/getTopSongs` | relayed | — | unknown | unknown | unknown | unknown |
| getSimilarSongs2 | `GET /rest/getSimilarSongs2` | native | — | unknown | unknown | unknown | unknown |
| getTranscodeDecision | `GET /rest/getTranscodeDecision` | native | supported | unknown | unknown | unknown | unknown |
| getOpenSubsonicExtensions | `GET /rest/getOpenSubsonicExtensions` | native | supported | unknown | unknown | unknown | unknown |
| getScanStatus | `GET /rest/getScanStatus` | relayed | — | unknown | unknown | unknown | unknown |
| getShares | `GET /rest/getShares` | relayed | — | unknown | unknown | unknown | unknown |
| getBookmarks | `GET /rest/getBookmarks` | relayed | — | unknown | unknown | unknown | unknown |
| getPlayQueue | `GET /rest/getPlayQueue` | relayed | — | unknown | unknown | unknown | unknown |
| getLyrics | `GET /rest/getLyrics` | native | supported | unknown | unknown | unknown | unknown |
| getLyricsBySongId | `GET /rest/getLyricsBySongId` | native | supported | unknown | unknown | unknown | unknown |
| .lrc sidecar | `.lrc` written next to a downloaded track | native | supported | unknown | unknown | unknown | unknown |

## Cross-provider aggregation (ADR-0034)

`getArtists`, `getAlbumArtists`, `getIndexes`, `search`/`search2`/`search3`
and `getAlbumList`/`getAlbumList2` share one participant set: every
enabled+loaded provider with `search_target: true` in configuration order,
plus the default provider always included in its registration-order position.
When no provider has `search_target: true`, the response falls back to the
default provider only; when no provider is loaded, the existing no-provider
behavior is kept (empty result or existing error envelope per endpoint).
Disabled or load-failed providers are not registered and are never called.
Participation is concurrent with each provider's existing per-provider
timeout through the existing metadata path (singleflight, negative cache,
circuit breaker unchanged). A provider that reports
`NotImplementedError`/`UnsupportedOperation` contributes an empty result;
timeouts, open circuit breakers and runtime errors are skipped with a warning
and partial results are returned with `status: ok`. When every participant
fails, the endpoint returns the existing Subsonic `status: failed` envelope
(code 0, HTTP 200) used for provider unavailability.

When one or more `musicFolderId` values are supplied to `search2`/`search3`
or `getAlbumList`/`getAlbumList2`, only matching registered providers (IDs
from `getMusicFolders`) participate; repeated values form a union, blank
values are ignored as absent, an unknown ID returns an empty `status: ok`
result, and a selected provider that cannot serve the endpoint contributes an
empty result. Legacy `/rest/search` does not declare `musicFolderId` and
keeps full aggregation.

- **Artists** (`getArtists`, `getAlbumArtists`, `getIndexes`): no
  cross-provider merging: same-name artists from different providers (or with
  different external IDs) remain separate entries with provider-qualified
  canonical IDs (`<provider>:artist:<external>`), and only exact duplicate
  canonical IDs are dropped (first occurrence wins). Ordering is by index
  letter (`#`, then `A`–`Z`), then casefolded artist name, then canonical ID.
  `getIndexes` skips failing providers with a warning and returns an empty
  index when all fail (no failed envelope).
- **Album lists** (`getAlbumList`, `getAlbumList2`): replace the old serial
  first-non-empty fallback. The same `size` and `offset` are forwarded to
  every participant; results are deduplicated by exact canonical album ID
  (first occurrence in participant order wins), then interleaved round-robin
  across participants in participant order (first item from participant 1,
  first from participant 2, ..., then second items, preserving each
  participant's item order), and truncated to `size` after interleaving.
  Single-participant results keep the provider's order unchanged.
  `type=random` merges each participant's random slice the same way. A
  non-default provider without
  `search_target: true` no longer contributes even if it overrides
  `get_album_list`. Pagination is exact for a single participant and
  approximate with several (same precedent as ADR-0026 search). `byYear`
  forwarding is per participant (see below). `getAlbumList2` `type=byGenre`
  filters the aggregated `alphabeticalByName` album list (see D-01); legacy
  `getAlbumList` `type=byGenre` stays an unconditional empty list and unknown
  types return code 10.
- **Search** (`search`, `search2`, `search3`): the default provider is now
  always included even when `search_target: false`, and with no search-target
  provider the default provider serves search instead of returning an empty
  result. Per-provider offsets and retry-once behavior are unchanged.
  Multi-participant results are interleaved round-robin across participants
  in participant order per type (songs, artists, albums) and truncated to the
  requested counts after interleaving; track dedupe stays first-occurrence-
  wins, and artists/albums are not deduplicated. Single-participant results
  keep the provider's order unchanged.

Response envelopes, JSON/XML formats and `.view` aliases are unchanged.

## Search offsets and album-list year filtering

`search3`/`search2` per-type offsets (`songOffset`, `artistOffset`,
`albumOffset`) and `getAlbumList`/`getAlbumList2` `byYear` bounds (`fromYear`,
`toYear`) are forwarded per participant only when that participant declares
the corresponding ADR-0026 capability (`SEARCH_OFFSETS` or
`ALBUM_LIST_BY_YEAR`). Providers without the capability keep the legacy
behavior for their slice: search returns the first page with `status: ok` and
offsets ignored, and `byYear` requests ignore the bounds. Clients must not
treat repeated search pages or unfiltered `byYear` results as complete data
unless the configured providers advertise the capability. `getAlbumList` and
`getAlbumList2` accept `type=highest` and forward it to each participant's
album list.

### D-01: `getGenres` and `byGenre`

`GET /rest/getGenres` is native (JSON, XML `f=xml`, and `.view`) and returns
`genres.genre[]` entries with `value`, `songCount`, and `albumCount`,
aggregated from the same ADR-0034 album-list path as the album list endpoints.
Albums without a genre are skipped, genres are grouped case-insensitively
(`casefold`), and entries are sorted by `albumCount` descending then
`value.casefold()` ascending. An empty library or no genres returns an empty
`genres.genre` envelope with HTTP 200; the endpoint is never relayed to an
upstream passthrough.

`getAlbumList2` with `type=byGenre` accepts the `genre` query parameter and
filters the aggregated `alphabeticalByName` album list (case-insensitive genre
match, title order preserved, then `offset`/`size` sliced). A missing, blank,
or unknown `genre` returns an empty album list (`status: ok`, `album: []`), an
intentional additive deviation. Legacy `getAlbumList` with `type=byGenre` keeps
the old behavior: an empty album list (`status: ok`, `album: []`) without
calling any provider. The legacy empty list is returned unconditionally — it
is not a `try`/`except` that would swallow real provider errors from `local`
or `subsonic_upstream`. Other list types (e.g. `byYear`, `newest`) still call
the participants with the ADR-0034 failure isolation: partial failures return
`status: ok`, and when every participant fails the endpoint returns the
existing `status: failed` envelope (code 0) instead of propagating a provider
`SubsonicError`.

| Client | Endpoint | subshim (server) | Note |
|---|---|---|---|
| Navidrome reference | `getAlbumList` `type=byGenre` | code=10 "Invalid album list type" | Navidrome rejects legacy byGenre |
| subshim | `getAlbumList` `type=byGenre` | ok, `album: []` | Intentional deviation: legacy endpoint keeps empty-list behavior |
| subshim | `getAlbumList2` `type=byGenre` without `genre` (or blank/unknown) | ok, `album: []` | Intentional additive deviation: missing/blank/unknown genre returns an empty list |

### D-02: `byYear` without `fromYear`/`toYear`

| Client | Endpoint | subshim (server) | Navidrome | Note |
|---|---|---|---|---|
| Navidrome reference | `getAlbumList2` `type=byYear` without `fromYear`/`toYear` | ok, 500 albums using defaults 2000..current year (CHANGELOG 1.0.2) | code=10 "missing parameter: fromYear" | Intentional compatibility deviation per CHANGELOG 1.0.2 |

### D-03: negative years

| Client | Endpoint | subshim (server) | Navidrome | Note |
|---|---|---|---|---|
| Navidrome reference | `type=byYear&fromYear=-1&toYear=2022` | code=10 "Invalid parameter fromYear: year must be non-negative" | ok, 10 albums | Intentional compatibility deviation per CHANGELOG 1.0.2 |

## `getMusicDirectory` stays single-provider

`getMusicDirectory` does not aggregate across providers and keeps its existing
single-provider routing: a provider-prefixed ID (`<provider>:...`) resolves to
that provider, an unprefixed ID resolves to the default provider, and provider
roots and virtual folders are provider-scoped
([ADR-0007](adr/0007-provider-selection.md) §1/§2,
[ADR-0035](adr/0035-virtual-provider-folders.md)). There is no global root ID
and no cross-provider directory merge; adding one would invent a
client-visible ID/routing contract and is not contract-safe without an
owner-approved change. The old wording in ADR-0007 §3 that mentions fan-out
for `search3`/`getMusicDirectory` is recorded as an open discrepancy and the
ADR is not edited here.

## Disc and non-primary covers

Disc and non-primary covers are unsupported/out of scope (ADR-0033 §4). The
core models, provider contract and response schema carry one `cover_url` per
entity and expose only a single primary `coverArt` ID; there is no disc-keyed
cover metadata or provider method. Supporting them would need an
owner-approved additive provider/cover contract and response-schema change;
no duck-typed hook or invented cover ID scheme is added.


## Similar-songs radio

`GET /rest/getSimilarSongs` and `GET /rest/getSimilarSongs2` (both with or
without the `.view` suffix) return the envelope field `similarSongs` /
`similarSongs2` respectively, each containing a `song` list of child entries.

- **Capability gating (ADR-0028)** — a provider that declares
  `ProviderFeature.SIMILAR_SONGS` and defines `get_similar_songs` on its own
  class returns its own list and **never** falls back to relay — even when it
  returns `[]` and an upstream is configured.
- **Relay fallback** — only a provider without the capability relays. Relay is
  passthrough per ADR-0027 with the ADR-0033 ID rewriting: when relaying to
  `subsonic_upstream`, the `subsonic_upstream:` provider prefix and the kind
  segment are stripped before the call, and response `song` entries are
  rewritten with the relaying `subsonic_upstream` prefix (`id`, `artistId`,
  `albumId` to `<subsonic_upstream>:<kind>:<external>`; `coverArt` to
  `<subsonic_upstream>:<artwork-id>` after ADR-0027 item 9 hashless
  normalization); other prefixes pass through unchanged.
- **No upstream, no capability** — empty envelope (`status: ok`, empty `song`
  list) with HTTP 200, not an error.
- **Formats** — JSON (`f=json`) and XML (`f=xml`) are both supported.

## Passthrough response normalization

Relayed `/rest/*` responses are passed through from the upstream except for
envelope identity fields, which are normalized to subshim:

- the upstream HTTP status, non-hop-by-hop headers, and every payload field
  (`status`, `version`, `openSubsonic`, `error`, song/artist/album data, IDs,
  booleans, numbers, string numbers, OpenSubsonic wrappers) pass through
  unchanged; Subshim does not re-serialize payload values;
- `type` is set to `subshim` and `serverVersion` is set to the installed
  subshim version on successful relayed responses (JSON `GET /rest/*` and XML
  `GET /rest/*.view`). Native endpoints already emit `type: subshim` and the
  installed `serverVersion`, so behavior is consistent across native and
  relayed endpoints;
- IDs stay the upstream's raw IDs (they are not rewritten to Subshim canonical
  IDs), except `getArtistInfo2`/`getAlbumInfo2` which translate canonical IDs
  to raw upstream IDs for the call and back in `similarArtist[]`, and legacy
  `getArtistInfo`/`getAlbumInfo` which are synthesized from Info2 with legacy
  wrapper keys and raw upstream `similarArtist[]` IDs (see
  [ADR-0027](adr/0027-subsonic-compatibility-fixes.md)), and except the
  `getSimilarSongs`/`getSimilarSongs2` relay fallback and `getTopSongs`, which
  rewrite `id`/`artistId`/`albumId` to
  `<subsonic_upstream>:<kind>:<external>` and `coverArt` to
  `<subsonic_upstream>:<artwork-id>`
  ([ADR-0033](adr/0033-unified-id-scheme.md));
- an upstream HTTP 200 carrying a `subsonic-response` with `status: failed`
  is forwarded unchanged (its `type`/`serverVersion` are already subshim's own
  when subshim produced them; upstream-owned failed envelopes keep their
  upstream identity but are wrapped by subshim's error handling).

Only failures are normalized: when the upstream is unreachable or returns
HTTP >= 400, Subshim returns its own Subsonic error envelope (with Subshim's
`version`/`serverVersion`). Clients that need Subshim-canonical IDs or field
shapes must use the native endpoints; relayed IDs are upstream-scoped except
where this section records a rewrite (`getArtistInfo2`/`getAlbumInfo2`, and
since ADR-0033 the `getSimilarSongs`/`getSimilarSongs2` relay fallback and
`getTopSongs`). Rewriting relayed bodies requires buffering and parsing those
endpoint responses; media streams and every other relayed response stay on
the ADR-0013 streaming contract.

Exception: optional relayed endpoints (`getArtistInfo2`, `getTopSongs`,
`getPodcasts`, `getNewestPodcasts`, `getVideos`, `getChatMessages`) return a
valid empty success envelope when the relay is disabled, the upstream is
unreachable, the breaker is open, or the upstream answers HTTP 5xx (or HTTP
410 Gone for the four media-collection endpoints). Auth errors, malformed
requests, other 4xx responses and non-optional endpoints keep the failure
envelope. See [subsonic-api.md](subsonic-api.md#optional-relayed-endpoints).

## Legend

| Value | Meaning |
|---|---|
| supported | Subshim implements and serves this endpoint (verified in `src/subshim/api/routers/`). |
| unknown | The repository does not contain data on this client's support for the feature. Not claimed either way. |
| native | Subshim serves the endpoint itself (one of the 35 natively implemented endpoints). |
| relayed | Subshim relays the endpoint to the configured Subsonic upstream; only applies when an upstream exists. |
| unsupported | Subshim neither implements nor relays the endpoint. |

## Authentication

| Method | Subshim |
|---|---|
| HTTP Basic Auth (`Authorization: Basic …`) | supported |
| Query params `u` + `p` (plaintext) | supported |
| Query params `u` + `p=enc:<hex>` (legacy hex-encoded UTF-8) | supported |
| Token `t` + salt `s` | supported (`u` + `t` + `s`, `t` = hex MD5 of password+salt) |

`p=enc:<hex>` accepts a case-insensitive `enc:` prefix and decodes the
remainder as UTF-8 hex for every `/rest` endpoint; malformed hex or UTF-8 is a
code 40 authentication failure. Token auth (`t` + `s`) takes precedence over
`p`, and Basic Auth passwords are literal. Token auth is the recommended
mechanism.

## Plugin API compatibility

Core declares `PLUGIN_API_VERSION = "1"` in `src/subshim/core/provider.py`, frozen as contract **plugin_api v1.0** as of subshim 0.4.0 and frozen under semantic versioning at subshim 1.0.0 (see docs/plugin-api/CHANGELOG.md). The mapping is `plugin_api v1.0 == PLUGIN_API_VERSION == "1"`; breaking changes require a major release and a new plugin_api major version, and no existing provider declaration changes.

Community providers declare compatibility in their package metadata via a
`Provides-Extra` extra named `subshim-plugin-api-<N>`, where `<N>` is the
declared plugin API version. Core reads this at discovery time without
importing the provider's code (isolation preserved).

| Declared `Provides-Extra` | Result |
|---|---|
| Exactly one `subshim-plugin-api-<PLUGIN_API_VERSION>` | Provider is loaded |
| Zero `subshim-plugin-api-*` extras | Provider is skipped (`no_plugin_api_extra`) |
| More than one `subshim-plugin-api-*` extra | Provider is skipped (`multiple_plugin_api_extra`) |
| `subshim-plugin-api-<N>` where `<N> != PLUGIN_API_VERSION` | Provider is skipped (`version_mismatch`) |
| Built-in provider (package `subshim`) | Loaded — compatible by definition, no version check |

A skipped provider is never imported, its code never runs, and startup
continues. The failure is reported as a warning, not a crash.

### `subshim plugins list` output

The `subshim plugins list` command reports discovered providers in a
`Providers` table:

| Name | ID | Source | Package version | Plugin API (declared / expected) | Status | Skip reason | Error | Capabilities |
|------|----|--------|-----------------|--------------------------------|--------|-------------|-------|--------------|
| local | local | subshim#local | <core-version> | — / 1 | loaded | — | — | search, get_track, ... |
| subsonic_upstream | subsonic_upstream | subshim#subsonic_upstream | <core-version> | — / 1 | loaded | — | — | search, get_track, ... |
| yandex | yandex | subshim-provider-yandex#yandex | 1.2.0 | 1 / 1 | loaded | — | — | search, get_track, ... |
| broken_provider | — | subshim-provider-broken#broken_provider | 0.1.0 | 1 / 1 | failed | load_failed | import error: No module named ... | — |
| unknown_provider | — | subshim-provider-unknown#unknown_provider | 0.1.0 | — / 1 | skipped | no_plugin_api_extra | — | — |

`Name` is the entry-point name, `ID` is the provider id after loading (`—`
before/without a loaded provider), `Source` is
`<distribution name>#<entry-point name>`, and `Package version` is the
distribution version (built-in providers show the core version).
`Plugin API (declared / expected)` shows the declared version and the core
`PLUGIN_API_VERSION`; built-in providers declare none, so it shows `— / 1`.
Status values: `loaded`, `failed`, `skipped`. `Skip reason` gives the reason
code (`no_plugin_api_extra`, `multiple_plugin_api_extra`, `version_mismatch`,
`no_config`, or `load_failed`/a capability-validation reason for failed
providers), `Error` holds the exception text for failed providers, and
`Capabilities` lists declared capabilities as comma-separated values (or `—`).

The command also prints an `Enrichers` table with the same first nine columns
(`Name`, `ID`, `Source`, `Package version`, `Plugin API (declared / expected)`,
`Status`, `Skip reason`, `Error`, `Capabilities`) plus `Priority` and
`Enabled`.

Contract source: [ADR 0011](adr/0011-plugin-system-contract.md).
