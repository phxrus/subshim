# 0019 Provider Lyrics Contract (LYRICS)

Status: Accepted

Date: 2026-12-19

## Context

Core issue phxrus/subshim#249 asks for a provider lyrics contract. `ProviderFeature`
has no `LYRICS` member, `CAPABILITY_METHOD_MAP` has no entry for it, and
`MusicProvider` has no `get_lyrics` method, so no provider can advertise lyrics
support through the capability system.

The change must be additive (ADR-0011): no existing signature changes, and
installed third-party providers keep working because the new `MusicProvider`
method carries a default. No built-in provider (local, subsonic) declares
`LYRICS` today, so nothing existing breaks. Lyrics fetching itself (the lrclib
adapter, the service layer) is implementation work for 0.5.0, not this
contract.

## Decision

`ProviderFeature` gains `LYRICS = "lyrics"`.

`CAPABILITY_METHOD_MAP` maps `LYRICS` to `["get_lyrics"]`.

`src/subshim/core/models.py` gains:

- `LyricsLine(text: str, start: int | None = None)` — one synced or plain
  line; `start` is the offset in milliseconds from the track start.
- `Lyrics(synced: bool = False, lines: list[LyricsLine] = [])` — the lyrics
  for a track; `synced` tells whether the `start` offsets are meaningful.

`MusicProvider` gains one optional method with a default:

- `async def get_lyrics(self, track_id: str) -> Lyrics | None` — default
  returns `None` (the provider knows of no lyrics). Override it when the
  provider serves a lyrics collection.

`track_id` follows the existing `get_track` docstring convention: the
external ID without the provider prefix.

`ProviderFeature` is otherwise unchanged.

Every consumer of the map checks all mapped methods:

- `ProviderCandidateRegistry` load check in
  `src/subshim/core/provider_registry.py` fails a declared capability when any
  mapped method is missing from the provider instance.
- `check_capabilities` and `check_capability_methods` in
  `src/subshim/testkit/plugin.py` require every mapped method defined on the
  provider class itself — inheriting the `MusicProvider` default is not
  enough for a declared `LYRICS`.
- `test_conformance_declared_capabilities` in
  `src/subshim/testkit/conformance.py` classifies `LYRICS` as
  may-be-empty (`get_lyrics` may return `None`).

## Consequences

- Provider authors gain an optional lyrics hook; nothing existing breaks. No
  provider implements `LYRICS` in this PR (Yandex lyrics comes separately,
  task #9).
- A provider that declares `LYRICS` must define `get_lyrics` on its class;
  the base default returning `None` is acceptable only when `LYRICS` is not
  declared.
- Docs (`docs/provider-template.md`) describe the `LYRICS` row and the
  declaration rule; the change is noted in `CHANGELOG.md`.

## Alternatives considered

- **Return `""` instead of `None`** — rejected. `None` matches `get_cover`
  and `get_track` conventions and lets the caller surface a 404.
- **Make `get_lyrics` abstract** — rejected. That would break installed
  providers; additive defaults (ADR-0014 pattern) keep them working.
- **Reuse `TrackMetadata.lyricist`** — rejected. That is a single credit
  field, not the lyrics text; a different concern.
