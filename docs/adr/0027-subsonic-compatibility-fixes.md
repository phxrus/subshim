# 0027 Subsonic Compatibility Fixes for 1.0.2

Status: Accepted

Date: 2026-12-21

Amended: 2026-12-27 (owner-approved legacy `getArtistInfo`/`getAlbumInfo` synthesis; item 160)
Amended: 2026-12-27 (ADR-0033 unified ID scheme: `getCoverArt` additionally
accepts `<provider>:<raw>` ids alongside `<provider>:<kind>:<id>` with the
resolution order in ADR-0033 decision 4; entity ids (`id`, `artistId`,
`albumId`) are rewritten to `<subsonic_upstream>:<kind>:<external>` and
`coverArt` to `<subsonic_upstream>:<artwork-id>` in the
getSimilarSongs/getSimilarSongs2 relay fallback and getTopSongs; new native
`getAlbumArtists` endpoint; 404/code 70 and plugin_api v1.0 / Subsonic 1.16.1
unchanged)

## Context

Item 47 is the tester report for subshim 1.0.1 with Feishin-web as the
Subsonic client and Navidrome 0.65.0 as the `subsonic_upstream` provider. The
report records eleven defects around `/rest/*` endpoints and the Subsonic
response format. The owner ordered a 1.0.2 patch release for the fixes. An
umbrella ADR is required because several fixes add `/rest` endpoints, add
Subsonic response fields, change an HTTP status contract, or change the
documented relay normalization contract (AGENTS.md section 2).

The affected contract documents are [docs/subsonic-api.md](../subsonic-api.md),
[docs/compatibility.md](../compatibility.md),
[ADR-0013](0013-deployment-modes-and-passthrough.md) (relay passthrough),
[ADR-0022](0022-guest-mode-and-getuser-endpoint.md) (native `getUser` and the
user object), and [ADR-0023](0023-subsonic-response-keys-and-artist-albums.md)
(endpoint-named keys and additive `Artist` fields). Item 4 touches the year
filtering contract already recorded by
[ADR-0026](0026-provider-search-offsets-and-year-filter.md).

### Contract constraints

- **plugin_api v1.0 stays untouched.** No existing `MusicProvider` ABC
  signature, `ProviderFeature` member, `CAPABILITY_METHOD_MAP` entry, frozen
  model field, `PLUGIN_API_VERSION` value or `subshim-plugin-api-1` handshake
  changes. No community provider needs a code change. Where an upstream value
  is needed by the core, the decision either uses the existing capabilities or
  an internal optional hook on the built-in `subsonic_upstream` provider; a
  formal additive plugin API capability would be a separate ADR.
- **Subsonic API version stays 1.16.1.** The response envelope `version`
  remains `1.16.1`.
- **Semver:** subshim 1.0.2 is a patch release. All `/rest` changes are
  additive or compatibility fixes; no existing successful response shape is
  removed and no existing request parameter changes meaning. The one HTTP
  status change is `getCoverArt` answering 404 instead of 200 for missing
  artwork, which is required by the OpenSubsonic cover-art clarification.
- **Docs-only change.** This PR adds only
  `docs/adr/0027-subsonic-compatibility-fixes.md`. It does not change code,
  tests, `docs/subsonic-api.md`, `docs/compatibility.md`, `CHANGELOG.md` or
  `docs/plugin-api/CHANGELOG.md`. Implementation follows in separate PRs after
  owner approval.

### Summary of decisions

| # | Defect | Proposed decision | Contract impact |
|---|---|---|---|
| 1 | `authenticate` missing | Add native `/rest/authenticate` and `.view` returning the `getUser` user object; invalid credentials code 40 | New `/rest` endpoint |
| 2 | `getCoverArt` missing artwork | Resolve canonical entity IDs to their cover-art ID; missing artwork answers HTTP 404 with error envelope code 70 | HTTP status change, new accepted ID forms |
| 3 | Artist list records lack fields | Add `coverArt`, `albumCount`, `roles`, `sortName`, `musicBrainzId`, `artistImageUrl` to all artist records; map upstream `getArtists` ArtistID3 fields | Additive response fields, add fields to `Artist` |
| 4 | `getAlbumList2` types and years | Add `highest` to the type whitelist; accept `fromYear`/`toYear` with defaults and reversed-range support; forwarding governed by ADR-0026 | New accepted list type and query parameters |
| 5 | `getArtistInfo2`/`getAlbumInfo2` and legacy `getArtistInfo`/`getAlbumInfo` IDs | Translate canonical `subsonic_upstream` IDs before the relay call; canonicalize `similarArtist[]` IDs for Info2, synthesize legacy `artistInfo`/`albumInfo` from Info2 with raw IDs | Relay request/response translation |
| 6 | Relayed envelope identity | Normalize `type: subshim` and `serverVersion: <installed version>` on all relayed Subsonic envelopes | Amends ADR-0013 passthrough contract |
| 7 | Relayed OpenSubsonic extensions | Serve `getOpenSubsonicExtensions` natively with only `songLyrics` v1; serve `getTranscodeDecision` (and `getTranscodeStream`) with a clean code 0 error | New native endpoints, feature-detection contract |
| 8 | `getIndexes.lastModified` hardcoded | Read the upstream last scan time (`getScanStatus.lastScan`) through an internal optional provider hook for both `getIndexes` and `getArtists` | Response value fix; no model change |
| 9 | Song `coverArt` format | Normalize song `coverArt` to hashless `mf-<id>` at the response boundary; accept both forms on `getCoverArt` | Response value normalization |
| 10 | `p=enc:<hex>` password | Support hex-encoded `enc:` password parameter in authentication | Authentication contract addition |
| 11 | `getTopSongs` without `artist` | No change; code 10 missing parameter is correct per spec | None |

## Decision

### 1. Native `authenticate` endpoint

#### Current behavior

Subshim has no native `/rest/authenticate` or `/rest/authenticate.view` route.
The request falls through to the relay catch-all, which forwards it to the
configured Navidrome upstream. Navidrome 0.65.0 does not implement
`authenticate` and answers HTTP 404, and the relay maps that to a Subsonic
failed envelope with code 70. The Feishin-web build under test calls
`GET /rest/authenticate.view` during login and requires a `user` object; login
therefore fails against subshim even though `ping` and `getUser` work.
`authenticate` is not part of the Subsonic 1.16.1 endpoint list; some newer
Feishin builds call `getUser.view` for login instead, which ADR-0022 already
serves natively. Both paths need to work.

#### Proposed behavior

Add native `GET /rest/authenticate` and `GET /rest/authenticate.view` to the
system router:

- Use the existing client authentication dependency (HTTP Basic, `u` + `p`,
  `u` + `t` + `s`, and the existing `auth.guest_mode` behaviour). The route
  never calls an upstream.
- On valid credentials, return HTTP 200 with the native subshim envelope
  (`status: ok`, `version: 1.16.1`, `type: subshim`,
  `serverVersion: <installed package version>`) and the same `user` object
  that `getUser` returns: `username`, `email`, `scrobblingEnabled`,
  `adminRole`, `settingsRole`, `downloadRole`, `uploadRole`, `playlistRole`,
  `coverArtRole`, `commentRole`, `podcastRole`, `shareRole`,
  `videoConversionRole`, and `folder: [1]`. Configured clients receive the
  existing full-role user; the synthetic guest user receives all roles
  `false` (`adminRole: false`).
- On invalid credentials, use the existing Subsonic error layer: HTTP 200
  with `status: failed` and `error.code: 40`, message `Invalid credentials`
  (missing credentials keep the existing `Authentication required` code 40
  envelope). No HTTP 401 JSON `detail` response is returned.
- Any `username` query parameter sent by Feishin alongside `u` is accepted as
  an unused query parameter, matching the existing credential extraction.
  No `username`-only alias is added unless the owner asks for it (open
  question).

#### Model and response-format additions

- New route contract: `/rest/authenticate` and `/rest/authenticate.view`.
- New response model `AuthenticateResponse(SubsonicResponseBase)` with
  `user: User`; it reuses the existing `User` model from `getUser` in
  `src/subshim/api/routers/system.py`. No new user fields are added and no
  `MusicProvider` or plugin API surface changes.

#### HTTP status change

New endpoint: HTTP 200 on success and HTTP 200 with a code 40 failed envelope
on authentication failure. The previous relayed behavior (upstream 404 mapped
to code 70) is removed for this path.

#### Client compatibility rationale

Feishin-web login reads `user.adminRole` and `user.username` from the
response; a code 70 envelope fails login. The user object matches the
Subsonic/OpenSubsonic `user` response and the existing native `getUser`
decision in ADR-0022. Implementing it locally also makes the endpoint
independent of whether an upstream implements `authenticate` and preserves
standalone mode.

#### Risks and compatibility

- plugin_api v1.0 is untouched; Subsonic API version stays 1.16.1; subshim is
  a patch (1.0.2).
- The endpoint shares `get_current_client` semantics, so guest mode applies
  to `authenticate` exactly as it does to `getUser`. Invalid credentials stay
  HTTP 200 error envelopes for client compatibility.
- `authenticate` is not a standard Subsonic 1.16.1 method; it is implemented
  because clients call it. Existing clients that use `getUser` or `ping` are
  unchanged.
- No new credentials or user metadata are exposed beyond what `getUser`
  already returns.

#### Test plan

- Unit/integration tests for `/rest/authenticate` and `.view` in JSON and XML:
  valid `u`+`p`, token `t`+`s`, Basic auth, guest mode off/on, missing and
  invalid credentials (code 40, HTTP 200 envelope), full-role vs guest role
  values, and an assertion that no upstream request is made.
- Add the endpoint to the API route smoke tests and conformance/smoke checks
  where native endpoints are enumerated.
- Live manual check: Feishin-web login against subshim 1.0.2 with a Navidrome
  0.65.0 upstream.

#### Out of scope

- User administration (`getUsers`, create/update/delete user), password
  changes, API-key authentication (`apiKey` parameter / `tokenInfo`), and
  adding OpenSubsonic `streamRole`/`jukeboxRole` fields to the user object
  (existing `getUser` shape is reused; open question).

### 2. `getCoverArt` missing artwork and canonical IDs

#### Current behavior

`GET /rest/getCoverArt` requires `id`. `StreamService.get_cover` splits the
provider prefix from the ID and passes the remainder to the provider's
`get_cover`. For raw upstream artwork IDs (`al-...`, `ar-...`, `mf-...`,
`pl-...`) this works. For canonical artist and album IDs such as
`subsonic_upstream:artist:<up>` and `subsonic_upstream:album:<up>` the
provider receives `artist:<up>` or `album:<up>`, which the upstream does not
recognise as an artwork ID; the request fails. The song form
(`subsonic_upstream:<song-id>`) already reaches the upstream as an ID the
upstream accepts.

