# Plugin API changelog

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
