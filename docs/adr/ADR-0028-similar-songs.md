# ADR-0028: Similar-songs radio API (additive endpoints and provider hook)

Status: Accepted

Amended: 2026-12-27 (ADR-0033 unified ID scheme: the relay fallback is no
longer byte-for-byte passthrough — the kind segment is stripped for
`subsonic_upstream` ids before the call and response `song` entries are
rewritten with the relaying provider prefix: `id`/`artistId`/`albumId` to
`<subsonic_upstream>:<kind>:<external>` and `coverArt` to
`<subsonic_upstream>:<artwork-id>`)

## Context

Subsonic clients expose a "similar songs" radio feature. Core subshim has no
such endpoint today: ADR-0025 froze the `/rest/*` surface for the 1.2.0 scope,
but that freeze was a scope boundary, not a permanent lock — ADR-0026 and
ADR-0027 already opened it for additive extensions. The Yandex handover carries
a `getSimilarSongs` implementation (patch 11) that adds a default hook,
response models, and routes with an upstream relay fallback. This ADR makes
that extension an explicit, reviewed contract decision instead of an implicit
code change.

## Decision

1. **Endpoints** — native `GET /rest/getSimilarSongs` and
   `GET /rest/getSimilarSongs2`, each also accepting the `.view` suffix. Both
   return the same response shape, preserving Subsonic 1.13 API parity.
2. **Response models** — `SimilarSongs` / `SimilarSongsResponse` /
   `SimilarSongs2Response`, returned inside the standard subsonic-response
   envelope.
3. **Additive provider hook** — `MusicProvider.get_similar_songs(
   item_id: str, *, count: int = 50) -> list[Track]`, default implementation
   returns `[]`. Additive only: existing providers keep working without
   changes, `PLUGIN_API_VERSION` stays `"1"`, and the plugin-api CHANGELOG
   gets an additive entry (ADR-0026 pattern).
4. **Capability** — new `ProviderFeature.SIMILAR_SONGS = "similar_songs"` with
   a `CAPABILITY_METHOD_MAP` entry `["get_similar_songs"]`. Detection rule,
   pinned and tested: a provider that implements the method returns its own
   list and **never** falls back to relay — even when it returns `[]` and an
   upstream is configured. Only a provider without the capability relays.
5. **Relay semantics** — the relay fallback is passthrough per ADR-0027
   (amended by ADR-0033: the kind segment is stripped for
   `subsonic_upstream:kind:<up>` ids before the call, and response `song`
   entries are rewritten with the relaying `subsonic_upstream` prefix:
   `id`/`artistId`/`albumId` to `<subsonic_upstream>:<kind>:<external>` and
   `coverArt` to `<subsonic_upstream>:<artwork-id>`; no other normalization
   or rewriting). Only the native/provider path builds
   `SimilarSongs`. When relaying to `subsonic_upstream`, the
   `subsonic_upstream:` provider prefix is stripped per the existing relay
   rules; other prefixes pass through unchanged.
6. **No upstream, no capability** — empty envelope with HTTP 200 (not an
   error).
7. **Formats** — JSON and XML both supported, with `.view` and without.

## Tests

- Provider that overrides the hook returns its own list and never relays, even
  with an upstream configured.
- Provider without the capability + configured upstream -> relay, prefix
  `subsonic_upstream:` stripped.
- Other provider prefixes pass through untouched.
- No upstream -> empty envelope, HTTP 200.
- JSON and XML, with and without `.view`.

## Documentation

- `docs/subsonic-api.md` — new endpoints and parameters.
- `docs/compatibility.md` — similar-songs behaviour and relay rules.
- Provider guide (`docs/provider-template.md` / `docs/plugin-api/`) — the new
  hook and capability.
- `docs/plugin-api/CHANGELOG.md` — additive entry, no version bump.

## Consequences

- The `/rest/*` surface grows by two additive endpoints (frozen by ADR-0025
  only for the 1.2.0 scope; precedent: ADR-0026, ADR-0027).
- The plugin contract stays additive at v1.0; no breaking change.
- C-B (similar songs) may merge only after this ADR is Accepted; the roadmap
  edit in C-D flips the stale Status lines of ADR-0026/ADR-0027 to Accepted in
  the same pass.