When artwork is missing, unknown, or the upstream answers with a Subsonic
error envelope (for example code 70 `Artwork not found`), or the provider
returns `None` or raises `NotImplementedError`, `get_cover_art` raises a
`SubsonicError` with code 70. The global error handler renders that as HTTP
200 with a JSON error envelope. Feishin loads cover art through an image
request and treats an HTTP 200 JSON body as image bytes, producing broken
image blobs instead of its placeholder.

#### Proposed behavior

- **Accepted IDs:** Continue to accept raw upstream cover-art IDs unchanged
  (`ar-...`, `al-...`, `mf-...`, `pl-...`, with or without the upstream hash)
  and the existing song ID form. For canonical entity IDs of the selected
  provider (`<provider>:artist:<up>`, `<provider>:album:<up>`,
  `<provider>:song:<up>`, `<provider>:track:<up>`), resolve the entity through
  the provider (`get_artist`, `get_album`, `get_track`) and use the entity's
  `cover_url` as the artwork ID before calling the provider's `get_cover`.
  This handles both Navidrome's `ar-`/`al-`/`mf-` artwork IDs and upstreams
  whose artwork ID is not derivable from the entity ID; no per-request
  guessing of the upstream ID prefix is required. An unknown provider or a
  missing entity resolves to "no artwork".
- **Missing artwork:** Return **HTTP 404** with the Subsonic error envelope
  (`status: failed`, `error.code: 70`, message `Cover art not available`, or
  the upstream error message such as `Artwork not found` when an upstream
  error envelope supplied one) in the requested response format (JSON by
  default, XML with `f=xml`). This applies to `None`, `NotImplementedError`,
  upstream code 70, and upstream HTTP 404/410. The error body may remain the
  normal JSON envelope by default; format-aware rendering is recommended for
  consistency with other endpoints.
- **Other failures:** Authentication failures keep code 40; missing `id`
  keeps code 10; network failures and unexpected upstream errors keep the
  current HTTP 200 error envelope (code 0/70 as mapped today). Successful
  covers keep HTTP 200, `Content-Type`, `Content-Length` and the existing
  `Cache-Control: public, max-age=31536000` header.
- Extend `SubsonicError` internally with an optional `status_code` (default
  200) so the error layer can render a non-200 Subsonic envelope without
  changing the existing HTTP 200 default for all other errors.

#### Model and response-format additions

- No new Subsonic response fields or models. Error bodies use the existing
  `SubsonicErrorResponse` (`status`, `version`, `type`, `serverVersion`,
  `error`).
- Internal additions: optional `status_code` on `SubsonicError` and the
  canonical-ID-to-cover-URL resolution helper in `StreamService` (or a shared
  service helper) used before `provider.get_cover`.
- Documentation at implementation time: `docs/subsonic-api.md` cover-art
  section and deviations/compatibility notes mention canonical IDs and the
  404 contract.

#### HTTP status change

Yes: missing/unknown artwork changes from HTTP 200 with error envelope to
HTTP 404 with error envelope. Successful cover responses remain HTTP 200.

#### Client compatibility rationale

The OpenSubsonic cover-art clarification requires servers to answer HTTP 404
when the `id` does not match known artwork and recommends including a
Subsonic response with error code 70 in the body. Feishin and browser image
loaders treat a 404 as "no artwork" and show the placeholder; the previous
200 JSON body was decoded as image data and rendered as broken blobs. Raw IDs
remain accepted so existing clients and cached IDs keep working; canonical
IDs are needed because subshim's documented ID format is opaque
`<provider>:<entity_type>:<external_id>` and clients pass those IDs back.

#### Risks and compatibility

- plugin_api v1.0 is untouched (`MusicProvider.get_cover` keeps returning
  `bytes | None`; ID resolution stays in core). Subsonic API version stays
  1.16.1; subshim is a patch 1.0.2.
- The 404 status is a deliberate behavior contract change; clients that
  expected an HTTP 200 error envelope for `getCoverArt` must handle 404 (the
  standard and Feishin do).
- Resolving a canonical artist/album/song ID adds one upstream metadata call
  on a cover-cache miss (for example `getArtist` before `getCoverArt`).
  Successful covers are still cached; missing-artwork responses are not
  cached. Cache keys remain the requested cover ID, so canonical and raw IDs
  for the same artwork may occupy separate cache entries; unifying cache keys
  is out of scope for 1.0.2.
- Error paths that are not "not found" keep the existing HTTP 200 envelope so
  transient upstream failures do not look like permanent missing artwork.

#### Test plan

- Unit/integration tests for canonical artist, album, song and track IDs
  resolving to the provider's artwork ID and returning image bytes; raw IDs
  with and without the upstream hash passing through unchanged; unknown
  provider and missing entity/artwork returning HTTP 404 with code 70 in JSON
  and XML; upstream error envelope code 70 and HTTP 404/410 returning 404;
  network/unexpected errors keeping the existing envelope; successful headers
  unchanged; no upstream call for invalid credentials.
- Update existing cover-art tests that currently assert HTTP 200 for missing
  artwork and add acceptance tests in the Subsonic client compatibility suite
  (fake Navidrome upstream).
- Conformance: ensure the `getCoverArt` contract check and cover-art
  conformance tests still pass against the testkit fixtures.
- Live manual check: Feishin-web shows placeholders for missing artwork and
  loads canonical artist/album/song cover IDs against Navidrome 0.65.0.

#### Out of scope

- Server-side image scaling/`size` behavior, placeholder image generation,
  external image proxying, and cover-cache key or TTL redesign.
- Accepting arbitrary entity kinds other than artist/album/song/track.

### 3. Consistent artist records and artist fields

#### Current behavior

`Artist` in `src/subshim/core/models.py` has `id`, `provider`, `name`,
`genres`, `cover_url`, `album_count`, `track_count` and `albums`; it has no
fields for artist roles, sort name, MusicBrainz artist ID or artist image URL.
`to_artist` in `src/subshim/providers/subsonic/models.py` reads upstream `id`,
`name`, `coverArt` and the optional `album` list, derives `album_count` from
`len(albums)` and drops `albumCount`, `roles`, `sortName`, `musicBrainzId`
and `artistImageUrl`.

The Subsonic upstream provider's `get_all_artists` calls upstream
`getIndexes` only. Legacy `getIndexes` artist entries do not carry the
OpenSubsonic ArtistID3 optional fields, and when an artist list has no
`album` list the album count is reported as 0. The API `ArtistEntry` model
returns only `id` and `name` for `getIndexes`, `getArtists`, search results
and starred results, so `coverArt` and all metadata fields are missing from
those lists. `ArtistDetail` (`getArtist`) includes `coverArt`, `artistId`,
`albumCount` and `album`, but lacks `roles`, `sortName`, `musicBrainzId` and
`artistImageUrl`. The `directory` object returned by `getMusicDirectory` for
an artist has no artist fields. `getArtistInfo2` is relayed (see item 5), so
its `similarArtist[]` entries carry upstream IDs and only whatever fields the
upstream returned; after item 5 they must also carry canonical IDs and the
consistent artist fields.

Feishin's artist browser reads `artist.roles` for its role filter (`getRoles`
collects roles from `getArtists`, `getArtistList` filters
`artist.roles.includes(role)`), `albumCount` for sorting, `coverArt` and
`artistImageUrl` for images, and `getArtistInfo2.similarArtist[].coverArt`
with an ID fallback for similar artists. It renders no role choices and
cannot filter artists when the fields are absent.

#### Proposed behavior

- Extend `Artist` additively with four optional fields (internal names and
  Subsonic response keys):

  | Internal `Artist` field | Subsonic response key | Type | Default |
  |---|---|---|---|
  | `roles` | `roles` | `list[str] \| None` | `None` (omitted when unknown) |
  | `sort_name` | `sortName` | `str \| None` | `None` (omitted when unknown) |
  | `musicbrainz_id` | `musicBrainzId` | `str \| None` | `None` (omitted when unknown) |
  | `artist_image_url` | `artistImageUrl` | `str \| None` | `None` (omitted when unknown) |

  `cover_url` and `album_count` already exist. These are derived metadata
  fields: they are not persisted in SQLite and no migration is required.
- Include the full artist field set consistently in every artist record:
  `id`, `name`, `coverArt`, `albumCount`, `roles`, `sortName`,
  `musicBrainzId` and `artistImageUrl`:
  - `getIndexes` (`indexes.index[].artist[]`), `getArtists`
    (`artists.index[].artist[]`), `search`/`search2`/`search3` artist arrays,
    and starred artist arrays (`getStarred`/`getStarred2`).
  - `getArtist` (`artist` object), which already returns `coverArt` and
    `artistId`; add `roles`, `sortName`, `musicBrainzId` and
    `artistImageUrl`.
  - `getMusicDirectory` when the requested `id` is an artist: the
    `directory` object carries `coverArt`, `albumCount`, `roles`, `sortName`,
    `musicBrainzId` and `artistImageUrl` in addition to its existing fields.
    Album and root directories omit these artist-only fields (open question
    whether root artist child entries should also expose them).
  - `getArtistInfo2` `similarArtist[]` entries: after canonical ID mapping
    (item 5), include the same fields with canonical `id` and `coverArt`
    when the upstream supplied it.
- `albumCount` is always emitted as an integer (default `0`), matching the
  existing `ArtistDetail` behavior and Feishin's use of it; the optional
  metadata fields are omitted when the provider has no value instead of being
  emitted as empty strings or empty arrays. This avoids making Feishin treat
  a role-less provider as a provider with an empty role list (its filter
  checks `!artist.roles || artist.roles.includes(role)`).
- Update the Subsonic upstream provider mapping:
  - `SubsonicAPI` gains an upstream `getArtists` call; `get_all_artists`
    prefers upstream `getArtists` (ArtistID3 entries that carry the optional
    fields) and falls back to `getIndexes` if `getArtists` is unsupported or
    fails. Do not make per-artist `getArtist` calls in list paths.
  - `to_artist` maps upstream `albumCount` (including when no `album` list is
    present), `roles`, `sortName`, `musicBrainzId` and `artistImageUrl`. A
    malformed or absent optional field maps to `None`; a malformed
    `albumCount` falls back to the album-list length.
  - The local provider derives `roles` (`albumartist`, and `artist` when the
    artist also has track entries, plus `maincredit`, matching Navidrome's
    vocabulary) and `sortName` from the scanned folder data; other providers
    that supply no metadata emit `albumCount` and omit the optional fields.
- Update `artist_entry_from_artist`, the `getArtist` handler, directory
  serialization and the `similarArtist` relay transform to map the new
  `Artist` fields.

#### Model and response-format additions

- `core.models.Artist`: `roles: list[str] | None = None`,
  `sort_name: str | None = None`, `musicbrainz_id: str | None = None`,
  `artist_image_url: str | None = None` (all additive, optional, not frozen
  by plugin_api v1.0; ADR-0023 set the precedent for additive `Artist`
  fields).
- `core.models.Directory`: `album_count: int | None = None`,
  `roles: list[str] | None = None`, `sort_name: str | None = None`,
  `musicbrainz_id: str | None = None`, `artist_image_url: str | None = None`.
