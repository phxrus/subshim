# 0017 Provider Capability Method Map

Status: Accepted

Date: 2026-12-19

## Context

`CAPABILITY_METHOD_MAP` in `subshim.core.provider` maps each
`ProviderFeature` to a single method name (`dict[ProviderFeature, str | None]`).
`PLAYLISTS` mapped to `get_playlists` only, so the Subsonic provider's
`get_playlist` had no mapped method even though the provider implements both
playlist methods. Core issue phxrus/subshim#246 asked to cover both `get_playlists`
and `get_playlist` under `PLAYLISTS` before the 1.0.0 freeze.

Features with no mapped method yet (`STARRED`, `RATINGS`) map to `None`, which
fails the load check if declared — the favourites PR will map `STARRED` later.

## Decision

`CAPABILITY_METHOD_MAP` becomes `dict[ProviderFeature, list[str]]`. Each
`ProviderFeature` maps to a list of method names:

- `PLAYLISTS` -> `["get_playlists", "get_playlist"]` — a declared `PLAYLISTS`
  requires both methods on the provider class.
- `STARRED` -> `[]` (no method yet; the favourites PR maps it later).
- `RATINGS` -> `[]`.
- All other features keep their single method (e.g. `SEARCH` -> `["search"]`).

Every consumer of the map checks ALL mapped methods:

- `ProviderCandidateRegistry` load check in
  `src/subshim/core/provider_registry.py` fails a declared capability when any
  mapped method is missing from the provider class.
- `check_capabilities` and `check_capability_methods` in
  `src/subshim/testkit/plugin.py` iterate all mapped methods.
- `test_conformance_declared_capabilities` in
  `src/subshim/testkit/conformance.py` probes each mapped method on the live
  instance.

`ProviderFeature` itself is unchanged: no new enum members.

## Consequences

- A declared `PLAYLISTS` now requires `get_playlist` on the provider class as
  well as `get_playlists`; the Subsonic built-in provider implements both and
  still loads and passes conformance.
- The local provider does not declare `PLAYLISTS` and is unaffected.
- Declaring `STARRED` or `RATINGS` still fails the load check (empty list),
  unchanged behaviour under the old `None` mapping.
- Docs (`docs/provider-template.md`) describe the list-valued map and the
  `PLAYLISTS` dual-method rule.
- No ABC signature changes; installed providers are unaffected unless they
  declare `PLAYLISTS`.

## Alternatives considered

- **Keep `str | None` and add a separate `PLAYLISTS_METHODS` constant** —
  rejected. Two sources of truth for one map is fragile; the map itself should
  be list-valued.
- **Map `PLAYLISTS` to `get_playlists` only and probe `get_playlist` elsewhere** —
  rejected. The load check and conformance probe through `CAPABILITY_METHOD_MAP`,
  so an unmapped method is invisible to the contract.
