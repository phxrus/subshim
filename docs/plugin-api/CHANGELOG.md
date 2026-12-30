# Plugin API changelog

## plugin_api v1.0 (additive, unchanged major) — 2026-12-30

Playlist write methods under `PLAYLISTS` (ADR-0033 clarification, owner e2723).
`PLUGIN_API_VERSION` stays `"1"` and the `MusicProvider` ABC is unchanged.

- A provider may declare `PLAYLISTS` and override the existing optional
  `create_playlist`, `update_playlist` and `delete_playlist` methods; this is
  the playlist write support specified by ADR-0033. The write endpoints gate on
  `PLAYLISTS` plus the overridden method behavior, not on a new capability;
  `CAPABILITY_METHOD_MAP`, `ProviderFeature` and the ABC are unchanged.
- The Zvuk provider 0.3.0 is the first implementation of the optional playlist
  write overrides.

## plugin_api v1.0 (additive, unchanged major) — 2026-12-29 (subshim 1.8.1)

Optional provider virtual folders (ADR-0035, owner directive 2026-12-29).
`PLUGIN_API_VERSION` stays `"1"` and the `MusicProvider` ABC is unchanged:
existing providers and plugins keep loading and behaving unchanged.

- A provider may define the optional async `get_folder(node_id)` method
  returning `{"name": str, "folders": [{"id", "name"}], "tracks": [Track],
  "albums": [Album]}` (or `None`). The service detects it with
  `getattr`/`callable`; it is not added to the ABC, `ProviderFeature` or
  `CAPABILITY_METHOD_MAP`.
- `getMusicDirectory` for `<provider>` / `<provider>:root` uses the provider's
  `root` node when `get_folder` is present, and `<provider>:folder:<node>`
  resolves folder nodes. Providers without `get_folder` keep the existing
  artist-list root behavior.
- A `get_folder` exception logs the structured warning `folder_lookup_failed`
  and returns no directory (Subsonic error 70, never HTTP 500).

## plugin_api v1.0 (additive, unchanged major) — 2026-12-28 (subshim 1.8.0)

Additive enricher features for ISRC, artist genres, year and MusicBrainz IDs
(item 179). `PLUGIN_API_VERSION` stays `"1"`: existing enrichers and providers
keep loading unchanged, and `EnricherProvider`, `MetadataPatch` and
`AudioSource` keep their frozen surface.

- `ProviderFeature` adds four enricher-only members:
  `ISRC = "isrc"`, `ARTIST_GENRES = "artist_genres"`, `YEAR = "year"` and
  `MUSICBRAINZ = "musicbrainz"`. They have no `CAPABILITY_METHOD_MAP` entry;
  `ENRICHER_CAPABILITY_MAP` maps each of them to `["enrich"]`.
- `ENRICHER_PATCH_KEYS` maps `ISRC` to `isrc`, `ARTIST_GENRES` to
  `artist_genres`, `YEAR` to `year`, and `MUSICBRAINZ` to the four patch keys
  `musicbrainz_trackid`, `musicbrainz_albumid`, `musicbrainz_artistid` and
  `musicbrainz_albumartistid`.
- Enrichment patch validation enforces the declared feature patch keys, and
  the pipeline merges fields from multiple declared features in one enricher
  patch without dropping any; `subshim[testkit]` conformance accepts the new
  feature declarations and rejects undeclared new-feature patch keys.
- `scripts/check_plugin_api.py` continues to allow additive `ProviderFeature`
  members (including enricher-only members without a map entry) while keeping
  the existing strict frozen-surface checks.

## plugin_api v1.0 (additive, unchanged major) — 2026-12-28 (subshim 1.7.0)

Standard `updatePlaylist` add/remove parameters (item 170).
`PLUGIN_API_VERSION` stays `"1"`: existing providers and clients keep loading
and working unchanged.

- `MusicProvider.update_playlist` adds optional keyword-only parameters
  `song_indexes_to_add: list[int] | None = None`,
  `remove_song_ids: list[str] | None = None` and
  `remove_song_indexes: list[int] | None = None`, while keeping `name`,
  `comment` and `song_ids`. The router omits the new keywords when the
  corresponding client parameters are absent, so existing provider overrides
  keep receiving the original `name`/`comment`/`song_ids` call for existing
  clients.