- API models:
  - `ArtistEntry` gains `coverArt: str | None = None`,
    `albumCount: int | None = None` (mapped from `artist.album_count`, so
    emitted as `0` by default), `roles: list[str] | None = None`,
    `sortName: str | None = None`, `musicBrainzId: str | None = None`,
    `artistImageUrl: str | None = None`.
  - `ArtistDetail` gains `roles`, `sortName`, `musicBrainzId`,
    `artistImageUrl` (all `None` by default; `coverArt`, `artistId`,
    `albumCount` and `album` already exist).
  - `Directory` gains `coverArt`, `albumCount`, `roles`, `sortName`,
    `musicBrainzId`, `artistImageUrl` (optional; only populated for artist
    directories).
- No `MusicProvider` ABC or plugin API model changes; no SQLite schema
  change.

#### HTTP status change

None. `getArtist` not-found keeps code 70; list endpoints keep HTTP 200
`status: ok` and omit unavailable optional fields.

#### Client compatibility rationale

The OpenSubsonic ArtistID3 response adds `musicBrainzId`, `sortName`,
`roles` (and `disambiguation`, out of scope here) and retains `coverArt`,
`albumCount` and `artistImageUrl`. The OpenSubsonic note says a server that
supports a field should return a default value when it has no data; this
decision returns `albumCount: 0` always and omits optional fields only where
the provider has no metadata, preserving Feishin's role-filter fallback.
Preferring upstream `getArtists` over legacy `getIndexes` gives the ID3
metadata without an N+1 `getArtist` request per artist. The fields are
additive; clients that ignore unknown JSON keys or XML elements are
unaffected.

#### Risks and compatibility

- plugin_api v1.0 is untouched (no ABC, `ProviderFeature`, capability map or
  frozen `Track`/`SearchResult` field changes); Subsonic API version stays
  1.16.1; subshim is a patch 1.0.2.
- Adding keys changes exact-dict assertions in existing tests (for example
  `getIndexes` minimal entries now include `albumCount: 0`); tests must be
  updated with the implementation.
- An upstream that does not implement `getArtists` falls back to `getIndexes`
  and may omit roles/sortName/MusicBrainz fields; fields remain absent rather
  than fabricated. XML serialization of list-valued `roles` needs a
  format-aware test.
- No per-artist upstream call is added to list endpoints, but switching
  `get_all_artists` to upstream `getArtists` is one extra capability check in
  the existing flow.

#### Test plan

- Unit tests for `to_artist` with all fields present, absent, malformed
  `albumCount`/`roles`, and legacy payloads.
- API tests for `getIndexes`, `getArtists`, `search3`/`search2`/`search`,
  `getStarred`/`getStarred2`, `getArtist`, and `getMusicDirectory` for an
  artist: JSON and XML, full metadata present, minimal fields omitted except
  `albumCount: 0`, canonical IDs preserved.
- Local provider tests for derived roles and sort name; Subsonic client
  compatibility tests proving no N+1 `getArtist` call and that upstream
  `getArtists` metadata reaches list responses; fallback to `getIndexes`.
- Conformance: provider capabilities/conformance unchanged; run the API test
  suite and conformance selector.
- Live manual check: Feishin-web artist list, role filter choices, sort by
  album count, artist image, and similar artists against Navidrome 0.65.0.

#### Out of scope

- `disambiguation`, `starred`, `userRating` and `averageRating` artist
  fields (not in the report), artist participation albums, and storing
  artist metadata in SQLite or a migration.
- Refetching `getArtist` per item in list endpoints.
- Populating the new fields on root music-folder child entries if that is
  later requested (open question).

### 4. `getAlbumList2`: `highest` type and `byYear` bounds

#### Current behavior

`ALBUM_LIST_TYPES` in `src/subshim/api/routers/albums.py` contains `newest`,
`random`, `frequent`, `recent`, `alphabeticalByName`, `alphabeticalByArtist`,
`starred` and `byYear`, but not `highest`. Both `getAlbumList` and
`getAlbumList2` reject `type=highest` before calling the provider with a
Subsonic error envelope code 10 (`Invalid album list type: highest`), even
though Navidrome supports it. `byGenre` is also absent and stays out of scope.

The two routes declare only `type`, `size`, `offset` and `musicFolderId`;
`fromYear` and `toYear` query parameters are ignored by FastAPI. The service
calls `provider.get_album_list("byYear", size=size, offset=offset)`, and
`SubsonicAPI.get_album_list2` sends only `type`, `size` and `offset` upstream.
Navidrome's `getAlbumList2` requires both bounds for `byYear`, so clients that
send a valid `byYear` request (or omit a bound) fail with an upstream
`missing parameter: 'fromYear'` error.

ADR-0026 records the provider contract for forwarding year bounds
(`ProviderFeature.ALBUM_LIST_BY_YEAR`, `MusicProvider.get_album_list_by_year`
and `SubsonicAPI.get_album_list2(..., from_year, to_year)`). Its core contract
PR is in review and its core HTTP/service wiring and `subsonic_upstream`
provider PRs are the next stages.

#### Proposed behavior

- Add `"highest"` to the `getAlbumList`/`getAlbumList2` type whitelist in
  1.0.2. `subsonic_upstream` forwards the type string upstream; providers that
  do not support it keep returning an empty list as they do for other
  unsupported list types. This fix is independent of ADR-0026.
- Add optional `fromYear` and `toYear` integer query parameters to both
  routes. Scope the SQL/service/provider forwarding to the ADR-0026 extension;
  this ADR records the HTTP-layer contract:
  - **Defaults:** when `type=byYear` and `fromYear` is omitted, use `2000`;
    when `toYear` is omitted, use the current UTC year at request time. Fill
    both bounds before calling the provider so Navidrome receives both
    required parameters. Values supplied by the client, including `0`, are
    passed through unchanged.
  - **Reversed ranges:** do not reject `fromYear > toYear` and do not clamp
    it. The OpenSubsonic `getAlbumList`/`getAlbumList2` specification states
    that a reversed range returns a reverse chronological list, and Feishin
    deliberately sends `fromYear=<current year>, toYear=0` for descending
    year sort. Enforcing `fromYear <= toYear` would break that client.
  - **Validation:** non-integer values are rejected by request validation
    with Subsonic code 10; negative years return code 10; `0` is allowed as
    an open lower bound because existing clients use it. When `type !=
    byYear`, `fromYear`/`toYear` are ignored rather than rejected (ADR-0026
    open question recommendation; some clients send them with other types).
  - **Forwarding gating:** when the provider declares
    `ProviderFeature.ALBUM_LIST_BY_YEAR`, call
    `provider.get_album_list_by_year(from_year=..., to_year=..., size=size,
    offset=offset)`; otherwise call the existing
    `get_album_list("byYear", ...)` and ignore the bounds (ADR-0026 fallback).
    On `subsonic_upstream`, the API client forwards `fromYear`/`toYear` only
    when not `None`; because the route fills defaults for `byYear`, both are
    concrete values on that path.
  - **Ordering/interim state:** if ADR-0026 core wiring and the
    `subsonic_upstream` provider PR land before the 1.0.2 cut, include full
    `byYear` forwarding in 1.0.2. If they have not landed when 1.0.2 is cut,
    1.0.2 can ship `highest` and the route parameter contract only; the
    `byYear` forwarding fix then follows with ADR-0026 and is documented as
    pending in the 1.0.2 release notes. Do not claim `byYear` bounds are fixed
    in a release that lacks the provider forwarding.

#### Model and response-format additions

- No new response models or fields; `albumList`/`albumList2` keys and album
  entry shapes stay as recorded in ADR-0023.
- New request query parameters on `/rest/getAlbumList` and
  `/rest/getAlbumList2`: `fromYear` (optional integer), `toYear` (optional
  integer). New accepted `type` value: `highest`.

#### HTTP status change

None. Invalid types or invalid/missing parameters keep HTTP 200 Subsonic
error envelopes with code 10; successful requests keep HTTP 200
`status: ok`.

#### Client compatibility rationale

`highest` is a standard Subsonic `getAlbumList`/`getAlbumList2` type and is
supported by Navidrome; rejecting it breaks clients that request
highest-rated albums. The Subsonic/OpenSubsonic `byYear` parameters are
`fromYear` and `toYear`; OpenSubsonic documents them as required for
`byYear` and specifies reversed-range ordering, while Feishin computes both
bounds (including reversed and `0` bounds) for its year sort. Applying
defaults prevents upstream missing-parameter failures for older clients that
omit a bound without breaking Feishin's explicit values.

#### Risks and compatibility

- plugin_api v1.0 is untouched by this ADR; the provider extension is the
  additive ADR-0026 contract (its own PR and guard/changelog changes,
  `PLUGIN_API_VERSION` stays `"1"`). Subsonic API version stays 1.16.1;
  subshim is a patch 1.0.2.
- Accepting and ignoring year bounds when the provider does not declare
  `ALBUM_LIST_BY_YEAR` matches ADR-0026's fallback; clients cannot distinguish
  an ignored bound from an empty result, so docs must state the limitation
  until the provider PR lands.
- Defaults of 2000/current year are a tolerance choice; a library with albums
  before 2000 requested with omitted bounds will not include those albums.
  Clients that need the full range should send explicit bounds (Feishin and
  the OpenSubsonic examples do).
- `size` clamping (Navidrome caps at 500), `byGenre`, `musicFolderId`
  filtering, and `X-Total-Count` are unchanged.

#### Test plan

- Route tests for `highest` on `getAlbumList`/`getAlbumList2` in JSON and XML,
  confirming the provider receives `highest`.
- Route tests for `fromYear`/`toYear` with a capability-declaring fake
  provider: both bounds forwarded, defaults 2000/current year applied when
  absent, explicit values (including `0` and reversed bounds) passed through,
  `type != byYear` ignores bounds, negative/non-integer values return code 10,
  and fallback to `get_album_list` when the capability is not declared.
- Subsonic upstream provider tests for query-parameter forwarding (in the
  ADR-0026 provider PR) and acceptance with a fake Navidrome upstream that
  implements year filtering; conformance fixture update if the provider
  declares the ADR-0026 capability.
- Live manual check: Feishin-web album year sort (ascending and descending)
  against Navidrome 0.65.0 upstream after the ADR-0026 provider PR lands.

#### Out of scope

- `byGenre`, `musicFolderId` filtering on native album lists, `size` clamping,
  `X-Total-Count` response headers, and multi-provider album-list merging.
- Changing `MusicProvider.get_album_list` signature or any plugin API surface
  beyond ADR-0026.

### 5. `getArtistInfo2`/`getAlbumInfo2` canonical IDs and legacy info synthesis

#### Current behavior

