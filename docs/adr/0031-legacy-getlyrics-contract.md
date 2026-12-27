# ADR-0031: Legacy getLyrics contract (value, metadata, miss shape, XML)

Status: Accepted
Date: 2026-12-27
Deciders: owner (item 140, 2026-12-27: "Approve ADR" for option
"Implement Subsonic lyrics.value + correct artist/title + miss/XML
semantics; update docs/tests")
Related: docs/adr/0019-provider-lyrics-contract.md;
docs/adr/0027-subsonic-compatibility-fixes.md

## Context

Subshim implements the legacy `GET /rest/getLyrics` endpoint natively, but
its response was only a stub with an empty `lyrics` element. After the first
implementation the `Lyrics` model carried `{artist, title}` with no `value`,
and `title` was populated from the first lyric line instead of the track
title. XML rendering also had no way to emit a value as element text while
`artist` and `title` are attributes in the Subsonic schema.

The owner approved changing this external contract (AGENTS.md §2 requires an
ADR for `/rest/*` contract changes).

## Decision

1. **Response model** — the legacy API model `Lyrics` has three string fields,
   each defaulting to `""`: `artist`, `title`, `value`.
2. **JSON shape** — `lyrics` is always a JSON object with all three keys:
   `{"artist": "...", "title": "...", "value": "..."}`.
3. **XML shape** — `artist` and `title` are attributes of the `<lyrics>`
   element and `value` is its text content:
   `<lyrics artist="..." title="...">value</lyrics>`. The response models
   provide an `xml_content()` mapping hook; the XML renderer supports the
   `@attribute` and `#text` keys and ElementTree escapes text and attribute
   values (including `&`, `<`, `>`, quotes and newlines in attributes).
4. **Hit semantics** — look up a matching library track (exact
   artist/title, case-insensitive, with a local file path) and serve its
   `.lrc` sidecar first, without a network call. Otherwise call LRCLIB `/get`
   with the request's `artist`/`title`; never call `/api/search`.
   - `value` is the plain lyrics text: parsed line values joined with `\n`.
     Synced timestamp stamps are stripped; synced lines win over plain lines
     when both are present. Legacy `getLyrics` carries no timestamps.
   - For a sidecar hit, `artist` and `title` come from the matched library
     track metadata.
   - For an LRCLIB hit, `artist` and `title` come from the request parameters
     (track metadata); LRCLIB's `artistName` is only an artist fallback when
     the `artist` parameter is omitted, and the title is never taken from a
     lyric line.
5. **Miss semantics** — when no sidecar exists and LRCLIB has no usable
   lyrics (404, empty/whitespace response, transport error or bad upstream
   status), return HTTP 200 with a normal `status: "ok"` success envelope
   containing an empty-value lyrics object:
   - JSON: `{"artist": "", "title": "", "value": ""}`
   - XML: `<lyrics artist="" title=""></lyrics>`
   No error envelope and no omitted `lyrics` element. Legacy LRCLIB requests
   use an artist/title-derived cache key so a miss for one query does not
   suppress lyrics for other legacy queries.
6. **Out of scope** — the OpenSubsonic `getLyricsBySongId` structured
   contract (`lyricsList.structuredLyrics`, `displayArtist`, `displayTitle`,
   `synced`, `line`, and empty `lyricsList` on miss) is unchanged. Provider
   and internal lyrics contracts (ADR-0019), the lyrics service/fetcher
   interfaces, `/api/search` prohibition, configuration keys and
   dependencies are unchanged. Synced timestamps remain available only
   through `getLyricsBySongId`; legacy `getLyrics` does not add them.

## Consequences

- Legacy clients receive usable plain lyrics text with correct metadata for
  both sidecar and LRCLIB tracks, and a consistent explicit miss shape in
  JSON and XML.
- Tests cover JSON and XML for sidecar and LRCLIB hits (synced and plain
  lines), metadata sourcing, miss shape and special-character/newline
  escaping.
- Docs (`docs/subsonic-api.md`, `docs/configuration.md`, `docs/lyrics.md`,
  `README.md`, `docs/faq.md`, `docs/compatibility.md`) describe the new
  contract and no longer call `getLyrics` an always-empty stub.
- No new configuration or dependency is introduced.
