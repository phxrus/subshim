# ADR-0033: Unified ID scheme (1.7.0)

Status: Accepted
Date: 2026-12-27
Deciders: owner (item 169)
Related: docs/adr/0007-provider-selection.md; docs/adr/0021-playlist-sync.md;
docs/adr/0023-subsonic-response-keys-and-artist-albums.md;
docs/adr/0027-subsonic-compatibility-fixes.md; docs/adr/ADR-0028-similar-songs.md.

## Context

Subshim hands clients opaque IDs. ADR-0007 fixes the base form
`<provider>:<external_id>` and makes the provider prefix the routing key for
streams, downloads and cover art. Since ADR-0023 and ADR-0027 the response
boundary also applies a kind convention for entities:
`<provider>:<kind>:<external>` with `kind` one of `artist`, `album`, `song`,
`track` (`canonical_entity_id` in `src/subshim/core/models.py`). Internal
model IDs stay unprefixed: `Track.album_id` / `Track.artist_id` are
`<provider>:<external>` — "album/artist external ID at the provider (no
prefix)".

The scheme is not yet uniform across the wire contract:

- **Playlists carry no kind.** Client-facing playlist ids are still
  `<provider>:<external>`; playlist routes cannot distinguish a playlist id
  from an entity id by prefix alone.
- **Relay paths return raw ids and leak the kind segment.** The
  `getSimilarSongs`/`getSimilarSongs2` relay fallback (a provider without the
  `SIMILAR_SONGS` capability) and the `getTopSongs` relay split the requested
  id at the first `:` and send the remainder upstream: a canonical
  `subsonic_upstream:artist:<up>` reaches the upstream as `artist:<up>`, which
  it does not recognise, and the relayed response carries raw upstream entity
  and coverArt ids. ADR-0028 recorded this fallback as byte-for-byte
  passthrough.
- **`getCoverArt` accepts mixed forms** with ad hoc qualification rules
  (ADR-0027 item 2).
- **There is no native `getAlbumArtists` endpoint**; clients that browse
  album artists cannot be served natively.

Constraints that bound the decision:

- **plugin_api v1.0 stays frozen** (ADR-0023): no `MusicProvider` ABC
  signature change, no new capability enum member, no frozen-model field
  change, no plugin surface change.
- **Subsonic API version stays 1.16.1**; the envelope `version` remains
  `1.16.1`.
- **ADR-0021 playlist sync stays pull-only**; nothing in this scheme adds
  write-back.

## Decision

### 1. Canonical client-facing ID = `<provider>:<kind>:<external>`

Every client-facing Subsonic entity id is `<provider>:<kind>:<external>` with
`kind` in {`artist`, `album`, `song`, `track`}, extending ADR-0007 with the
kind convention already applied at response boundaries. Internal model ids
stay `<provider>:<external>`; in particular `Track.album_id` and
`Track.artist_id` remain unprefixed — model fields are not client-facing and
do not carry presentation state.

### 2. Playlists get a canonical kind

The client-facing playlist id becomes `<provider>:playlist:<external>`
(today: `<provider>:<external>`, no kind).

- `getPlaylists` / `getPlaylist` route by the provider prefix of the playlist
  id.
- `createPlaylist` / `updatePlaylist` / `deletePlaylist` route by prefix and
  call a provider only when it declares the corresponding capability.
- An unqualified id (`<external>` with no provider prefix) routes to the
  default provider. There is **no fallback change without the capability**: an
  id that cannot be routed to a capable provider keeps today's error
  behaviour; it is never routed to a provider that does not declare the
  capability.

### 3. Relay ID rewriting

Relayed responses canonicalize entity and coverArt ids to
`<provider>:<kind>:<external>` for:

- the `getSimilarSongs` / `getSimilarSongs2` relay fallback;
- `getTopSongs`.

Envelope identity normalization stays exactly as recorded in ADR-0027 item 6
(`type: subshim`, installed `serverVersion`). `getTopTracks` stays a catch-all
passthrough and is not in scope.

The kind-segment leak is fixed as part of the rewrite: the relay fallback must
strip the kind segment for `subsonic_upstream:*` ids
(`subsonic_upstream:artist:<up>` -> `<up>`), mirroring the Info2 request
translation in ADR-0027 item 5. Other provider prefixes pass through
unchanged.

### 4. `getCoverArt` accepted ids

`getCoverArt` accepts:

- canonical `<provider>:<kind>:<id>` ids;
- `<provider>:<raw>` ids (provider-qualified raw upstream ids);
- raw upstream ids, which pass through unchanged.

Provider qualification happens via the first `:` segment; an id with no prefix
routes to the default provider. Missing or unknown artwork keeps HTTP 404 with
error code 70 as recorded in ADR-0027 item 2. Disc/non-primary covers are
explicitly out of scope (owner decision).

### 5. `getAlbumArtists`: new native endpoint

`GET /rest/getAlbumArtists` becomes a native endpoint responding with the key
`albumArtists`. It is built from the existing provider method
`get_all_artists`; no new ABC method and no plugin API surface change
(plugin_api v1.0 freeze, ADR-0023). Aggregation of album-artist lists across
providers is deferred to 1.8.0: the 1.7.0 endpoint answers from the selected
provider, exactly like `getArtists` does today.

### 6. Constraints

- plugin_api v1.0 is frozen: no ABC signature changes, no new capability, no
  plugin surface change (ADR-0023).
- Subsonic API version stays 1.16.1.
- ADR-0021 playlist sync stays pull-only.

## Consequences

- One wire rule (`<provider>:<kind>:<external>`, kind in
  artist/album/song/track/playlist) covers entities, playlists, relayed
  responses and cover art; clients keep treating ids as opaque and pass them
  back.
- Client-facing playlist ids change shape; stored or unqualified ids keep
  working through the default-provider rule.
- Relay transformations that buffer and rewrite JSON/XML envelope bodies are
  extended to the similar-songs fallback and `getTopSongs`; this follows the
  ADR-0027 parse/serialize pattern, and media streaming stays untouched.
- `getAlbumArtists` is additive and provider-agnostic; multi-provider
  aggregation is a documented 1.8.0 follow-up.
- 1.7.0 code is not part of this ADR: implementation follows in separate 1.7.0
  PRs.