`getArtistInfo2` and `getAlbumInfo2` are not native endpoints; the relay
catch-all forwards their query strings to the configured Navidrome upstream
(standalone replaces client credentials with upstream credentials and keeps
other parameters). Native browse endpoints return canonical subshim IDs such
as `subsonic_upstream:artist:ar-1` and `subsonic_upstream:album:al-1`, and
Feishin passes those IDs back to `getArtistInfo2`/`getAlbumInfo2`. Navidrome
does not recognise the provider and entity-kind prefix and returns code 70
`data not found`. Raw upstream IDs (`ar-1`, `al-1`) work because the upstream
recognises them directly. The relayed `getArtistInfo2` response carries
`similarArtist[]` entries with raw upstream IDs, and the envelope identity is
the upstream's (`type: navidrome`, `serverVersion: 0.65.0 (b2debbb3)`; see
item 6). `getAlbumInfo2` has no ID-bearing entries beyond the request `id`;
its response contains album-info fields and image URLs.

The legacy `getArtistInfo` and `getAlbumInfo` endpoints are relayed too. On
the 1.6.0 deployment they return upstream code 70 `data not found` for
canonical subshim IDs because `_INFO_ENDPOINTS` only covers the Info2 names;
the upstream receives the unmodified provider-prefixed `id`.

#### Proposed behavior

Keep the endpoints on the relay path (no new provider ABC methods) and add
endpoint-specific translation in the API/relay layer for the relayed
`subsonic_upstream` provider:

- **Request ID translation:** before calling the upstream, if the `id` query
  parameter has a canonical subshim form for the relayed provider, rewrite
  it to the raw upstream id:
  - `subsonic_upstream:artist:<up>` -> `<up>`
  - `subsonic_upstream:album:<up>` -> `<up>`
  - `subsonic_upstream:song:<up>` / `subsonic_upstream:track:<up>` -> `<up>`
  - `subsonic_upstream:<up>` -> `<up>`
  Raw upstream IDs and other provider prefixes pass through unchanged. The
  mapping applies in both `standalone` and `gateway` modes.
- **`getArtistInfo2` response translation:** for a successful JSON or XML
  Subsonic envelope, rewrite each `artistInfo2.similarArtist[]` entry:
  - `id`: convert a raw upstream artist ID to canonical
    `subsonic_upstream:artist:<up>`. Leave the `-1` sentinel (used by
    Navidrome for artists not in the library) and already-canonical IDs
    unchanged; omit mapping when the id is empty.
  - `coverArt`: preserve the upstream value when non-empty. When the upstream
    omits it or returns an empty string, omit the key so Feishin and other
    clients fall back to `String(artist.id)`; that canonical ID is resolved
    to artwork by item 2's `getCoverArt` mapping.
  - Preserve `name`, `albumCount`, `roles`, `sortName`, `musicBrainzId`,
    `artistImageUrl`, `starred` and `userRating` when the upstream supplies
    them; omit absent optional fields consistently with item 3.
  - Preserve any additional upstream fields and values verbatim.
- **`getAlbumInfo2` response translation:** no nested IDs are rewritten;
  preserve `musicBrainzId`, `notes`, image URLs and other upstream fields.
  The envelope is normalized by item 6.
- **Serialization:** apply the envelope identity normalization (item 6) and
  the `similarArtist` rewrite in one parse/serialize pass for JSON or XML;
  preserve XML namespaces and attribute-vs-child-element structure.

#### Legacy endpoint synthesis (owner-approved amendment, 2026-12-27)

The owner approved serving legacy `getArtistInfo` and `getAlbumInfo` by
synthesizing them from the upstream Info2 responses instead of leaving them
out of scope:

- **Request routing:** map legacy `getArtistInfo` / `getAlbumInfo` (and their
  `.view` forms) to upstream `getArtistInfo2` / `getAlbumInfo2`, preserving
  the `.view` suffix, query/body, and credentials. Apply the same canonical
  `id` translation as for Info2.
- **Legacy response keys/fields:** on a successful JSON or XML response,
  rename the Info2 `artistInfo2` wrapper to `artistInfo` (and normalize
  `albumInfo2` to `albumInfo` if an upstream emits it). Preserve the base
  `artistInfo` fields (`biography`, `musicBrainzId`, `lastFmUrl`,
  `smallImageUrl`, `mediumImageUrl`, `largeImageUrl`) and `albumInfo` fields
  (`notes`, `musicBrainzId`, `lastFmUrl`, image URLs) with their legacy names;
  preserve nested `similarArtist[]` fields and omit empty `coverArt`.
- **ID canonicalization:** legacy non-ID3 responses use raw upstream IDs.
  Convert any provider-prefixed `similarArtist[].id` back to the raw upstream
  ID (`subsonic_upstream:artist:<up>` -> `<up>`) and leave `-1`, empty and
  other IDs unchanged; never leak a `subsonic_upstream:` prefix into a legacy
  response. Info2 response canonicalization stays unchanged.
- **Errors:** failed/error envelopes (including unknown-ID code 70) are not
  synthesized or masked; they keep their status/error code and normalized
  envelope identity.
- **Serialization:** preserve JSON/XML structure and XML namespaces in the
  same way as Info2 translation.

#### Model and response-format additions

- No new native Pydantic response models are required if the relay transform
  operates on the parsed envelope; the response contract for
  `artistInfo2.similarArtist[]` entries is the ArtistID3-shaped field set
  from item 3: `id` (canonical), `name`, optional `coverArt`, `albumCount`,
  `roles`, `sortName`, `musicBrainzId`, `artistImageUrl`, `starred`,
  `userRating`, plus any upstream extras. `getAlbumInfo2` keeps the
  OpenSubsonic `albumInfo` shape (`notes`, `musicBrainzId`, `smallImageUrl`,
  `mediumImageUrl`, `largeImageUrl`, `lastFmUrl` where present).
- `docs/compatibility.md` stays `relayed` for these two endpoints, with a
  note that canonical `subsonic_upstream` IDs are translated and the envelope
  identity is normalized.

#### HTTP status change

None. Successful info responses stay HTTP 200; canonical IDs that the
upstream still cannot resolve return the upstream code 70 envelope (now with
the normalized subshim envelope identity).

#### Client compatibility rationale

Subshim documents its IDs as opaque
`<provider>:<entity_type>:<external_id>` strings that clients pass back
unchanged; clients cannot know to strip the prefix before calling an info
endpoint. `getArtistInfo2` returns `similarArtist` as ArtistID3 objects with
`id` and optional `coverArt` per OpenSubsonic; Feishin uses
`artist.coverArt ?? String(artist.id)` as the image ID and canonical IDs for
navigation. Raw upstream IDs remain accepted for compatibility with clients
that obtained them from relayed endpoints.

#### Risks and compatibility

- plugin_api v1.0 is untouched; Subsonic API version stays 1.16.1; subshim is
  a patch 1.0.2.
- Clients that previously compared `similarArtist[].id` against raw upstream
  IDs will now see canonical subshim IDs; native subshim endpoints already
  use canonical IDs and clients should treat IDs as opaque. Raw request IDs
  still work.
- Parsing and re-serializing these relayed responses changes envelope
  identity (item 6) and buffering behavior (small metadata responses only).
- Legacy non-ID3 `getArtistInfo` and `getAlbumInfo` now accept canonical
  `subsonic_upstream` IDs and return synthesized legacy envelopes from Info2
  (raw upstream IDs in `similarArtist[]`); failed upstream responses such as
  code 70 still pass through as errors.
- Image URLs returned by the upstream (`smallImageUrl`, `mediumImageUrl`,
  `largeImageUrl`, `artistImageUrl`) are preserved and are not proxied by
  subshim.

#### Test plan

- Relay tests with a fake upstream for both endpoints in JSON and XML:
  canonical artist, album, song and track request IDs are sent upstream as
  raw IDs; raw IDs pass through; other provider prefixes pass through;
  `getArtistInfo2.similarArtist[]` IDs become canonical, `-1` stays `-1`,
  `coverArt` is preserved when present and omitted when empty, metadata
  fields are retained; `getAlbumInfo2` fields are retained; upstream code 70
  becomes a normalized code 70 envelope.
- Shared tests for XML namespace/attribute preservation and standalone vs
  gateway query handling; no provider ABC mocks needed.
- Legacy tests for both endpoints in JSON and XML: requests reach Info2 with
  `.view` preserved and canonical IDs translated to raw; `artistInfo` wrapper
  and `albumInfo` key are returned with raw `similarArtist[]` IDs and preserved
  fields; unknown IDs keep code 70.
- Conformance remains green; add the relay compatibility tests to the
  Subsonic client compat suite.
- Live manual check: Feishin-web artist info and similar-artist navigation
  against Navidrome 0.65.0 upstream using canonical IDs.

#### Out of scope

- Making these endpoints native or adding provider ABC methods for
  `getArtistInfo2`/`getAlbumInfo2`.
- External image URL proxying, Last.fm provider behavior, and `includeNotPresent`
  semantics beyond passing the parameter through (legacy non-ID3
  `getArtistInfo`/`getAlbumInfo` mapping is in scope under the 2026-12-27
  amendment above).

### 6. Normalize the envelope identity on all paths

#### Current behavior

Native endpoints (and relay error paths that render
`SubsonicErrorResponse`) return the subshim envelope with `type: subshim` and
`serverVersion` equal to the installed package version. The relay success
path streams upstream bytes unchanged. Relayed endpoints such as
`getScanStatus`, `getArtistInfo2` and `getOpenSubsonicExtensions` therefore
return the upstream envelope with `type: navidrome` and
`serverVersion: 0.65.0 (b2debbb3)`. [docs/compatibility.md](../compatibility.md)
documents this as intended under ADR-0013 and the relay tests assert
byte-for-byte passthrough of all values including the envelope identity.

#### Proposed behavior

Normalize the Subsonic envelope identity on every relayed response path:

- For a relayed `2xx` response whose content type is JSON or XML and whose
  body parses as a Subsonic envelope (`subsonic-response` / JSON key or XML
  root), set `type` to `subshim` and `serverVersion` to the installed
  `subshim` package version (`subshim.__version__`, the same value used by
  `SubsonicResponseBase`). Preserve `status`, `version` (expected `1.16.1`),
  `openSubsonic` if present, `error` if present, and all payload values and
  types except the endpoint-specific rewrites in item 5.
- JSON: parse, replace the two envelope fields, and encode UTF-8 JSON. XML:
  parse, update the `type` and `serverVersion` attributes when the upstream
  envelope uses attributes, or the corresponding child elements when it uses
  child elements, preserving namespaces and all other parts of the document.
- Preserve the upstream HTTP status code and headers, except recompute
  `Content-Length` when the body is re-serialized; keep `Content-Type`
  unchanged.
- Buffer only JSON/XML envelope responses for parsing, bounded by the
  existing `server.max_request_size` limit. Non-JSON/non-XML bodies (binary
  or plain text) and responses that do not parse as a Subsonic envelope keep
  streaming through unchanged. A malformed or oversized body is passed
  through unchanged with a warning rather than dropping the payload; no
  response-size configuration key is added in 1.0.2.