- `SubsonicUpstreamProvider.update_playlist` forwards the new lists to the
  upstream client, which emits the standard `songIdToAdd`, `songIndexToAdd`,
  `songIdToRemove` and `songIndexToRemove` parameters in that fixed order.

## plugin_api v1.0 (additive, unchanged major) — 2026-12-27 (subshim 1.6.4)

Enricher plugin API freeze and testkit gaps (item 167). `PLUGIN_API_VERSION`
stays `"1"`: existing enrichers and providers keep loading unchanged.

- `scripts/check_plugin_api.py` now also freezes the enricher plugin API surface
  in `src/subshim/core/enricher.py`: `EnricherProvider` (declared attributes,
  method signatures, abstractness), `MetadataPatch` (fields, annotations,
  defaults), and `AudioSource` (declared attributes and method signatures). Any
  drift fails CI; the v1.0 contract has no ADR/version-bump escape.
- `subshim.core.enricher` exposes `ENRICHER_PATCH_KEYS`, the ADR-0025 normative
  feature-to-patch-keys table shared with the enrichment service and the
  testkit; no behavior or existing import path changes.
- `subshim[testkit]` enricher conformance validates bool `rate_limited`, a
  positive `refresh_interval_seconds`, non-mutation of input `Track` and
  `AudioSource`, and that returned `MetadataPatch` fields are limited to keys
  mapped to the declared capabilities; `--enricher <name>` selects enricher
  conformance cases like `--provider <name>` does for providers.

## plugin_api v1.0 (additive, unchanged major) — 2026-12-27 (subshim 1.6.0)

Enricher conformance support (1.6.0 A1). `PLUGIN_API_VERSION` stays `"1"`:
existing enrichers keep loading unchanged.

- `subshim.core.enricher` adds `select_enrichers_for_audio(enrichers, audio)`,
  the core selection helper shared by the enrichment service and the testkit:
  it returns every enricher when audio is available and filters out
  `requires_audio = True` enrichers when `audio` is `None`.

## plugin_api v1.0 (additive, unchanged major) — 2026-12-23 (subshim 1.3.0)

Similar songs / radio support added as optional `MusicProvider` methods with
defaults. `PLUGIN_API_VERSION` stays `"1"`: installed third-party providers keep
loading unchanged.

- `MusicProvider` adds optional `get_similar_songs(item_id, *, count=50)`;
  its default returns `[]`.
- `ProviderFeature` adds `SIMILAR_SONGS = "similar_songs"`; `CAPABILITY_METHOD_MAP[
  ProviderFeature.SIMILAR_SONGS]` maps to `["get_similar_songs"]`.
- New models `SimilarSongs`, `SimilarSongsResponse` (field `similarSongs`),
  and `SimilarSongs2Response` (field `similarSongs2`) for the
  `getSimilarSongs(.view)` and `getSimilarSongs2(.view)` routes.
- Routes relay to upstream (stripping the provider prefix from `id`) when no
  provider is found for the id prefix or when the provider does not override
  `get_similar_songs`.

## plugin_api v1.0 (additive, unchanged major) — 2026-12-21 (subshim 1.1.0)

Provider search offsets and year-filtered album lists (ADR-0026). The v1.0
contract stays backwards compatible and `PLUGIN_API_VERSION` stays `"1"`: the
new `MusicProvider` methods are optional and have defaults, so installed
third-party providers keep loading unchanged, and providers that do not declare
the new capabilities keep their current `search_all` / `get_album_list`
behaviour.

- `ProviderFeature` adds `SEARCH_OFFSETS = "search_offsets"` and
  `ALBUM_LIST_BY_YEAR = "album_list_by_year"`; existing members and values are
  unchanged.
- `CAPABILITY_METHOD_MAP[ProviderFeature.SEARCH_OFFSETS]` maps to
  `["search_page"]`, and
  `CAPABILITY_METHOD_MAP[ProviderFeature.ALBUM_LIST_BY_YEAR]` maps to
  `["get_album_list_by_year"]`.
