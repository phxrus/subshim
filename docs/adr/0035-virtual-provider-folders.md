# ADR-0035: Optional provider virtual folders in getMusicDirectory (1.8.1)

Status: Accepted
Date: 2026-12-29
Deciders: owner (directive 2026-12-29, item 216)
Related: docs/adr/0016-provider-contract-semantics.md;
docs/adr/0017-provider-capability-method-map.md;
docs/adr/0033-unified-id-scheme.md.

## Context

Candidate 9b0c9bb8 (item 196) regressed virtual provider folders that the
1.8.0 deployment carried as deferred patches p31 (core) and p32 (yandex
plugin). `getMusicDirectory` for a provider with its own hierarchy returned
the flat artist list at the root, and `<provider>:folder:<node>` answered
Subsonic error 70 because the service had no folder route.

The owner directive of 2026-12-29 approves lifting p31/p32 into 1.8.1 and
accepts the additive provider contract change needed for p31. The plugin API
v1.0 freeze (ADR-0016) stays intact: existing providers must keep loading and
behaving unchanged.

## Decision

### 1. Optional duck-typed provider method

A provider may expose an optional async method:

```python
async def get_folder(self, node_id: str) -> dict[str, object] | None: ...
```

with the payload contract:

```python
{
    "name": str,
    "folders": [{"id": str, "name": str}],
    "tracks": [Track],
    "albums": [Album],
}
```

The method is optional and detected at the service layer with
`getattr(provider, "get_folder", None)` / `callable`; it is **not** added to
the `MusicProvider` ABC, `PLUGIN_API_VERSION` stays `"1"`, and no
`ProviderFeature` or `CAPABILITY_METHOD_MAP` entry is added. Providers
without `get_folder` (for example `subsonic_upstream`) keep the existing
artist-list root and existing `getMusicDirectory` behavior.

### 2. Directory routing

- `<provider>` / `<provider>:root` calls `_folder_directory(provider, dir_id,
  "root")` when the provider has a callable `get_folder`; otherwise the root
  stays the current artist index (`getIndexes`).
- `<provider>:folder:<node>` routes to `_folder_directory(provider, dir_id,
  "<node>")` before album/artist typed-ID handling.
- Folder payload entries map as follows:
  - `folders` become `Directory(id=f"{provider.id}:folder:{folder['id']}")`
    with the folder name (falling back to its id) and `parent=dir_id`;
  - `albums` become directories through the existing `_album_dir_id` mapping,
    carrying title, artist, cover URL and year;
  - `tracks` become the directory's `children`.

### 3. Failure behavior

- An exception raised by `get_folder` is caught in the service, logged with
  the structured warning event `folder_lookup_failed` (`provider`, `node`,
  `error`), and treated as an empty/missing directory (`None`, which the
  Subsonic route renders as error code 70, never an HTTP 500).
- An unknown node or a provider returning `None`/an empty payload has the
  same `None` result (code 70, not 500).
- If the root folder lookup yields no directory, `_root_directory` falls back
  to the existing artist list, so a provider with a broken root node still
  serves a browsable root.

## Consequences

- Providers with `get_folder` expose their own folder tree in
  `getMusicDirectory` at the root and at nested `folder:` nodes; waves,
  collection and history nodes return subfolders, albums and tracks without
  any 500 responses.
- Existing providers and plugins are unaffected; no plugin_api version bump,
  ABC signature change, or new capability declaration is required.
- The yandex plugin implementation (p32) lives in the provider repository as
  a separate task; this ADR and the core change only define the contract.

## Tests

The core tests cover: root folder tree for a provider with `get_folder`
including the `root` node call; nested folder nodes (waves, collection,
history) mapping subfolders, albums and tracks; unknown node and `None`
payload returning `None`/code 70; `get_folder` exception emitting
`folder_lookup_failed` and returning `None` without HTTP 500; and providers
without `get_folder` keeping the existing artist-list root behavior.