- Relay failure paths (upstream HTTP >= 400, network errors, timeouts)
  already render the native subshim error envelope; keep that and verify they
  carry `type: subshim` and the installed `serverVersion`.
- `getOpenSubsonicExtensions` and the transcode endpoints become native in
  item 7 and no longer use the relay path. `getArtistInfo2`/`getAlbumInfo2`
  use the shared normalization pass from item 5.
- At implementation time, revise the "Passthrough response normalization"
  section in `docs/compatibility.md`, update the ADR-0013 revision history,
  and update the relay test that currently requires envelope values to pass
  through unchanged.

#### Model and response-format additions

- No new response fields; `SubsonicResponseBase` already defines `type` and
  `serverVersion`. The envelope identity becomes consistent for all `/rest`
  responses.

#### HTTP status change

None. Upstream success statuses and relay error status mappings are
preserved; only envelope fields and the recomputed `Content-Length` change
for re-serialized responses.

#### Client compatibility rationale

The Subsonic/OpenSubsonic response envelope identifies the server with
`type` and `serverVersion`; subshim's own documentation states `type` is
`subshim`. Clients that inspect the server identity or cache by
server/version otherwise treat relayed responses as a Navidrome server and
may enable or display the wrong server behavior. ADR-0013's passthrough rule
was written for exact byte forwarding; this decision keeps payload values and
IDs untouched for generic relayed endpoints while centralizing the server
identity contract.

#### Risks and compatibility

- This changes the ADR-0013 relay contract from byte-for-byte forwarding to
  "payload passthrough with normalized envelope identity and documented
  endpoint-specific ID rewrites"; review and document the amendment in
  ADR-0013 at implementation time.
- Buffering JSON/XML envelopes changes memory/latency characteristics for
  metadata responses; media streams and non-envelope bodies keep streaming.
  JSON whitespace/key order and XML serialization (namespace prefixes,
  attribute ordering, self-closing elements) may change although parsed
  values are preserved; XML tests must cover namespaces and both attribute
  and child-element envelope styles.
- plugin_api v1.0 is untouched; Subsonic API version stays 1.16.1; subshim is
  a patch 1.0.2.
- `openSubsonic` is preserved from the upstream rather than added to native
  envelopes; whether native envelopes should advertise `openSubsonic: true`
  globally is an open question for the owner.

#### Test plan

- Relay unit tests for JSON and XML success envelopes: `type` becomes
  `subshim`, `serverVersion` matches the installed package version, `version`
  and payload values are preserved, status and headers are preserved and
  `Content-Length` matches the rewritten body.
- XML tests for namespace handling and attribute-vs-child-element envelopes;
  tests for non-envelope JSON/plain/binary bodies staying unchanged and
  malformed/oversized bodies passing through with a warning.
- Error-path tests confirming upstream >= 400 and transport failures return
  the native subshim envelope; acceptance tests for the remaining relayed
  endpoints (`getScanStatus`, `getShares`, `getBookmarks`, `getPlayQueue`,
  `getTopSongs`, `getSimilarSongs2`).
- Update `tests/test_relay.py::test_passthrough_values_are_not_normalized` and
  `docs/compatibility.md` in the implementation PR; run conformance and
  smoke tests.
- Live manual check: `curl` and Feishin against subshim with Navidrome 0.65.0
  upstream show `type: subshim` and `serverVersion: 1.0.2` on relayed
  endpoints.

#### Out of scope

- Normalizing any payload values other than the item 5 `similarArtist` ID
  and field rewrite; converting booleans/string numbers or JSON<->XML;
  rewriting IDs in other relayed endpoints; changing relay request streaming
  or credential rewriting; adding a response-size configuration option.

### 7. OpenSubsonic extensions and transcode endpoints

#### Current behavior

`getOpenSubsonicExtensions` is relayed to Navidrome and returns Navidrome's
extension list (`transcoding`, `formPost`, `indexBasedQueue`,
`playbackReport`, `apiKeyAuthentication`, `sonicSimilarity` when active,
`songLyrics`, `topSongsByArtistId`, `transcodeOffset`, ...). Subshim does
not implement most of those features locally: API-key authentication is
absent, form POST is only accepted by playlist create/update, queue-by-index
and playback-report endpoints are not native, sonic similarity is not
implemented, and transcoding is not implemented. Native
`getLyricsBySongId` supports structured lyrics (`songLyrics` v1); it does
not implement `enhanced` word timing/translations (`songLyrics` v2).

Feishin calls `getOpenSubsonicExtensions` and enables features from the
advertised names. Presence of `transcoding` makes Feishin call
`getTranscodeDecision` (POST JSON). `getTranscodeDecision` is also relayed;
the observed flow fails with upstream HTTP 405 mapped by the relay to a
Subsonic error envelope code 0 (`Upstream returned HTTP 405`). The
OpenSubsonic specification also requires `getOpenSubsonicExtensions` to be
publicly accessible, while the relay does not authenticate local clients.

#### Proposed behavior

- Add native `GET /rest/getOpenSubsonicExtensions` and
  `GET /rest/getOpenSubsonicExtensions.view`:
  - No local authentication dependency; the endpoint is publicly accessible
    per OpenSubsonic even if invalid or absent credentials are sent.
  - Return the native subshim envelope with `openSubsonicExtensions`:
    `[{"name": "songLyrics", "versions": [1]}]`. `songLyrics` v1 is the only
    OpenSubsonic extension subshim implements locally; do not advertise
    `transcoding`, `formPost`, `indexBasedQueue`, `playbackReport`,
    `apiKeyAuthentication`, `sonicSimilarity`, `topSongsByArtistId`,
    `transcodeOffset` or `songLyrics` v2.
  - Never relay to the upstream.
- Add native `GET`/`POST` `/rest/getTranscodeDecision` and `.view` (and
  companion `GET` `/rest/getTranscodeStream` and `.view`): require standard
  client authentication, ignore the request body, never call the upstream,
  and return HTTP 200 with the native failed Subsonic envelope code 0 and a
  clear message (`Transcoding is not supported by this server`). This makes
  any client that calls the unannounced endpoints fall back to a direct
  stream instead of receiving an upstream HTTP 405 or an unrelated relayed
  error.
- Remove `getOpenSubsonicExtensions` and the transcode endpoints from the
  relayed-endpoint documentation and add them to the native endpoint tables
  at implementation time. Update `docs/subsonic-api.md` to describe the
  actual OpenSubsonic extension response (the current section loosely lists
  `search3`/`getAlbumList2` as extensions; they are base endpoints).

#### Model and response-format additions

- `OpenSubsonicExtension`: `name: str`, `versions: list[int]`.
- `OpenSubsonicExtensionsResponse(SubsonicResponseBase)`:
  `openSubsonicExtensions: list[OpenSubsonicExtension]`.
- New native route contracts: `getOpenSubsonicExtensions` (+ `.view`),
  `getTranscodeDecision` (+ `.view`, GET and POST), and the companion
  `getTranscodeStream` (+ `.view`). The transcode error uses the existing
  `SubsonicErrorResponse` code 0 fields.
- No `MusicProvider` or plugin API model changes.

#### HTTP status change

- `getOpenSubsonicExtensions`: remains HTTP 200 on success; now native and
  public.
- `getTranscodeDecision` and `getTranscodeStream`: remain HTTP 200 failed
  envelopes (code 0), but now with a clean subshim message and no upstream
  call/HTTP 405 forwarding.

#### Client compatibility rationale

The OpenSubsonic extension list is a capability contract: clients must only
enable features the server advertises. Advertising Navidrome's transcoding,
form-post, queue, playback-report and authentication extensions makes clients
select code paths subshim does not own, which then fail or behave
differently. Advertising `songLyrics` v1 truthfully keeps structured lyrics
working in Feishin and other OpenSubsonic clients; v2 is not advertised
because enhanced timing/translations are not implemented. `getOpenSubsonicExtensions`
being public matches the OpenSubsonic specification. Returning a clean code 0
for direct transcode calls preserves the fallback-to-direct-stream behavior
without an upstream 405.

#### Risks and compatibility

- Clients that relied on accidentally relayed upstream extensions
  (`formPost`, `indexBasedQueue`, `playbackReport`, `topSongsByArtistId`,
  `transcoding`) will stop using those optional shortcuts and fall back to
  standard Subsonic calls and direct streaming. That is the intended
  "advertise only local support" behavior; upstream relay still exists for
  unadvertised endpoint calls, but it is not a supported contract.
- `getTranscodeStream` is included as a companion clean-error route so an old
  or direct client cannot reach an upstream 405/410 through relay; it does
  not implement transcoding.
- plugin_api v1.0 is untouched; Subsonic API version stays 1.16.1; subshim is
  a patch 1.0.2.
- `openSubsonic: true` is not added to native envelopes by this decision;
  Feishin builds that gate extension discovery on `ping.openSubsonic` will
  not consult the new endpoint until the owner decides that envelope
  question (see open questions). The tested Feishin-web build calls
  `getOpenSubsonicExtensions` independently.

#### Test plan

- Native route tests in JSON and XML for the exact extension list
  (`songLyrics` version `[1]` only), public access without credentials and
  with invalid credentials, and an assertion that no upstream request is
  made.
- Native transcode route tests for GET and POST, `.view`, authenticated and
  unauthenticated requests (code 40), HTTP 200 code 0 message, no upstream
  call, and native envelope identity; tests that relay is not used.
- Update compatibility/API docs and endpoint-count smoke tests; conformance
  selector.
- Live manual check with Feishin-web and Navidrome 0.65.0 upstream: feature
  detection sees `songLyrics` only, no `getTranscodeDecision` call/405, direct
  stream playback works, structured lyrics are enabled.

#### Out of scope

- Implementing transcoding, transcode decisions/streams, form POST for all
  endpoints, API-key authentication, index-based play queues, playback
  reports, sonic similarity, `topSongsByArtistId`, or `songLyrics` v2.
- Conditionally advertising upstream extensions when an upstream is present.

### 8. Real `lastModified` for `getIndexes` and `getArtists`

#### Current behavior

`getIndexes` and `getArtists` in `src/subshim/api/routers/browse.py` both
build `Indexes(lastModified="2026-01-01T00:00:00Z", ...)`. The value is a
hardcoded ISO-8601 string unrelated to any upstream scan. Navidrome returns
the real last scan time in `getScanStatus` (`scanStatus.lastScan`) and also
exposes a `lastModified` value in `getIndexes`, but the Subsonic upstream
provider's `get_all_artists` returns only the artist list and discards that
metadata; the native route has no provider method to obtain it. `getScanStatus`
itself remains a relayed endpoint (item 6 normalizes its envelope).

#### Proposed behavior

- For the built-in `subsonic_upstream` provider, obtain the library last
  modified time from the upstream `getScanStatus` response:
  `SubsonicAPI.get_scan_status()` calls `getScanStatus`; the provider's
  internal optional hook `get_library_last_modified()` returns
  `scanStatus.lastScan` when it is a non-empty string, or `None` otherwise.