- `MusicProvider` adds optional `search_page(query, *, song_count=20,
  song_offset=0, artist_count=10, artist_offset=0, album_count=10,
  album_offset=0) -> SearchResult`; its default ignores the offsets and
  delegates to `search_all(query, limit=song_count,
  artist_count=artist_count, album_count=album_count)`.
- `MusicProvider` adds optional `get_album_list_by_year(*, from_year=None,
  to_year=None, size=10, offset=0) -> list[Album]`; its default ignores the
  year bounds and delegates to `get_album_list("byYear", size=size,
  offset=offset)`.
- Declaring either capability requires the mapped method on the provider class
  itself; the testkit capability checks reject a declaration that only reaches
  the inherited default. No provider implements either capability in this
  change, so no provider behaviour changes.

## plugin_api v1.0 (additive, unchanged major) — 2026-12-22 (subshim 1.2.0)

Enricher plugin type additions (ADR-0025, Phase 1). The v1.0 contract stays
backwards compatible and `PLUGIN_API_VERSION` stays `"1"`: the new `MusicProvider`
methods are optional and have defaults, so installed third-party providers keep
loading unchanged.

Enricher additions:

- `ProviderFeature` adds `ACOUSTID = "acoustid"`, `BPM = "bpm"`, `MOOD = "mood"`,
  and `GENRE = "genre"`; existing members and values are unchanged.
- The four new members are enricher-only: `CAPABILITY_METHOD_MAP` is unchanged
  (same keys and values, per ADR-0017). `ENRICHER_CAPABILITY_MAP` maps each of
  the four to `["enrich"]`; `ENRICHER_FEATURES` is their frozenset.
- `scripts/check_plugin_api.py` treats `ProviderFeature` members as additive:
  new members are permitted under additive-only semver, while removals,
  renames and value changes still fail.

Enricher contract surface (ADR-0025, core/enricher.py):

- New module `subshim.core.enricher` with `AudioSource`, `EnricherProvider`
  (ABC), `MetadataPatch`, `ENRICHER_CAPABILITY_MAP`, `ENRICHER_FEATURES`, and
  `check_enricher_capabilities()`; `MusicProvider` gains no methods or
  attributes and `PLUGIN_API_VERSION` stays `"1"`.
- `EnricherProvider` declares `id`, `name`, `capabilities`
  (`frozenset[ProviderFeature]` drawn from the four enricher features),
  `priority = 100`, `rate_limited = False`,
  `refresh_interval_seconds = 90 * 24 * 60 * 60`, `requires_audio = False`,
  the abstract `enrich(track, *, audio=None) -> MetadataPatch`, and an
  optional no-op `close()`.
- `MetadataPatch` is the patch form of `TrackMetadata`: all `TrackMetadata`
  fields optional plus `bpm`, `mood`, `acoustid_id`, `acoustid_fingerprint`
  and `extra`; absent or `None` fields mean "no value" and never clear an
  existing value.
- `AudioSource` provides audio access (`track_id`, `local_path`,
  `content_type`, `async open_stream()`) for fingerprinting and analysis
  enrichers; metadata-only enrichers ignore it.
- `check_enricher_capabilities()` validates an enricher class: rejects a
  missing/non-`frozenset`/empty `capabilities`, unknown or provider-only
  features, and declared features without an `enrich` implementation.

## plugin_api v1.0 (additive, unchanged major) — 2026-12-21 (subshim 1.0.1)

Annotation support for the Subsonic upstream provider. The v1.0 contract stays
backwards compatible and `PLUGIN_API_VERSION` stays `"1"`: the new
`MusicProvider` methods are optional and have defaults, so installed
third-party providers keep loading unchanged.

- `MusicProvider` adds optional `get_starred_all`, `star_album`,
  `unstar_album`, `star_artist`, `unstar_artist`, `set_rating` and `scrobble`
  with defaults (collections default to empty/unsupported).
