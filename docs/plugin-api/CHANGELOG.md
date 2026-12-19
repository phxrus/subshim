# Plugin API changelog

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
- **4.5.x follow-ups:** 4.5.2 adds a deprecation policy, 4.5.3 adds stage
  labels, 4.5.4 adds governance. None of these change v1.0.
- **ABC changes:** any change to the `MusicProvider` ABC from v1.0 requires an
  ADR + version bump per ADR-0016 (checked by the upcoming 4.5.5 conformance
  check). Changing the accepted extra token would break providers declaring
  `subshim-plugin-api-1`, so it is not done in v1.0.