- `LibraryService` exposes the lookup with failure isolation: if the selected
  provider has a callable `get_library_last_modified` optional hook, call it
  and return its string; otherwise (or on provider error) return `None`.
  This hook is intentionally not added to `MusicProvider`,
  `ProviderFeature`, `CAPABILITY_METHOD_MAP` or `PLUGIN_API_VERSION`; it is an
  internal optional hook on the built-in provider consumed defensively with
  `getattr`, so plugin_api v1.0 and third-party providers stay untouched.
- `getIndexes` and `getArtists` use the resolved value; when it is `None`
  (providers without upstream scan metadata or an upstream failure), keep the
  existing fallback constant so behavior does not regress. The response
  `Indexes.lastModified` type remains an ISO-8601 string to preserve the
  current documented response shape; Navidrome's `lastScan` is already an
  RFC3339 timestamp string.
- Run the last-modified lookup separately from (ideally concurrently with)
  `get_indexes()` so a failure in scan metadata cannot fail the artist list;
  log a warning on failure.

#### Model and response-format additions

- No new or changed Subsonic response fields; `Indexes.lastModified` already
  exists as a string in `src/subshim/api/models.py`.
- Internal additions only: `SubsonicAPI.get_scan_status()`, the optional
  provider hook `get_library_last_modified()` and a `LibraryService` helper
  for it.
- At implementation time, update `docs/subsonic-api.md` to state that
  `lastModified` reflects the upstream last scan when available (the example
  already shows an ISO timestamp).

#### HTTP status change

None. `getIndexes`/`getArtists` stay HTTP 200 `status: ok`; upstream failures
still produce the existing error/fallback behavior.

#### Client compatibility rationale

Subsonic clients use `indexes.lastModified` to decide whether their cached
artist index is stale (`ifModifiedSince` / conditional refresh). A constant
future-dated value misleads clients and breaks cache invalidation logic;
Navidrome's real scan timestamp aligns the two servers. Feishin does not
currently read this field, but it is part of the Subsonic response contract
and other clients do.

#### Risks and compatibility

- plugin_api v1.0 is untouched (no ABC/capability/frozen-surface change);
  Subsonic API version stays 1.16.1; subshim is a patch 1.0.2.
- The OpenSubsonic/Subsonic specification types `lastModified` as epoch
  milliseconds, while subshim currently documents and emits an ISO-8601
  string. This decision preserves the existing string shape to avoid a
  breaking client change; converting to spec-exact epoch milliseconds is an
  open question for the owner.
- Results of `getScanStatus` are subject to upstream availability; an extra
  upstream request per `getIndexes`/`getArtists` is made on the default
  provider. Concurrent lookup or short-lived caching is an implementation
  optimization and not required for correctness; no cache state is added to
  the core in 1.0.2.
- Upstreams without `getScanStatus`/`lastScan` keep the existing fallback
  constant; the conversion from upstream `getIndexes.lastModified` to ISO is
  a possible later fallback, not required for Navidrome 0.65.0.

#### Test plan

- Unit tests for `SubsonicAPI.get_scan_status()` parsing `lastScan` and
  handling a missing/failed response.
- `LibraryService` tests for the optional hook path, absent hook fallback,
  exception isolation/warning, and default provider selection; route tests
  for `getIndexes` and `getArtists` in JSON and XML returning the upstream
  `lastScan` value and the fallback constant when the hook returns `None`.
- Fake upstream acceptance test with `getScanStatus`; update the Subsonic
  client compatibility fixture that currently includes a dummy
  `lastModified: 1`.
- Conformance remains green; live manual check against Navidrome 0.65.0
  comparing `getIndexes.lastModified` with `getScanStatus.lastScan`.

#### Out of scope

- Making `getScanStatus` native, implementing `ifModifiedSince` filtering,
  changing `Indexes.lastModified` to integer epoch milliseconds, local
  provider scan timestamps and caching/TTL configuration.

### 9. Unify song `coverArt` format

#### Current behavior

`child_entry_from_track` in `src/subshim/api/models.py` sets
`coverArt=track.cover_url` verbatim. For the `subsonic_upstream` provider the
value is whatever Navidrome returned for that endpoint: some endpoints return
`mf-<id>_<hash>` (for example `getAlbum.song`, `getRandomSongs`,
`getMusicDirectory(album).child`) and others return `mf-<id>` without the
suffix (`getStarred2`, `getSongsByGenre`, `getPlaylist.entry`). Both forms
resolve when passed back to `getCoverArt`, but the same song has different
cover IDs across views; Feishin keys image requests/cache entries by the
`coverArt` string, so the inconsistency causes duplicate image requests and
cache misses. Stored `TrackMapping.cover_url` values from downloads can also
carry either form, so normalization must happen at the response boundary.

#### Proposed behavior

- Canonicalize song `coverArt` to the hashless media-file form `mf-<id>` for
  the `subsonic_upstream` provider at the Subsonic response mapping
  (`child_entry_from_track`): if the cover ID matches
  `mf-<id>_<16-lowercase-hex-hash>` (Navidrome's XXH3-64 content-hash
  suffix), strip `_<hash>`. Other cover IDs (album `al-`, artist `ar-`,
  playlist `pl-`, non-Navidrome provider IDs, IDs without the hash, or IDs
  that do not match the media-file hash format) pass through unchanged.
- Because every song-bearing endpoint maps tracks through
  `child_entry_from_track` (`getAlbum.song`, `getRandomSongs`,
  `getMusicDirectory` child, `getStarred`/`getStarred2`,
  `getSongsByGenre`, `getPlaylist.entry`, `search*` song, `getSong`), all
  endpoints return the same hashless `mf-<id>` value for a song.
- `getCoverArt` continues to accept both hashless and hashed `mf-` IDs (raw
  and canonical); item 2 covers canonical entity resolution.
- Decision rationale for hashless instead of "with hash everywhere": the
  upstream does not include the content hash in the responses of
  `getStarred2`, `getSongsByGenre` and `getPlaylist.entry`; fabricating or
  enriching it would require N+1 upstream calls per song list. Stripping a
  trailing hash is deterministic, requires no extra request and is accepted
  by the upstream. The tradeoff is that the hash no longer busts client or
  subshim cover caches when artwork changes; cache TTL/key redesign is a
  separate follow-up if the owner wants hash-everywhere.

#### Model and response-format additions

- No new response fields or models, and no database schema change. Add a
  cover-art ID normalization helper used by `child_entry_from_track` (and
  reuse it in the `getCoverArt` request path if needed).

#### HTTP status change

None; missing-artwork 404 behavior comes from item 2.

#### Client compatibility rationale

OpenSubsonic treats `coverArt` as an opaque string that clients send back to
`getCoverArt`. Clients cache images by that string and may display progress or
de-duplicate images by it. Returning a single deterministic hashless form for
a song across all endpoints removes duplicate IDs and keeps both request forms
accepted. Hashless IDs are already valid Navidrome artwork IDs.

#### Risks and compatibility

- Removing the content hash loses cache-busting when upstream artwork changes;
  clients and subshim's cover cache keyed by the hashless ID may serve a
  stale image until eviction. Subshim's cover cache has LRU eviction but no
  TTL; a follow-up could add a hash-aware cache key or TTL, or enrichment if
  with-hash everywhere becomes a requirement (open question).
- Only `mf-<id>_<16-hex>` IDs are normalized; other providers' IDs and
  album/artist IDs are untouched, so no cross-provider behavior changes.
- plugin_api v1.0 is untouched; Subsonic API version stays 1.16.1; subshim is
  a patch 1.0.2.

#### Test plan

- Unit tests for the normalization helper: `mf-123_0123456789abcdef` ->
  `mf-123`, `mf-123` unchanged, non-16-hex suffix unchanged, `al-`/`ar-`/`pl-`
  unchanged, non-`mf-` unchanged.
- API tests across `getAlbum` (songs), `getRandomSongs`,
  `getMusicDirectory` (album child), `getStarred2`, `getSongsByGenre`,
  `getPlaylist` entry, `search3` and `getSong` asserting identical hashless
  `coverArt` for the same fixture song; JSON and XML; `getCoverArt` accepts
  both forms.
- Update fixtures/tests that assert hashed IDs and run conformance.
- Live manual check with Feishin-web against Navidrome 0.65.0 upstream: the
  same song shows one consistent cover ID across views and loads artwork.

#### Out of scope

- Adding hashes everywhere, changing upstream requests, normalizing album or
  artist cover IDs, and redesigning the cover cache key/TTL.

### 10. `p=enc:<hex>` password encoding

#### Current behavior

`extract_credentials` reads the `p` query parameter as a literal plaintext
password. `verify_credentials` compares that string directly with the
configured client password (constant-time) or sends it to the upstream in
gateway mode. A client that sends the Subsonic hex-encoded form
`p=enc:<hex>` fails authentication with the code 40 error envelope. Token
auth (`t` + `s`) and HTTP Basic auth are unaffected. The authentication
tables in `docs/subsonic-api.md` and `docs/compatibility.md` document only
plaintext `u`+`p` and token auth.

#### Proposed behavior

Support the Subsonic `p=enc:<hex>` encoding:

- When the query parameter `p` starts with `enc:`, hex-decode the remainder
  into bytes and decode those bytes as UTF-8; use the decoded password for
  `ClientCredentials.password`. Accept lowercase and uppercase hex and empty
  payloads according to normal UTF-8/hex rules.
- Invalid hex (odd length, non-hex characters) or invalid UTF-8 in `enc:`
  is an authentication failure (HTTP 200 failed envelope code 40
  `Invalid credentials`), never a server error or code 10.
- Keep the existing precedence: token auth (`t`/`s`) is handled before
  plaintext `p`; HTTP Basic auth header passwords are literal and are not
  interpreted as `enc:`. Decoding in the credential extraction means
  standalone comparison, gateway upstream `ping` verification and guest-mode
  fallback all use the same decoded password.
- Document support in `docs/subsonic-api.md` and
  `docs/compatibility.md` at implementation time, and recommend token auth
  as the preferred legacy-compatible mechanism.

#### Model and response-format additions

- None. This is an authentication input decoding rule; no response fields,
  models, configuration keys or `MusicProvider` changes.

#### HTTP status change

None. Successful authentication stays HTTP 200 `status: ok`; invalid or
malformed `enc:` credentials return HTTP 200 failed envelope code 40 like
other authentication failures.

#### Client compatibility rationale

The Subsonic API password parameter accepts either clear text or a
hex-encoded password prefixed with `enc:` (documented by the Subsonic API and
Navidrome; OpenSubsonic marks it legacy). Supporting it lets older clients
and clients configured for legacy authentication log in; token auth remains
supported and recommended. The report recommends supporting this encoding.

#### Risks and compatibility

- `enc:` is hex encoding, not encryption; credentials remain sensitive and
  must stay redacted in logs. No password logging changes are needed; the
  existing credential redaction covers `p`.
