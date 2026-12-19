# 0020 Lossless Quality Request Falls Back

Status: Accepted

Date: 2026-12-19

## Context

Contract decision 3a (issue phxrus/subshim#248): `Quality.LOSSLESS` passed to
`open_stream` is a request, not a mandate. A provider that has no lossless
stream for a track must fall back to the best available stream instead of
raising (`UnsupportedOperation`, `NotImplementedError`, or any error). The
consumer learns what was delivered solely through
`StreamHandle.content_type` — e.g. `audio/flac` when lossless is available,
`audio/mpeg` for a transcoded fallback.

## Decision

`Quality.LOSSLESS` remains an enum member, unchanged; `StreamHandle` and
`MusicProvider.open_stream` signatures are unchanged (no codec field, no new
`StreamHandle` attribute, no ABC/enum change).

`open_stream(track_id, *, quality)` treats `quality` as a hint:

- When the provider can serve lossless for `track_id`, return a `StreamHandle`
  whose `content_type` signals it (e.g. `audio/flac`, `audio/alac`).
- Otherwise return the best available stream with its real `content_type`
  (e.g. `audio/mpeg`) and do not raise.
- Unknown `Quality` values follow the same rule: fall back to best available
  instead of raising.

`content_type` is the only signal of what was delivered; callers must not infer
a codec or quality tier from anything else on the handle.

## Consequences

- Providers gain no new required method; the contract is behavioral and tested
  by `check_lossless_fallback` in `src/subshim/testkit/plugin.py`, wired into
  `test_conformance_lossless_fallback` in
  `src/subshim/testkit/conformance.py` and parametrized over every installed
  `subshim.providers` provider. Local (filesystem) and mocked subsonic both
  exercise the fallback path without raising.
- Docs (`docs/provider-template.md`, `### open_stream`) state that `quality` is
  a request and that lossless falls back to best available via `content_type`.
- Owner agreement: decision recorded as Accepted.

## Alternatives considered

- **Add a codec field to `StreamHandle`** — rejected. `content_type` already
  carries the media type (e.g. `audio/flac`); a redundant codec field would
  drift from it and add surface area.
- **Raise `UnsupportedOperation` when lossless is unavailable** — rejected.
  That makes `Quality.LOSSLESS` a mandate, breaking clients on providers
  without lossless; the contract requires a graceful fallback instead.
- **Make `open_stream` abstract with a lossless requirement** — rejected. That
  would force every provider to transcode or fail; fallback keeps providers
  simple and the contract satisfiable by all of them.
