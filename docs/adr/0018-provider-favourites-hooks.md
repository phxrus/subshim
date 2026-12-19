# 0018 Provider Favourites Hooks (STARRED)

Status: Accepted

Date: 2026-12-19

## Context

Core issue phxrus/subshim#247 asks for provider-side favourites (star/unstar)
hooks in Plugin API v1.0 before the 1.0.0 freeze. `ProviderFeature.STARRED`
already exists in the enum, but `CAPABILITY_METHOD_MAP` maps it to `[]`, so
declaring it fails the load check and no provider can advertise favourites
support. `ProviderFeature.RATINGS` stays mapped to `[]` and is not touched.

The change must be additive (ADR-0011): no existing signature changes, and
installed third-party providers keep working because the new `MusicProvider`
methods carry defaults. No built-in provider (local, subsonic) declares
`STARRED` today, so nothing existing breaks.

## Decision

`CAPABILITY_METHOD_MAP` maps `STARRED` to
`["get_starred", "star", "unstar"]` (ADR-0017's list-valued map). `RATINGS`
keeps `[]`.

`MusicProvider` gains three optional methods with defaults:

- `async def get_starred(self) -> list[Track]` — the tracks the user has
  starred/favourited at the provider. Default returns `[]`.
- `async def star(self, track_id: str) -> None` — add a track to the user's
  favourites. Default raises `UnsupportedOperation`.
- `async def unstar(self, track_id: str) -> None` — remove a track from the
  user's favourites. Default raises `UnsupportedOperation`.

`track_id` follows the existing `get_track` docstring convention: the external
ID without the provider prefix. Starring an already-starred track and
unstarring a not-starred track are idempotent and do not raise.

`ProviderFeature` itself is unchanged: no new enum members.

Every consumer of the map checks all mapped methods:

- `ProviderCandidateRegistry` load check in
  `src/subshim/core/provider_registry.py` fails a declared capability when any
  mapped method is missing from the provider instance.
- `check_capabilities` and `check_capability_methods` in
  `src/subshim/testkit/plugin.py` require every mapped method defined on the
  provider class itself — inheriting the `MusicProvider` default is not enough
  for a declared `STARRED`.
- `test_conformance_declared_capabilities` in
  `src/subshim/testkit/conformance.py` classifies `STARRED` as both
  may-be-empty (`get_starred` may return `[]`) and action (`star`/`unstar` are
  not probed against a live upstream without a transport/fixture).

## Consequences

- Provider authors gain three optional favourites hooks; nothing existing
  breaks. No provider implements `STARRED` in this PR (Yandex support comes
  separately, task #9).
- A provider that declares `STARRED` must define `get_starred`, `star` and
  `unstar` on its class; declaring `RATINGS` still fails the load check.
- Docs (`docs/provider-template.md`) describe the `STARRED` row and the
  declaration rule; the change is noted in `CHANGELOG.md`.

## Alternatives considered

- **Map `STARRED` to `get_starred` only** — rejected. `star`/`unstar` are part
  of the favourites contract and must be visible to the load check and
  conformance through `CAPABILITY_METHOD_MAP`.
- **Make the new ABC methods abstract** — rejected. That would break installed
  providers; additive defaults (ADR-0014 pattern) keep them working.