- A configured password literally starting with `enc:` cannot be sent
  literally through `p` without being interpreted as hex; that is inherent
  to the Subsonic encoding rule and should be documented. Malformed encoding
  is strictly an auth failure.
- Gateway mode forwards the decoded plaintext password to the upstream
  `ping`; standard Subsonic upstreams accept plaintext passwords.
- plugin_api v1.0 is untouched; Subsonic API version stays 1.16.1; subshim is
  a patch 1.0.2.

#### Test plan

- Auth unit tests for valid `enc:` ASCII and UTF-8 passwords, uppercase hex,
  empty payload, invalid hex/odd-length/non-UTF8 -> code 40, literal
  plaintext still accepted, token auth precedence unchanged, Basic auth
  password containing `enc:` treated literally, and guest mode behaviour.
- Integration tests on `/rest/ping`, `/rest/getUser` and
  `/rest/authenticate` with `p=enc:<hex>` in JSON and XML, including invalid
  values and gateway mode with a mocked upstream ping receiving the decoded
  password.
- Update authentication docs tables; run the auth test suite and conformance
  smoke tests.

#### Out of scope

- API-key authentication (`apiKey`), password hashing/encryption at rest,
  `enc:` in HTTP Basic headers, challenge-response auth changes, and form-body
  credential handling for endpoints that are not advertised with `formPost`.

### 11. `getTopSongs` without `artist` (no change)

#### Current behavior

`getTopSongs` is a relayed endpoint. Without `artist` (and without the
extension `id` parameter), the upstream Navidrome returns a Subsonic failed
envelope with code 10 indicating the missing `artist` parameter. The relay
forwards that error (item 6 normalizes the envelope identity).

#### Proposed behavior

No code or contract change. This is correct per the Subsonic specification:
`artist` is required unless the OpenSubsonic `topSongsByArtistId` extension
is supported, and subshim does not advertise that extension after item 7.
The error code 10 response remains the expected behavior.

#### Model and response-format additions

None.

#### HTTP status change

None.

#### Client compatibility rationale

Subsonic clients (including Feishin when `topSongsByArtistId` is not
advertised) send `artist`; a missing required parameter correctly returns
code 10. Changing it would hide a client bug and diverge from the upstream
API.

#### Risks and compatibility

None beyond the envelope identity normalization from item 6; plugin_api
v1.0 is untouched, Subsonic API version stays 1.16.1, subshim is a patch
1.0.2.

#### Test plan

- Regression test that `getTopSongs` without `artist` returns the code 10
  envelope (with normalized `type: subshim`/`serverVersion` after item 6) and
  that a request with `artist` still relays. No conformance change.

#### Out of scope

- Native `getTopSongs`, advertising `topSongsByArtistId`, and top-songs
  ranking logic.

## Response model and endpoint summary

New or changed `/rest` contract surface for 1.0.2:

- New native endpoints: `GET /rest/authenticate` (+ `.view`),
  `GET /rest/getOpenSubsonicExtensions` (+ `.view`, public),
  `GET`/`POST /rest/getTranscodeDecision` (+ `.view`), and companion
  `GET /rest/getTranscodeStream` (+ `.view`). Existing
  `getArtistInfo2`/`getAlbumInfo2` remain relayed with canonical ID
  translation; the other relayed endpoints receive normalized envelope
  identity.
- Changed HTTP status: `getCoverArt` missing/unknown artwork -> 404 with
  Subsonic code 70 error envelope; success stays 200.
- Changed/additive response fields:
  - Artist records: `coverArt`, `albumCount`, `roles`, `sortName`,
    `musicBrainzId`, `artistImageUrl` in `ArtistEntry`, `ArtistDetail`,
    artist `Directory` objects, and `getArtistInfo2.similarArtist[]`.
  - `openSubsonicExtensions` response for the native extension endpoint.
  - Song `coverArt` normalized to hashless `mf-<id>`.
  - `indexes.lastModified` now populated from the upstream last scan.
- Request parameters: `fromYear`/`toYear` on `getAlbumList`/
  `getAlbumList2`, `highest` list type, and `p=enc:<hex>` authentication.
- New internal models/fields: `Artist` fields `roles`, `sort_name`,
  `musicbrainz_id`, `artist_image_url`; `Directory` fields `album_count`,
  `roles`, `sort_name`, `musicbrainz_id`, `artist_image_url`;
  `SubsonicError.status_code`; `AuthenticateResponse`;
  `OpenSubsonicExtension` and `OpenSubsonicExtensionsResponse`.
- No changes to `MusicProvider` ABC, `ProviderFeature`,
  `CAPABILITY_METHOD_MAP`, `PLUGIN_API_VERSION`, frozen `Track`/
  `SearchResult` fields, `SearchResult`/`Quality`/`StreamHandle` surfaces,
  `config.yaml` format, or SQLite schema.

## Compatibility and semver analysis

- **plugin_api v1.0 untouched.** All changes stay in `api/`, `services/` and
  the built-in `providers/subsonic` implementation, plus additive fields on
  the non-frozen `Artist`/`Directory` models. Third-party providers loading
  under `subshim-plugin-api-1` need no change. The last-modified hook is an
  internal optional hook on the built-in provider, not an ABC method or
  `ProviderFeature`; if the owner later wants it as a public provider
  capability, that is a separate additive ADR-0026-style change with a
  `docs/plugin-api/CHANGELOG.md` entry.
- **Subsonic API version stays 1.16.1.** The envelope `version` remains
  `1.16.1`; the `type`/`serverVersion` identity becomes consistently
  `subshim`/installed package version on all paths.
- **Patch 1.0.2.** Existing successful endpoints and response keys keep
  their shapes except for additive artist/openSubsonic fields and value
  normalization; `getCoverArt` is the only HTTP status change (200 -> 404 for
  missing artwork, mandated by OpenSubsonic and required by Feishin). No
  configuration key, database migration or plugin API change is introduced.
- **ADR-0013 amendment:** the relay's "do not normalize any response values"
  rule is narrowed to payload values and IDs for generic relayed endpoints;
  the envelope identity is normalized and `getArtistInfo2`/`getAlbumInfo2`
  rewrite canonical IDs. Update ADR-0013's revision history and
  `docs/compatibility.md` at implementation time.
- **ADR-0026 dependency:** `byYear` forwarding is governed by ADR-0026; this
  ADR only records the HTTP-level `fromYear`/`toYear` contract, defaults,
  validation and reverse-range behavior. Implementation order matters as
  described below.

## Implementation and rollout plan

### Implementation PR split and ordering

All implementation PRs are separate from this docs-only ADR and follow the
repository rules (one logical change per PR, conventional commit, Reviewer
approval, green CI including `windows`, no self-merge, CHANGELOG entries
under `## [Unreleased]`, docs updates with the code).

1. **Auth compatibility PR:** native `authenticate` endpoint and `p=enc:<hex>`
   decoding; auth tests and authentication docs.
2. **Cover art PR:** canonical ID resolution, HTTP 404 error contract and
   song `coverArt` normalization; cover-art tests and docs.
3. **Artist fields PR:** `Artist`/`Directory` model fields, API models,
   Subsonic upstream `getArtists` mapping/fallback, local role derivation and
   tests; artist docs (this can partially merge independently of item 5, but
   `similarArtist` fields land with the relay PR).
4. **Album list PR:** `highest` whitelist; `fromYear`/`toYear` route
   parameters, defaults and validation. Forwarding switches on only after
   ADR-0026 core wiring and the `subsonic_upstream` provider PR are present.
5. **Relay and OpenSubsonic PR(s):** envelope normalization for all relayed
   paths and canonical ID/field translation for `getArtistInfo2`/
   `getAlbumInfo2`; native `getOpenSubsonicExtensions` and clean transcode
   error routes; ADR-0013 revision, compatibility docs and relay tests.
   This can be split into "relay envelope normalization + info ID mapping"
   and "native OpenSubsonic extension/transcode endpoints" if reviewers prefer
   smaller diffs.
6. **Last-modified PR:** upstream `getScanStatus.lastScan` lookup and
   `getIndexes`/`getArtists` wiring; tests and docs.
7. **Release prep:** update `docs/subsonic-api.md`, `docs/compatibility.md`
   (native endpoint count, table entries, passthrough normalization section)
   and `CHANGELOG.md` under `## [Unreleased]` with PR references.

**Ordering with ADR-0026:** ADR-0026 stage 1 (core contract/guard) is in
review. The `getAlbumList2` `byYear` forwarding fix cannot work until
ADR-0026 stage 2 (core HTTP/service wiring) and stage 3 (`subsonic_upstream`
provider forwarding) merge. Recommended order: land ADR-0026 stage 1, stage 2
and stage 3 before cutting 1.0.2 so 1.0.2 includes full `byYear` forwarding;
if the owner chooses to cut 1.0.2 earlier, ship `highest` and the other fixes
and document `byYear` bounds forwarding as pending ADR-0026 in the release
notes (do not claim it as fixed).

### 1.0.2 release plan (owner decides)

The owner decides the 1.0.2 release timing and approves this ADR and the
open questions before implementation merges. Follow [docs/release.md](../release.md):

1. Confirm all implementation PRs are merged into green `origin/main`, all
   contract docs are updated, and CI is green on the merged head.
2. A release PR updates `CHANGELOG.md` with the 1.0.2 entries under
   `## [Unreleased]` (never above it) and includes PR references. Verify
   `src/subshim/_version.py` is absent on `origin/main` and on the release
   head (`git ls-tree`); version comes from setuptools-scm.
3. Verify the release head with the local gates and the release gate:
   `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy .`,
   `uv run pytest -q`, `uv run make arch-check`,
   `uv run python scripts/verify_process.py`,
   `uv run python scripts/check_plugin_api.py --base origin/main`, and the
   conformance selector. Read the required `windows` CI job result.
4. Tag the verified green `origin/main` head with an annotated `v1.0.2` tag
   and push it (`git tag v1.0.2 && git push origin v1.0.2`). Record the tag
   SHA on the release item before pushing. Never move or delete a tag; if a
   tag is wrong, publish the next patch.
5. The release workflow builds sdist/wheel, runs `twine check` and publishes
   to PyPI via trusted publishing OIDC. Build the Docker release image with
   `--build-arg SUBSHIM_VERSION=1.0.2` (or the tag workflow) and verify the
   multi-arch image on `ghcr.io/phxrus/subshim`.
6. Verify the published release through the PyPI JSON API
   (`curl -s https://pypi.org/pypi/subshim/json` -> `info.version` is
   `1.0.2`). In a clean environment with no checkout, install
   `pip install "subshim[testkit]==1.0.2"` and run
   `pytest --conformance -v -o addopts=''` from any directory; exit 0 is the
   release gate. Record the result on the release item.
7. Run the manual Feishin-web checks against Navidrome 0.65.0 upstream
   described in the per-defect test plans.

### Release notes and operator actions after 1.0.2 ships

