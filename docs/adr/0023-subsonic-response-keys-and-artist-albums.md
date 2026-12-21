# 0023 Subsonic Response Keys and Artist Albums

Status: Accepted

Date: 2026-12-21

## Context

Item 39 P1 (Subsonic API compatibility for third-party clients over a
`subsonic_upstream` provider, including the PsySonic empty-library report)
exposed two contract questions.

First, the Subsonic response format requires each endpoint to return its
payload under the response key named after that endpoint:

- `getAlbumList` -> `albumList`
- `getAlbumList2` -> `albumList2`
- `search` -> `searchResult`
- `search2` -> `searchResult2`
- `search3` -> `searchResult3`

Before this decision, `getAlbumList2` shared the `getAlbumList` handler and
model and returned `albumList`; `search2` and `search` delegated to `search3`
and returned `searchResult3`. Agents and clients that read the endpoint-named
key (for example PsySonic's album crawl reading `albumList2`) therefore saw no
data even though the request succeeded.

Second, `Artist` in `src/subshim/core/models.py` had no field for an artist's
albums. The subsonic provider's `to_artist` parsed the upstream `getArtist`
`album` list only to compute `album_count`/`track_count` and discarded the
entries, so `/rest/getArtist` always returned `album: []`. Clients that browse
by artist (ID3 walk: `getArtists` -> `getArtist` -> `getAlbum`) saw no albums.

## Decision

### Endpoint-named response keys

Each endpoint returns the response key matching its own name, as required by
the Subsonic API specification and expected by third-party clients.

- `getAlbumList` returns `albumList` (unchanged).
- `getAlbumList2` returns `albumList2`.
- `search3` returns `searchResult3` (unchanged).
- `search2` returns `searchResult2`.
- `search` returns `searchResult`.

The payload inside the key keeps the same shape (`albumList`/`albumList2`
contain `album[].artist/song/...`, and the search responses contain
`artist/album/song`). API response models are split per key
(`AlbumList2Response`, `Search2Response`, `SearchResponse`) so XML and JSON
rendering both use the endpoint-named element.

### Artist.albums model extension

`Artist` gains one optional field:

```python
class Artist(BaseModel):
    ...
    albums: list[Album] = []
```

The field is additive and defaults to an empty list. Existing providers and
code that construct `Artist` without `albums` keep working; no `MusicProvider`
ABC signature, no `Track` field, no storage schema and no `config.yaml` format
changes. `SubsonicUpstreamProvider.to_artist` fills `albums` from the upstream
`getArtist` payload, and `/rest/getArtist` maps them to `album` entries.
`getMusicDirectory` uses `artist.albums` when present and keeps its existing
`get_album_list` fallback otherwise.

The extension is compatible because adding fields to `Artist` is allowed
without removing or renaming existing fields (AGENTS.md section 2), the
plugin_api v1.0 frozen surface in `scripts/check_plugin_api.py` does not
include `Artist`, and `albums` is derived metadata: it is not persisted in
SQLite and no migration is required.

The same P1 change also serves `getArtists` and `getSong` natively and
canonicalizes artist/album IDs. Those are additive endpoint/ID fixes and do not
change the `MusicProvider` ABC; this ADR records the response-key alignment
and the `Artist.albums` model extension.

## Consequences

- Clients that decode the Subsonic spec key per endpoint now receive
  `albumList2`, `searchResult2` and `searchResult` where appropriate; the
  response format matches the external contract instead of a mismatched key.
- `getAlbumList` and `search3` responses are unchanged for existing clients.
- Providers may populate `Artist.albums` when they already have the album list
  (as `subsonic_upstream` does); providers that leave it empty keep the
  existing fallback path.
- No database migration, plugin API bump, or configuration change follows from
  this decision.

## Alternatives considered

- **Keep the single response models and only rename the key** — rejected.
  Pydantic response models must declare the key name they serialize; one model
  cannot serve two different keys. Split models keep JSON and XML consistent.
- **Have clients read both keys** — rejected. The server cannot fix a client's
  decoder; the Subsonic contract names the key after the endpoint.
- **Add a `MusicProvider.get_artist_albums` method** — rejected. `MusicProvider`
  is the frozen plugin_api v1.0 contract (ADR-0011/ADR-0016); a new abstract or
  required method would break installed providers and require an ADR plus a
  plugin API version bump.
- **Make `/rest/getArtist` scan `get_album_list` and filter instead** — rejected.
  It adds an upstream request and fails for providers whose album list is not
  scoped or is paged; the existing `getMusicDirectory` fallback remains for
  providers without `Artist.albums`.