- `CAPABILITY_METHOD_MAP[ProviderFeature.RATINGS]` maps to
  `["set_rating", "scrobble"]` (previously `[]`). No provider could pass the
  load check with `RATINGS` before, so no existing provider breaks.
- `SubsonicUpstreamProvider` declares `STARRED` and `RATINGS`.

## plugin_api v1.0 (frozen under semver) — 2026-12-21 (subshim 1.0.0)

No plugin_api changes in subshim 1.0.0. The contract stays frozen at plugin_api
v1.0 and `PLUGIN_API_VERSION` stays `"1"` (src/subshim/core/provider.py:41).

With subshim 1.0.0, plugin_api v1.0 is the stable public contract under
semantic versioning: the `MusicProvider` ABC, `ProviderFeature`,
`CAPABILITY_METHOD_MAP`, `Track` fields, the `subshim-plugin-api-1` extra
handshake and the rest of the v1.0 surface stay backwards compatible across the
1.x line. A breaking change requires a major subshim release (2.0.0), a new
plugin_api major version (`PLUGIN_API_VERSION` `"2"`), and an ADR.

---

## plugin_api v1.0 (unchanged) — 2026-12-20 (subshim 0.5.0)

No plugin_api changes in subshim 0.5.0. The contract stays frozen at plugin_api
v1.0 and `PLUGIN_API_VERSION` stays `"1"` (src/subshim/core/provider.py:41).

---

## plugin_api v1.0 — 2026-12-19 (subshim 0.4.0)

The provider contract is frozen at plugin_api v1.0. The core constant stays
`PLUGIN_API_VERSION = "1"` (src/subshim/core/provider.py) and the mapping is:

```
plugin_api v1.0 == PLUGIN_API_VERSION == "1"
```

A community provider declares exactly one `Provides-Extra` named
`subshim-plugin-api-1` in its package metadata; core matches it against
`PLUGIN_API_VERSION` at discovery time without importing the provider's code
(ADR 0011). No existing provider declaration changes — a provider declaring
`subshim-plugin-api-1` keeps loading.

### What v1.0 covers

- `MusicProvider` ABC and its required/optional methods
  (`search`, `get_track`, `get_album`, `get_artist`, `open_stream`, plus the
  optional `search_all`, `get_all_artists`, `get_album_list`, `get_random_songs`,
  `get_songs_by_genre`, `get_playlists`, `get_playlist`, `create_playlist`,
  `update_playlist`, `delete_playlist`, `get_cover`, `get_lyrics`, `write_track`,
  `delete_track`, `get_starred`, `star`, `unstar`, `close`).
- `ProviderFeature` enum.
- `SearchResult` dataclass, `Quality` str Enum, `StreamHandle` plain class,
  `Track` pydantic model (`src/subshim/core/models.py`).
- `CAPABILITY_METHOD_MAP` per ADR 0017 (list-valued feature → method mapping).
- Contract semantics W1–W3 per ADR 0016
  (`LIBRARY_TRACKS` hierarchical traversal, remote provider judged only through
  a provider-supplied transport, one event loop per provider):
  docs/adr/0016-provider-contract-semantics.md.
- Capability method map: docs/adr/0017-provider-capability-method-map.md.

### Migration notes

- **Handshake unchanged:** the `subshim-plugin-api-1` extra handshake stays
  exactly as it is. A provider declaring `subshim-plugin-api-1` keeps loading;
  no code change is required for existing providers.
- **What stays:** `PLUGIN_API_VERSION = "1"`, the `MusicProvider` ABC with no
  signature changes, and all current optional-method defaults.
- **Delivered follow-ups:** the deprecation policy is in
  docs/plugin-api/deprecation.md, stage labels are `MANIFEST_STAGE_LABELS`
  (src/subshim/testkit/plugin.py:39-43), and governance is in
  docs/plugin-governance.md. None of these change v1.0.
- **ABC changes:** any change to the `MusicProvider` ABC from v1.0 requires an
  ADR + version bump per ADR-0016, guarded by scripts/check_plugin_api.py in
  the CI check job (ci.yml:34-36). Changing the accepted extra token would break
  providers declaring `subshim-plugin-api-1`, so it is not done in v1.0.
