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
model IDs retain the provider prefix with no kind segment: `Track.id`,
`Album.id`, `Artist.id` and `Playlist.id` are `<provider>:<external>`, and
`Track.album_id` / `Track.artist_id` are `<provider>:<external>` too. Model
fields are not client-facing; the response boundary adds the kind segment
when it emits a client-facing ID.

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
kind convention already applied at response boundaries. Internal model IDs
keep the provider prefix and carry no kind segment: `Track.id`, `Album.id`,
`Artist.id` and `Playlist.id` are `<provider>:<external>`, and
`Track.album_id` / `Track.artist_id` are `<provider>:<external>` too. Model
fields are not client-facing; the response boundary adds the kind segment.

### 2. Playlists get a canonical kind

The client-facing playlist id becomes `<provider>:playlist:<external>`
(today: `<provider>:<external>`, no kind). `getPlaylists` and `getPlaylist`
emit the three-segment form.

- `getPlaylists` takes no id and therefore does not route by id prefix; it
  keeps the existing provider selection (the default provider when it
  declares `PLAYLISTS` and implements `get_playlists`, otherwise the first
  provider that does). When no provider qualifies it keeps returning an empty
  `playlists` envelope.
- `getPlaylist` routes by the provider prefix of `id` (first `:` split). The
  selected provider must declare `PLAYLISTS` and implement `get_playlist`
  (ADR-0017 `CAPABILITY_METHOD_MAP` maps `PLAYLISTS` to
  `["get_playlists", "get_playlist"]`). An unqualified id routes to the
  default provider; when no capable provider exists or the playlist is not
  found, the response is the existing code 70 `Playlist not found` error.
- `PLAYLISTS` is read-only in plugin_api v1.0 and there is no playlist-write
  capability: `CAPABILITY_METHOD_MAP` maps `PLAYLISTS` only to
  `get_playlists` / `get_playlist`, while `create_playlist`,
  `update_playlist` and `delete_playlist` are optional ABC methods whose base
  implementations raise `NotImplementedError` (`UnsupportedOperation`). The
  write endpoints gate on `PLAYLISTS` plus method behavior: the selected
  provider must declare `PLAYLISTS` and override the write method, and the
  call must not raise `UnsupportedOperation` / `NotImplementedError`. When no
  provider qualifies or the method is unsupported, the endpoint keeps
  today's error behavior — a failed envelope with code 0 and the existing
  `Create playlist failed: ...` / `Update playlist failed: ...` /
  `Delete playlist failed: ...` message (`No provider available` when no
  provider exists), and code 70 `Playlist not found` for an unknown
  update/delete target.
- `createPlaylist` has no playlist id to route by and uses the default
  provider; `updatePlaylist` (`playlistId`) and `deletePlaylist` (`id`) route
  by the playlist-id provider prefix like `getPlaylist`.
- An unqualified id (`<external>` with no provider prefix) routes to the
  default provider. There is **no fallback change without the capability**: an
  id that cannot be routed to a capable provider keeps today's error
  behaviour; it is never routed to a provider that does not declare the
  capability.
- Legacy two-segment playlist ids `<provider>:<external>` remain accepted on
  `getPlaylist`, `updatePlaylist` and `deletePlaylist` for compatibility with
  stored and cached ids; the provider prefix is still the routing key and the
  optional `playlist:` kind segment is stripped before the provider call. New
  ids emitted by `getPlaylists` / `getPlaylist` always carry the kind segment.

### 3. Relay ID rewriting

Relayed responses rewrite every `song` entry for:

- the `getSimilarSongs` / `getSimilarSongs2` relay fallback;
- `getTopSongs`.

The rewritten fields are:

- `id` -> `<relaying-provider>:song:<raw-song-id>`;
- `artistId` -> `<relaying-provider>:artist:<raw-artist-id>`;
- `albumId` -> `<relaying-provider>:album:<raw-album-id>`;
- `coverArt` -> `<relaying-provider>:<artwork-id>`, where `<artwork-id>` is
  the upstream artwork id after the ADR-0027 item 9 hashless `mf-<id>`
  normalization (for example `subsonic_upstream:mf-123`). `coverArt` is an
  artwork id, not an entity id, so it is not rewritten to
  `<provider>:<kind>:<external>`; absent or empty `coverArt` stays
  absent/omitted.

`<relaying-provider>` is the provider that served the relay — the built-in
`subsonic_upstream` provider — never the provider prefix from the request id.
A request that fell back from another provider still returns
`subsonic_upstream:*` ids; using the requested provider prefix would send
subsequent streams and downloads to the wrong provider under ADR-0007
routing. Absent or empty id fields stay absent, and the `-1` sentinel stays
`-1`.

Envelope identity normalization stays exactly as recorded in ADR-0027 item 6
(`type: subshim`, installed `serverVersion`). `getTopTracks` stays a catch-all
passthrough and is not in scope.

The kind-segment leak is fixed as part of the rewrite: the relay fallback must
strip the kind segment for `subsonic_upstream:*` ids
(`subsonic_upstream:artist:<up>` -> `<up>`), mirroring the Info2 request
translation in ADR-0027 item 5. Other provider prefixes pass through
unchanged.

### 4. `getCoverArt` accepted ids and resolution order

`getCoverArt` resolves `id` by splitting at the first `:` into a provider
prefix and a remainder. The remainder is treated as a canonical entity only
when it starts with `<kind>:` for `kind` in
{`artist`, `album`, `song`, `track`}; other colons stay part of the external
or artwork id. Resolution order:

1. **Canonical three-segment entity id** `<provider>:<kind>:<external>`:
   resolve the entity through the provider (`get_artist`, `get_album`,
   `get_track`) and pass the entity's `cover_url` (with any provider prefix
   stripped) to the provider's `get_cover`.
2. **Provider-qualified raw artwork id** `<provider>:<raw-artwork>`: when the
   remainder has no canonical kind prefix, pass the remainder unchanged to
   the provider's `get_cover` (raw artwork IDs such as `ar-...`, `al-...`,
   `mf-...`, `pl-...`, with or without the ADR-0027 item 9 hash).
3. **Unqualified raw id** `<raw-artwork>`: when there is no `:`, route to the
   default provider and pass the id unchanged.
4. **Entity lookup miss fallback**: if a canonical `song` id's entity lookup
   misses (entity absent or no `cover_url`), it may still resolve as raw
   artwork by passing the kind-stripped external id to `get_cover`; if that
   returns nothing, it is no artwork.

An unknown provider prefix resolves to no artwork; there is no fallback to
another provider. Missing or unknown artwork keeps the ADR-0027 item 2
behavior explicitly: HTTP 404 with a Subsonic error envelope code 70
(`Cover art not available`; the upstream error message when an upstream error
envelope supplied one) for `None`, `NotImplementedError`, upstream code 70,
unknown provider, missing entity without artwork, and upstream HTTP 404/410.
Other failures (network errors and unexpected upstream errors) keep the
existing HTTP 200 error-envelope mapping. Disc/non-primary covers are
explicitly out of scope (owner decision).

### 5. `getAlbumArtists`: new native endpoint

`GET /rest/getAlbumArtists` and `/rest/getAlbumArtists.view` become native
endpoints responding with the key `albumArtists`. The envelope has the shape
`albumArtists` with `ignoredArticles` (string, empty when no leading-article
grouping is applied) and `index` (artists grouped by first letter exactly
like `getArtists`, with the same artist record fields). JSON is the default
format and `f=xml` renders the XML form; `.view` and formats follow the same
handling as the other native browse endpoints.

- **`getArtists` vs `getAlbumArtists`**: `getArtists` lists all artists;
  `getAlbumArtists` lists album artists only. From `get_all_artists`, keep
  artists whose `roles` contains `"albumartist"` (case-insensitive). When a
  provider supplies no `roles` metadata (`roles` is `None` or empty), it
  cannot be filtered through plugin_api v1.0, so `getAlbumArtists` returns
  the same list as `getArtists`; this is an explicit 1.7.0 deviation
  recorded here.
- **No new provider method**: built from the existing `get_all_artists`; no
  ABC method and no plugin API surface change (plugin_api v1.0 freeze,
  ADR-0023). No capability gate is added beyond `getArtists`: the endpoint
  reads the selected provider's artist index without requiring
  `LIBRARY_TRACKS` (ADR-0017 maps `LIBRARY_TRACKS` to `get_all_artists`, but
  the existing browse endpoints do not gate on it).
- Aggregation of album-artist lists across providers is deferred to 1.8.0:
  the 1.7.0 endpoint answers from the selected provider, exactly like
  `getArtists` does today.

### 6. Constraints

- plugin_api v1.0 is frozen: no ABC signature changes, no new capability, no
  plugin surface change (ADR-0023).
- Subsonic API version stays 1.16.1.
- ADR-0021 playlist sync stays pull-only.

### Clarification 2026-12-30 (owner e2723)

`PLAYLISTS` remains the capability that declares the read methods
(`get_playlists` / `get_playlist`, per ADR-0017 `CAPABILITY_METHOD_MAP`).
Playlist write support is expressed by a provider overriding the existing
optional `create_playlist`, `update_playlist` and `delete_playlist` methods
together with declaring `PLAYLISTS`, gated exactly as above (`PLAYLISTS` plus
the method override). It is not a new capability, not `WRITE`/`DELETE`
(ADR-0014 covers track byte replacement and removal), and it does not change
`CAPABILITY_METHOD_MAP`; the plugin_api version stays `"1"`.

The sentence "`PLAYLISTS` is read-only in plugin_api v1.0" in section 2 means
that the ABC capability map has no playlist-write methods, not that a provider
declaring `PLAYLISTS` may not implement the optional write overrides. The Zvuk
provider 0.3.0 is the first provider to do so.

## Consequences

- One wire rule for entity ids (`<provider>:<kind>:<external>`, kind in
  artist/album/song/track/playlist) covers entities, playlists and relayed
  responses; cover art uses the artwork rule `<provider>:<artwork-id>`;
  clients keep treating ids as opaque and pass them back.
- Client-facing playlist ids change shape; stored or unqualified ids keep
  working because legacy two-segment `<provider>:<external>` ids remain
  accepted by playlist endpoints, and an unqualified id routes to the
  default provider.
- Relay transformations that buffer and rewrite JSON/XML envelope bodies are
  extended to the similar-songs fallback and `getTopSongs`; this follows the
  ADR-0027 parse/serialize pattern, rewrites `id`/`artistId`/`albumId` to
  `<relaying-provider>:<kind>:<external>` and `coverArt` to
  `<relaying-provider>:<artwork-id>`, and leaves media streaming untouched.
- `getAlbumArtists` is additive and provider-agnostic; multi-provider
  aggregation is a documented 1.8.0 follow-up, and providers without `roles`
  metadata return the same list as `getArtists` (recorded 1.7.0 deviation).
- 1.7.0 code is not part of this ADR: implementation follows in separate 1.7.0
  PRs.