These are release-note/operator actions, not code changes in this repository:

- **Remove the temporary auth sidecar.** The deployment used a temporary
  auth sidecar as a workaround for Feishin login against 1.0.1. With native
  `authenticate` and `enc:` support in 1.0.2, the owner must remove that
  sidecar from the deployment after 1.0.2 ships.
- **Add the CORS environment variable in Portainer.** Configure the allowed
  Feishin-web origin(s) for subshim's CORS middleware via the Portainer
  environment for the service, for example `server.cors_origins` /
  `SUBSHIM_SERVER__CORS_ORIGINS` (JSON list of origins such as
  `["https://feishin.example"]`). This is an operator/deployment step after
  the 1.0.2 image is deployed; it is noted in the release notes rather than
  implemented as a code change in this ADR. (The environment-variable table
  in `docs/configuration.md` currently omits a CORS row; if the owner wants
  it documented, add it with the implementation docs PR.)
- Review any upstream-specific or intermediate-workaround configuration
  introduced for 1.0.1 and remove it once 1.0.2 is verified.

## Test and verification strategy

- Every implementation PR runs `make check` (ruff lint/format, mypy strict,
  pytest), `make arch-check`, `scripts/verify_process.py`,
  `scripts/check_plugin_api.py --base origin/main`, and the conformance
  selector (`pytest --conformance`). CI requires green Linux `check` and
  `windows` jobs; read the `windows` job result before reporting done, and
  treat Windows as authoritative for any path/encoding-sensitive test.
- Unit tests cover pure mappers/helpers (artist field mapping, cover ID
  normalization, canonical ID translation, auth `enc:` decoding, envelope
  parsing/normalization, `getScanStatus` parsing).
- Integration/HTTP tests use `TestClient` and the fake Navidrome upstream in
  `tests/test_subsonic_client_compat.py`: authenticate, cover-art 404 and
  canonical IDs, artist fields across all list/browse endpoints, album list
  `highest`/`byYear`, artist/album info canonical IDs, envelope identity,
  native OpenSubsonic extensions/transcode errors, lastModified, song
  `coverArt` consistency, and `enc:` login.
- Contract/conformance tests: run the testkit conformance selector against
  built-in providers; update the compatibility and API documentation examples
  and endpoint counts; update the relay tests that previously asserted
  byte-for-byte envelope passthrough.
- Live manual verification note: the Feishin-web / Navidrome 0.65.0 upstream
  flow is not available in unit CI; run it against the 1.0.2 image after the
  release (login via authenticate/`enc:`, placeholder cover art, artist role
  filter, album year/highest sorting, artist info similar artists, envelope
  identity on relayed endpoints, OpenSubsonic extension detection/playback
  fallback, consistent song cover IDs) and record the results on the release
  item.

## Consequences

- Feishin-web login works against standalone subshim without an upstream
  `authenticate` or a temporary auth sidecar; invalid credentials keep the
  code 40 contract.
- Missing cover art produces a proper HTTP 404 and placeholder behavior
  instead of broken image blobs; canonical artist/album/song IDs resolve to
  artwork; song `coverArt` IDs are consistent across endpoints.
- Artist lists and artist info carry the metadata OpenSubsonic clients need
  (roles, album count, sort name, MusicBrainz ID, artist image), without
  N+1 requests or plugin API changes.
- `getAlbumList2` accepts `highest` and year bounds (once ADR-0026 provider
  forwarding lands), with Feishin's reverse-range and `0`-bound behavior
  preserved.
- Relayed responses identify the server as subshim with the installed
  version; OpenSubsonic clients see only locally supported extensions, so
  they no longer enable unsupported transcoding/form-post/queue features;
  direct transcode calls return a clean error.
- `getIndexes`/`getArtists` report the upstream last scan time instead of a
  hardcoded date for the subsonic upstream provider.
- One deliberate HTTP status change (`getCoverArt` 404) and one relay
  contract amendment (envelope identity and canonical ID rewriting in
  `getArtistInfo2`/`getAlbumInfo2`) must be documented in
  `docs/compatibility.md` and ADR-0013 at implementation time.
- plugin_api v1.0, Subsonic API version 1.16.1 and the 1.x semver line stay
  intact; 1.0.2 is a patch release.

## References

- OpenSubsonic API documentation (endpoints, response fields, user,
  subsonic-response, scanStatus): <https://opensubsonic.netlify.app/docs/>
- OpenSubsonic cover-art clarification, discussion #39 (HTTP 404 and code 70
  for missing artwork):
  <https://github.com/opensubsonic/opensubsonic.github.io/discussions/39>
- Navidrome Subsonic API behavior and extension notes:
  <https://www.navidrome.org/docs/developers/subsonic-api/>
- Repository contract docs: [docs/subsonic-api.md](../subsonic-api.md),
  [docs/compatibility.md](../compatibility.md),
  [ADR-0013](0013-deployment-modes-and-passthrough.md),
  [ADR-0022](0022-guest-mode-and-getuser-endpoint.md),
  [ADR-0023](0023-subsonic-response-keys-and-artist-albums.md),
  [ADR-0026](0026-provider-search-offsets-and-year-filter.md),
  [docs/release.md](../release.md).

## Alternatives considered

- **Implement `getArtistInfo2`, `getAlbumInfo2`, `getScanStatus` and
  `getOpenSubsonicExtensions` as new ABC methods or native endpoints backed
  by new `MusicProvider` methods** - rejected for 1.0.2. It would expand the
  frozen plugin_api surface for a patch release; the relay translation and
  native extension/error routes achieve the client fixes with no provider
  contract change. The internal optional last-modified hook is the only
  provider-local extension and is not part of the frozen ABC.
- **Keep `getCoverArt` returning HTTP 200 with the JSON error envelope and
  teach clients to detect it** - rejected. Browsers and Feishin treat image
  responses by HTTP status; the OpenSubsonic clarification requires 404 for
  missing artwork.
- **Advertise upstream extensions when an upstream is reachable** - rejected.
  It would continue making clients enable features subshim does not own and
  reintroduces the `getTranscodeDecision` 405 failure; capability
  advertisement should describe local support.
- **Keep relay envelope values unchanged per ADR-0013** - rejected. Clients
  see inconsistent server identity and version-dependent behavior on relayed
  endpoints; normalizing the envelope while preserving payload values keeps
  the important passthrough property and fixes identity.
- **Unify song `coverArt` by adding the content hash everywhere** - rejected
  for 1.0.2 because several upstream responses omit the hash and enriching it
  needs N+1 upstream lookups. Hashless normalization is deterministic; if
  cache-busting hashes become a requirement, cache-key/TTL redesign or
  upstream enrichment is a follow-up.
- **Reject `fromYear > toYear` or default missing bounds to error code 10** -
  rejected. OpenSubsonic specifies reverse chronological ordering for a
  reversed range and Feishin sends reversed/zero bounds; applying defaults
  keeps older clients working without breaking spec-compliant explicit values.
- **Require `lastModified` to be epoch milliseconds per the Subsonic spec
  immediately** - rejected for 1.0.2. It would change the current documented
  string response type; preserving the ISO string and sourcing it from the
  upstream scan fixes the reported defect without an extra breaking change.
- **Interpret `enc:` passwords as literal text for configured passwords
  starting with `enc:`** - rejected; the Subsonic `p=enc:<hex>` rule is
  deterministic, and malformed hex fails as code 40.

## Open questions for the owner

1. **ADR approval and 1.0.2 scope:** accept ADR-0027 and confirm all eleven
   defect decisions, or adjust any item before implementation merges. Confirm
   whether 1.0.2 waits for ADR-0026 stage 2/3 so `byYear` forwarding ships in
   the same patch, or ships `highest` earlier and documents `byYear` bounds as
   pending ADR-0026.
2. **`getAlbumList2` year defaults and validation:** confirm `fromYear`
   default `2000`, `toYear` default current UTC year, negative values code
   10, `0` allowed, `fromYear > toYear` allowed as reverse chronological
   order (OpenSubsonic spec and Feishin), and `fromYear`/`toYear` ignored for
   non-`byYear` types. (The OpenSubsonic specification specifies reverse
   chronological output for `fromYear > toYear`, which Feishin uses.)
3. **`getCoverArt` canonical resolution:** confirm the provider entity lookup
   (`getArtist`/`getAlbum`/`getTrack` to obtain `cover_url`) is acceptable on
   cache misses, and confirm returning HTTP 404 with code 70 message `Cover
   art not available` (or the upstream message) in JSON/XML for unknown
   providers, missing entities and missing artwork.
4. **Artist optional fields:** confirm omitting unavailable optional fields
   while always emitting `albumCount: 0` (versus always emitting empty
   defaults for every OpenSubsonic field), and confirm local provider role
   values `albumartist`/`artist`/`maincredit` and sort name; also confirm
   whether root music-folder artist child entries should carry the artist
   fields in addition to the artist `directory` object.
5. **Envelope normalization and `openSubsonic`:** confirm the ADR-0013
   amendment (envelope `type`/`serverVersion` normalized on relayed paths,
   payload values preserved except item 5, bounded buffering of JSON/XML
   envelopes), and decide whether native envelopes should also add
   `openSubsonic: true` globally. Current Feishin main gates
   `getOpenSubsonicExtensions` on `ping.openSubsonic: true`; without it that
   build ignores the corrected extension list.
6. **OpenSubsonic extension list and transcode routes:** confirm advertising
   only `songLyrics` v1 and the public no-auth behavior of
   `getOpenSubsonicExtensions`; confirm returning clean code 0 HTTP 200
   errors for `getTranscodeDecision` and the companion `getTranscodeStream`
   instead of relaying, even though relayed upstream endpoints previously
   worked for some optional features. Require client authentication on the
   transcode error routes?
7. **`lastModified` format and hook:** confirm keeping the ISO-8601 string
   shape from upstream `getScanStatus.lastScan` (versus switching to the
   Subsonic-spec epoch-millisecond integer), the internal non-ABC provider
   hook and fallback constant for providers without scan metadata, and an
   extra upstream request per `getIndexes`/`getArtists` (or a short cache).
8. **Song `coverArt` normalization:** confirm hashless `mf-<id>` everywhere
   (accepting the loss of content-hash cache busting; cover cache TTL/key
   redesign is a follow-up) versus hashing everywhere with N+1 upstream
   enrichment if the owner considers hash busting mandatory.
9. **`p=enc:<hex>` support:** confirm supporting the legacy encoding as
   recommended and strict code 40 auth failures for malformed values; confirm
   no API-key authentication is added in 1.0.2.
10. **User object and release operations:** confirm `authenticate`/`getUser`
    reuse the existing user shape or add OpenSubsonic `streamRole`/`jukeboxRole`
    fields (and whether a `username`-only alias is needed); confirm the
    post-1.0.2 release-note actions (owner removes the temporary auth sidecar
    and adds the CORS environment variable in Portainer) and whether the
    missing CORS row should also be added to `docs/configuration.md`.
