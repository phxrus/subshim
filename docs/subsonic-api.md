---
modified: 2026-12-09T23:36:30+05:00
---

# Subsonic / OpenSubsonic API Specification

Subshim implements Subsonic API v1.16.1 (OpenSubsonic compatible). This
document lists supported endpoints, request/response formats, and
deviations. 35 endpoints are mounted (each also with the `.view` suffix).

**Base path:** `/rest`
**Formats:** JSON (default), XML (via the `f=xml` query param)
**Auth:** HTTP Basic Auth or query params `u`/`p` (plaintext or legacy
`enc:<hex>`, plus `v`); token-auth `t`/`s` is supported (see
[Authentication](#authentication))

---

## Common parameters

| Parameter | Type | Description |
|---|---|---|
| `u` / `username` | string | Client username |
| `p` / `password` | string | Password (plaintext or legacy `enc:<hex>` UTF-8 encoding) |
| `t` / `token` | string | Token (MD5(password + salt)) — supported |
| `s` / `salt` | string | Salt for the token — supported |
| `v` / `version` | string | Client API version (for example `1.16.1`) |
| `c` / `client` | string | Client identifier |
| `f` / `format` | `json` \| `xml` | Response format (default `json`) |

**The response is always wrapped:**

```json
{
  "subsonic-response": {
    "status": "ok",
    "version": "1.16.1",
    "type": "subshim",
    "serverVersion": "1.0.0"
  }
}
```

`type` is `subshim` (or `navidrome` if you are emulating one for compatibility with clients that refuse unknown server types).

Relayed responses (`getScanStatus`, `getArtistInfo2`, `getAlbumInfo2`, legacy `getArtistInfo`, `getAlbumInfo`, and any unknown `/rest/*` forwarded to the configured upstream) are normalized so that `type` is `subshim` and `serverVersion` matches the installed subshim version; all other envelope fields and the upstream payload pass through unchanged, except for the Info2/legacy info synthesis described below. Error envelopes returned by subshim itself already carry `type: subshim` and are unchanged.

### Required created/changed timestamps

OpenSubsonic objects with required timestamps always emit them in both JSON
and XML (never omitted as `null`):

- `created` on AlbumID3 / AlbumID3WithSongs (`AlbumEntry` / `AlbumDetail`)
  and ArtistID3 / ArtistWithAlbumsID3 (`ArtistEntry` / `ArtistDetail`);
- `created` and `changed` on `PlaylistEntry` / `PlaylistDetail` (playlist
  list and detail responses).

Source-provided `created` / `changed` values pass through normalized to ISO
8601 UTC. When `created` is missing or invalid, Subshim resolves it in this
order: the object's `downloaded_at`, `added_at`, `changed`, release `year`
as January 1 midnight UTC, then the fixed fallback
`1970-01-01T00:00:00Z`. Invalid or zero years use the fixed fallback.
Playlist `changed` is the source `changed` value when valid, otherwise the
resolved `created` value. The same rules apply to objects aggregated through
the `subsonic_upstream` provider.

**Error:**
```json
{
  "subsonic-response": {
    "status": "failed",
    "version": "1.16.1",
    "error": {
      "code": 10,
      "message": "Required parameter 'u' is missing"
    }
  }
}
```

**Error codes:**
- 0: Generic error
- 10: Required parameter missing
- 20: Network error
- 30: Wrong username/password
- 40: User not authorized for this operation
- 50: Trial expired (not used)
- 60: Not found

---

## Supported endpoints (MVP)

### Ping / Info

|Method|Description|
|---|---|
|`GET /rest/ping`|Availability check. Returns `status: "ok"`.|
|`GET /rest/getLicense`|License information (valid for clients).|
|`GET /rest/authenticate`|Implemented locally, never relayed to an upstream. Validates credentials and returns the authenticated user object (same shape as `getUser`); invalid credentials return Subsonic error code 40.|
|`GET /rest/getUser`|Authenticated user object: username, email, roles, and `folder` list (`[1]`). The synthetic `guest` user (guest mode) has all roles `false`.|

### Navigation / Library

|Method|Parameters|Description|
|---|---|---|
|`GET /rest/getMusicFolders`|—|List of "music folders" (in Subshim: the list of upstreams).|
|`GET /rest/getIndexes`|`ifModifiedSince` (optional)|Artist index grouped by first letter (`A`–`Z`; non-Latin and digits go into `#`). `lastModified` reflects the upstream last scan time when available. Aggregates across the same ADR-0034 participants as `getArtists`; provider errors are skipped with a warning and all-fail returns an empty index.|
|`GET /rest/getArtists`|`musicFolderId` (optional)|ID3 artist index (`artists.index[].artist`), same grouping as `getIndexes`, with the same `lastModified` value. Aggregated across every enabled+loaded provider with `search_target: true` in config order plus the default provider always included (fallback default-only when no provider is a search target). Same-name artists stay separate with provider-qualified canonical IDs; only identical canonical IDs are deduplicated (first occurrence in participant order). Ordering is letter (`#`, `A`–`Z`), then casefolded name, then canonical ID. Provider timeouts, open circuit breakers and errors are skipped with a warning (partial results returned); when all participants fail the endpoint returns the Subsonic `status: failed` envelope with code 0.|
|`GET /rest/getAlbumArtists`|`musicFolderId` (optional)|ID3 album artist index (`albumArtists.index[].artist`), same aggregation, grouping, deduplication, ordering and failure semantics as `getArtists`, plus `albumArtists.ignoredArticles` (empty string: no leading-article grouping). The albumartist role filter runs per provider before the merge: keeps artists whose `roles` contains `albumartist` (case-insensitive), and providers that supply no `roles` metadata keep their full list (same list as `getArtists`).|
|`GET /rest/getMusicDirectory`|`id` (required)|Contents of a folder/album/artist by ID. Strictly single-provider: provider-prefixed IDs route to that provider, unprefixed IDs to the default provider, provider roots and virtual folders are provider-scoped, and there is no global root or cross-provider aggregation (see `getMusicDirectory` below). Accepts canonical IDs and raw upstream artist/album IDs.|
|`GET /rest/getAlbum`|`id` (required)|Album info plus track list.|
|`GET /rest/getArtist`|`id` (required)|Artist info plus albums.|
|`GET /rest/getSong`|`id` (required)|Song metadata (`song`). Accepts provider-prefixed and bare upstream IDs: prefixed IDs route only to that provider; bare IDs probe the default provider first, then the remaining providers in registration/config order (first provider that resolves wins).|
|`GET /rest/getAlbumList`|`type` (`newest`, `random`, `frequent`, `recent`, `alphabeticalByName`, `alphabeticalByArtist`, `highest`, `starred`, `byYear`), `size`, `offset`, `musicFolderId`, `fromYear`, `toYear`|Album lists (`albumList`). Aggregated across the ADR-0034 participants (enabled+loaded `search_target: true` providers in config order plus the default provider always included; default-only fallback when no search target; empty list when no provider is loaded). The same `size`/`offset` (and resolved `byYear` bounds) are forwarded to every participant concurrently under its per-provider timeout and failure isolation. Results are deduplicated by exact canonical album ID (first occurrence in participant order wins), interleaved round-robin across participants in participant order, and truncated to `size` after interleaving; `type=random` merges each participant's random slice the same way. `NotImplementedError`/`UnsupportedOperation` from a participant counts as empty; partial failures return `status: ok` with a warning; all participants failing returns the existing `status: failed` envelope (code 0). Repeated `musicFolderId` restricts participants as described in `musicFolderId filtering` below.|
|`GET /rest/getAlbumList2`|`type` (`newest`, `random`, `frequent`, `recent`, `alphabeticalByName`, `alphabeticalByArtist`, `highest`, `starred`, `byYear`, `byGenre`), `size`, `offset`, `musicFolderId`, `fromYear`, `toYear`, `genre`|Album lists in ID3 format (`albumList2`, OpenSubsonic), with the same aggregation, forwarding, merge, dedupe, truncation and failure semantics as `getAlbumList`. `type=byGenre` requires `genre` and filters the aggregated `alphabeticalByName` album list (case-insensitive genre match, title order preserved, then `offset`/`size` sliced); unknown or missing `genre` returns an empty list (`status: ok`).|
|`GET /rest/getGenres`|—|All genres (`genres.genre[]`, OpenSubsonic), aggregated from the same album list path: each entry has `value` (display genre string as supplied), `songCount` (sum of albums' track counts) and `albumCount` (number of albums); albums without a genre are skipped and genres are grouped case-insensitively (`casefold`), sorted by `albumCount` descending then `value.casefold()` ascending. Native endpoint: never relayed to an upstream passthrough; returns an empty `genres.genre` envelope with HTTP 200 when the library has no albums/genres (relay catch-all is not used when the native route is mounted).|
|`GET /rest/getRandomSongs`|`size`, `genre`, `fromYear`, `toYear`, `musicFolderId`|Random tracks.|
|`GET /rest/getSongsByGenre`|`genre`, `count`, `offset`|Tracks by genre.|
|`GET /rest/getSimilarSongs`|`id` (required), `count` (optional)|Tracks similar to a track, returned in `similarSongs` (or `similarSongs2`). Native when the provider declares `ProviderFeature.SIMILAR_SONGS` and defines `get_similar_songs`; otherwise relays to upstream. Returns empty envelope with HTTP 200 when no provider/upstream handles it.|
|`GET /rest/getSimilarSongs2`|`id` (required), `count` (optional)|Same as `getSimilarSongs`, returned in `similarSongs2`.|

Artist records returned in `getIndexes` (`indexes.index[].artist[]`),
`getArtists` (`artists.index[].artist[]`), `search3` (`searchResult3.artist[]`),
`getAlbumArtists` (`albumArtists.index[].artist[]`), `getMusicDirectory` when
the directory is an artist (`directory`), and `getArtist` (`artist`) carry the
Subsonic/OpenSubsonic artist fields:
`id`, `name`, `coverArt`, `albumCount`, `roles`, `sortName`, `musicBrainzId`
`artistImageUrl` and `created`. `created` is always present (see
[Required created/changed timestamps](#required-createdchanged-timestamps)).
`coverArt` is the same value `getArtist` returns for the
artist. The fields come from the provider's list payload (for example upstream
`getArtists` ArtistID3 entries) without a per-artist `getArtist` request;
optional fields the provider does not supply are omitted. The local provider
derives `roles` (`albumartist`, `artist`, `maincredit`) and `sortName` from its
scanned folders.

Album entries returned in `getAlbumList` (`albumList.album[]`),
`getAlbumList2` (`albumList2.album[]`, including `type=byGenre`),
`search`/`search2`/`search3` (`searchResult*.album[]`), `getArtist`
(`artist.album[]`), and `getStarred`/`getStarred2` (`starred*.album[]`)
carry the Subsonic/OpenSubsonic album fields: `id`, `name`, `album`, `title`,
`coverArt`, `artist`, `artistId`, `parent`, `isDir`, `isVideo`, `songCount`,
`duration`, `year`, `genre`, `artists`, `song` and `created` (`created` is
always present; see
[Required created/changed timestamps](#required-createdchanged-timestamps)).
`album` and `title` mirror the album name; `parent` is the canonical artist
id when the album has a known artist id (omitted otherwise); `isDir` is
`true` and `isVideo` is `false`; `artists` is a list of minimal ArtistID3
references (`id` and `name` only, the required fields) for the album artist
when its id is known (empty otherwise); `song` is an array of song entries
(empty for aggregated album lists). `created` is normalized as described
above; artist `albumCount` values remain integers per the OpenSubsonic
schema.

### Search

|Method|Parameters|Description|
|---|---|---|
|`GET /rest/search3`|`query` (required), `offset`, `limit`, `songOffset`, `artistOffset`, `albumOffset`, `artistCount`, `albumCount`, `songCount`, `musicFolderId`|Full-text search (`searchResult3`, OpenSubsonic). Repeated `musicFolderId` restricts participants as described in `musicFolderId filtering` below.|
|`GET /rest/search2`|`query`, `offset`, `limit`, `songOffset`, `artistOffset`, `albumOffset`, `artistCount`, `albumCount`, `songCount`, `musicFolderId`|Legacy search (`searchResult2`, same results as search3). Repeated `musicFolderId` restricts participants as described in `musicFolderId filtering` below.|
|`GET /rest/search`|`query`, `offset`, `limit`|Legacy search (`searchResult`, same results as search3).|

All three search endpoints use the ADR-0034 participants (enabled+loaded
`search_target: true` providers in config order plus the default provider
always included; default-only fallback when no search target; empty result
when no provider is loaded). A participant that raises
`NotImplementedError`/`UnsupportedOperation` contributes an empty result;
timeouts, open circuit breakers and runtime errors are skipped with a warning
and partial results return `status: ok`; when all participants fail the
endpoint returns the existing `status: failed` envelope (code 0) with HTTP 200.

Every endpoint returns the response key named after it: `getAlbumList` →
`albumList`, `getAlbumList2` → `albumList2`, `search3` → `searchResult3`,
`search2` → `searchResult2`, `search` → `searchResult`. See
[ADR-0023](adr/0023-subsonic-response-keys-and-artist-albums.md).

### Search offsets and album-list year bounds

Per [ADR-0026](adr/0026-provider-search-offsets-and-year-filter.md), these
parameters are forwarded per participant only when that participant declares
the corresponding capability; otherwise the legacy behavior is kept for that
participant.

- `search3` and `search2` accept `songOffset`, `artistOffset` and
  `albumOffset` (non-negative integers, default `0`). The legacy `offset` and
  `limit` parameters remain accepted as aliases for `songOffset` and
  `songCount`; when both spellings are supplied, `songOffset` / `songCount`
  win. `/rest/search` maps its `offset` / `limit` to `song_offset` /
  `song_count` (artist and album offsets are `0`). Negative or non-integer
  offsets and counts return Subsonic error code 10.
- When a participating provider declares `ProviderFeature.SEARCH_OFFSETS`
  (`search_page`), Subshim forwards all per-type counts and offsets (still
  under the per-provider timeout and failure isolation). Otherwise it calls
  the legacy `search_all` without offsets: the request succeeds with
  `status: ok`, the first page is returned, and a client that increases
  `songOffset` receives the same page again. With multiple participating
  providers, every capable target receives the same offsets and results are
  interleaved round-robin across participants in participant order per type
  (songs, artists, albums), with songs deduplicated (first occurrence in
  participant order wins) and each type truncated to its requested count
  after interleaving; exact pagination is guaranteed only for a single
  participant (a single participant keeps its own order; approximate with
  multiple participants, same precedent as ADR-0026).
- `getAlbumList` and `getAlbumList2` accept `type=highest` and, for
  `type=byYear`, optional `fromYear` / `toYear` integers. Non-integer values
  and negative years return Subsonic error code 10. When a bound is omitted
  it defaults to `fromYear=2000` and `toYear=<current UTC year>`; explicit
  values including `0` are passed through, and `fromYear > toYear` is passed
  through unchanged (OpenSubsonic reverse chronological ordering). Bounds are
  ignored for `type` values other than `byYear`.
- For `type=byYear`, each participant that declares
  `ProviderFeature.ALBUM_LIST_BY_YEAR` (`get_album_list_by_year`) receives the
  resolved bounds, `size` and `offset`; every other participant is called via
  `get_album_list("byYear", size=size, offset=offset)` and ignores the bounds.
  The same `size` and `offset` are forwarded to every participant, so album
  list pagination is exact for a single participant and approximate with
  several participants (dedupe by exact canonical album ID with the first
  occurrence in participant order winning, interleave round-robin across
  participants in participant order, then truncate to `size`; a single
  participant keeps its own order). `type=random` merges each participant's
  random slice the same way.

### musicFolderId filtering

`getAlbumList`, `getAlbumList2`, `search2` and `search3` accept a repeated
`musicFolderId` query parameter (as do `getIndexes`, `getArtists` and
`getAlbumArtists`). Each value is a registry provider ID as listed by
`getMusicFolders`; values are trimmed and empty/blank values are treated as
absent (normal full aggregation). Repeated IDs form a union.

`musicFolderId` selects aggregation participants: when one or more values are
supplied, only the matching registered providers contribute (in their normal
registration order) and the usual per-endpoint merge, dedupe and interleave
rules apply to that participant set. It does not filter items inside one
provider's results. An unknown ID matches no provider and returns an empty
result with `status: ok` (same as `getArtists`); with a single selected
participant the merge/interleave is a no-op and the provider's own order is
kept.

Provider contracts are unchanged: a selected provider that cannot serve the
endpoint (including a provider selected by ID that is not a normal search
participant, or one raising `NotImplementedError`/`UnsupportedOperation`) is
not exposed to a provider-contract change and contributes an empty result
instead of crashing the request. Existing failure isolation still applies to
participants that serve the endpoint (partial failures return `status: ok`,
all-fail returns the code-0 failed envelope).

The deprecated legacy `/rest/search` endpoint does not declare a
`musicFolderId` parameter in Subsonic/OpenSubsonic, so it keeps full
aggregation across all participants; clients that need folder restriction use
`search2` or `search3`.

### Stream / Download

|Method|Parameters|Description|
|---|---|---|
|`GET /rest/stream`|`id` (required), `format`, `bitRate`, `timeOffset`, `size`, `maxBitRate`|Stream a track. Supports the `Range` header.|
|`GET /rest/download`|`id` (required)|Download a file (Content-Disposition: attachment).|

### Cover art

|Method|Parameters|Description|
|---|---|---|
|`GET /rest/getCoverArt`|`id` (required), `size` (optional)|Album/track/artist cover art. Accepts canonical IDs, raw cover art IDs, and bare upstream IDs (default provider first, then remaining providers in registration/config order; prefixed IDs never fall back); HTTP 404 when artwork is missing.|

### Playlists, ratings, scrobble

|Method|Parameters|Description|
|---|---|---|
|`GET/POST /rest/getPlaylists`|—|List playlists.|
|`GET/POST /rest/getPlaylist`|`id`|Playlist tracks.|
|`GET/POST /rest/createPlaylist`|`name`, `songId*`|Create a playlist; returns the created `playlist` object with its `id`.|
|`GET/POST /rest/updatePlaylist`|`playlistId`, `name`, `comment`, `songIdToAdd*`, `songIndexToAdd*`, `songIdToRemove*`, `songIndexToRemove*`, legacy `songId*`|Update a playlist: rename/comment and add or remove songs by id or 0-based index.|
|`GET/POST /rest/deletePlaylist`|`playlistId`|Delete a playlist.|
|`GET /rest/star`|`id`, `albumId`, `artistId`|Add to favourites.|
|`GET /rest/unstar`|`id`, `albumId`, `artistId`|Remove from favourites.|
|`GET /rest/setRating`|`id`, `rating` (0–5)|Rate a track.|
|`GET /rest/scrobble`|`id`, `submission`, `time`|Record a play. Accepts provider-prefixed and bare upstream IDs (bare IDs probe the default provider first, then remaining providers in registration/config order); always answers HTTP 200.|
|`GET /rest/getStarred`|—|Favourites (v1 format).|
|`GET /rest/getStarred2`|—|Favourites (ID3 format).|

Playlist methods are mounted both as `GET` and `POST` (Subsonic clients  
traditionally send them as `POST`). Every method also accepts the  
`.view` suffix (for example, `getPlaylist.view`), handled by the same  
handler.

`updatePlaylist` accepts the standard repeated parameters `songIdToAdd` /
`songIndexToAdd` for additions and `songIdToRemove` / `songIndexToRemove` for
removals. The legacy `songId` parameter remains an alias for `songIdToAdd`;
when both are supplied, `songIdToAdd` wins. Each list preserves request order
and duplicates.

All remove and add lists are forwarded in a single provider/upstream
`updatePlaylist` request, in the fixed parameter order `songIdToAdd`,
`songIndexToAdd`, `songIdToRemove`, `songIndexToRemove`; Subshim never merges,
sorts, or drops values. A combined remove+add request is therefore
deterministic at the Subshim wire boundary, and the selected provider/upstream
applies its standard `updatePlaylist` semantics to the complete request.
Indexes must be non-negative integers; a non-integer or negative index returns
Subsonic error code 10.

Playlist IDs emitted by `getPlaylists`, `getPlaylist` and `createPlaylist` use
the canonical form `<provider>:playlist:<external>`. `getPlaylists` keeps its
single-provider selection (the default provider when it declares `PLAYLISTS`
and implements `get_playlists`, otherwise the first provider that does; an
empty `playlists` envelope when none qualifies) and does not merge providers.
`getPlaylist` routes by the provider prefix of `id` (first `:` split), and the
selected provider must declare `PLAYLISTS` and implement `get_playlist`. An
unqualified id routes to the default provider; legacy two-segment
`<provider>:<external>` ids remain accepted; an optional `playlist:` kind
segment is stripped before the provider call. An unknown provider prefix, a
provider without the capability or method, and a missing playlist return error
code 70 (`Playlist not found`).

`updatePlaylist` (`playlistId`) and `deletePlaylist` (`id`) route by the
playlist-id provider prefix with the same legacy, unqualified and kind-strip
rules, and never write across providers. `createPlaylist` uses the default
provider. Playlist writes require the selected provider to declare `PLAYLISTS`
and override the write method; a provider without the capability or write
override is never called, and the endpoint keeps the failed envelope with code
0 and the existing `Create playlist failed: ...` / `Update playlist failed:
...` / `Delete playlist failed: ...` message (`No provider available` when no
provider exists). An unknown update/delete target returns error code 70
(`Playlist not found`). `PLAYLISTS` remains read-only in plugin_api v1.0 and
playlist sync (ADR-0021) stays pull-only.

### Lyrics

|Method|Parameters|Description|
|---|---|---|
|`GET /rest/getLyricsBySongId`|`id` (required)|Returns OpenSubsonic `lyricsList.structuredLyrics` for a track. Synced lyrics carry millisecond start stamps; plain (unsynced) lyrics are returned without stamps. When LRCLIB has nothing for the track or is unreachable, the response is an empty `lyricsList` with HTTP 200.|
|`GET /rest/getLyrics`|`artist`, `title` (both optional)|Legacy lyrics by artist/title. Looks up a matching library track's `.lrc` sidecar first, then LRCLIB `/get`. On a hit, `lyrics.value` is the plain lyrics text (parsed line values joined with `\n`, timestamps stripped), and `lyrics.artist`/`lyrics.title` come from track metadata (the matched library track for a sidecar hit; the request parameters for an LRCLIB hit, never the first lyric line). JSON returns `{"artist":"...","title":"...","value":"..."}`; XML returns `<lyrics artist="..." title="...">value</lyrics>` with escaped text/attributes. On a miss, HTTP 200 success envelope with an empty-value lyrics object: `{"artist":"","title":"","value":""}` in JSON and `<lyrics artist="" title=""></lyrics>` in XML.|

Lyrics come from [LRCLIB](https://lrclib.net) and `.lrc` sidecars natively:
Subshim queries LRCLIB directly instead of relaying the request to an
upstream, and legacy `getLyrics` checks a matching library track's `.lrc`
sidecar before LRCLIB. The LRCLIB client is configured under `lyrics` in
`config.yaml` (`base_url`, `timeout_seconds`, `user_agent`) — see
[docs/configuration.md](configuration.md).

Every method also accepts the `.view` suffix (for example,
`getLyricsBySongId.view`), handled by the same handler.

### `.lrc` sidecar on download

When a track download runs and LRCLIB returns lyrics, Subshim writes an `.lrc`
file next to the audio file with the same stem and parent directory (for
example, `downloads/Artist/Title.lrc` next to
`downloads/Artist/Title.mp3`). Synced lyrics are written with timestamps;
unsynced lyrics are written as plain lines. If LRCLIB returns nothing, no
sidecar is written. A failed sidecar write is logged and never fails the
download. `download.enabled` only gates the background download that a stream
request triggers; the sidecar is written whenever a download runs and LRCLIB
returns lyrics.

For a fresh download, lyrics are fetched from LRCLIB once and the same result
is reused for the `.lrc` sidecar and, when `tagging.embed_lyrics` is enabled,
for the lyrics tag.

### `[au:]` tag and escaping

When LRCLIB provides an artist, rendered LRC output begins with an
`[au:<artist>]` metadata tag so players can display the artist alongside the
lyrics. The artist string is sanitised before embedding: control characters
(including `\r` and `\n`) and `]` are stripped so the tag can never span
multiple lines or be closed early by the artist string itself. When the artist
is unknown (LRCLIB provides none), the `[au:]` tag is omitted entirely.

### Podcasts / Video / Other (out of scope)

Not implemented in MVP. They return empty lists or 404.

---

## Response examples

### ping

```json
{
  "subsonic-response": {
    "status": "ok",
    "version": "1.16.1",
    "type": "subshim",
    "serverVersion": "1.0.0"
  }
}
```

### authenticate

```json
{
  "subsonic-response": {
    "status": "ok",
    "version": "1.16.1",
    "type": "subshim",
    "serverVersion": "1.0.0",
    "user": {
      "username": "player",
      "email": "",
      "scrobblingEnabled": true,
      "adminRole": true,
      "settingsRole": true,
      "downloadRole": true,
      "uploadRole": true,
      "playlistRole": true,
      "coverArtRole": true,
      "commentRole": true,
      "podcastRole": true,
      "shareRole": true,
      "videoConversionRole": true,
      "folder": [1]
    }
  }
}
```

`authenticate` is served locally for the same credential paths as `ping`
(HTTP Basic, `u`+`p`, and `u`+`t`+`s` token auth); it is never relayed to an
upstream. Invalid credentials return HTTP 200 with `status: "failed"` and
`error.code: 40`. The contract is recorded in ADR-0027.

### getMusicFolders

```json
{
  "subsonic-response": {
    "status": "ok",
    "version": "1.16.1",
    "musicFolders": {
      "musicFolder": [
        { "id": "yandex", "name": "Yandex Music" },
        { "id": "navidrome", "name": "Navidrome" }
      ]
    }
  }
}
```

### getUser

```json
{
  "subsonic-response": {
    "status": "ok",
    "version": "1.16.1",
    "user": {
      "username": "player",
      "email": "",
      "scrobblingEnabled": true,
      "adminRole": true,
      "settingsRole": true,
      "downloadRole": true,
      "uploadRole": true,
      "playlistRole": true,
      "coverArtRole": true,
      "commentRole": true,
      "podcastRole": true,
      "shareRole": true,
      "videoConversionRole": true,
      "folder": [1]
    }
  }
}
```

The native route and its contract are recorded in
[ADR-0022](adr/0022-guest-mode-and-getuser-endpoint.md).

### getIndexes

```json
{
  "subsonic-response": {
    "status": "ok",
    "version": "1.16.1",
    "indexes": {
      "lastModified": "2026-01-15T10:30:00Z",
      "index": [
        {
          "name": "A",
          "artist": [
            {
              "id": "yandex:artist:123",
              "name": "Artist Name",
              "coverArt": "ar-123",
              "albumCount": 2,
              "roles": ["albumartist", "artist", "maincredit"],
              "sortName": "Artist Name",
              "musicBrainzId": "00000000-0000-0000-0000-000000000000",
              "artistImageUrl": "https://img.example/artist.jpg"
            }
          ]
        }
      ]
    }
  }
}
```

Grouping:
- Group `name` is the first letter of the artist name, uppercased;  
    non-Latin letters and digits go into group `#`.
- Groups are sorted alphabetically (`#` comes first); artists within a  
    group are sorted by name case-insensitively.
- Duplicate artists (same name) are collapsed.
- Empty library or provider error -> empty `index`, not an error.
- `lastModified` comes from the configured upstream's `getScanStatus.lastScan`
    when available (currently the built-in `subsonic_upstream` provider); when
    the provider has no scan status it falls back to the fixed ISO-8601 value
    `2026-01-01T00:00:00Z`. The response field remains an ISO-8601 string.

### getMusicDirectory

`getMusicDirectory` is strictly single-provider and does not aggregate across
providers. Provider-prefixed IDs (`<provider>:...`) route to that provider
([ADR-0007](adr/0007-provider-selection.md) §1/§2), unprefixed IDs route to the
default provider, and provider roots and virtual folders are provider-scoped
([ADR-0035](adr/0035-virtual-provider-folders.md)). There is no global root ID
and no cross-provider entity merge or directory fan-out: inventing a global
root or merging directories across providers would change the client-visible
ID and routing contract and requires an owner-approved contract change.

```json
{
  "subsonic-response": {
    "status": "ok",
    "version": "1.16.1",
    "directory": {
      "id": "yandex:album:456",
      "name": "Album Title",
      "child": [
        {
          "id": "yandex:track:789",
          "title": "Track Title",
          "artist": "Artist Name",
          "album": "Album Title",
          "duration": 180,
          "track": 1,
          "year": 2020,
          "genre": "Electronic",
          "coverArt": "yandex:album:456",
          "size": 45234123,
          "contentType": "flac",
          "suffix": "flac",
          "bitRate": 1411,
          "bitDepth": 24,
          "samplingRate": 96000,
          "channelCount": 2,
          "path": "Artist/Album/01 - Track.flac"
        }
      ]
    }
  }
}
```

When `id` is an artist, the `directory` object carries the artist
directory-level fields `coverArt`, `albumCount`, `roles`, `sortName`,
`musicBrainzId` and `artistImageUrl`, and `directory.child` contains the
artist's albums. Album and root directories omit those fields.

Every natively serialized `Child` (song) object and every `AlbumEntry` /
`AlbumDetail` always emits a non-empty `name` field in JSON and XML. The
provider's name is preserved when present; otherwise `name` falls back to the
object's `title` (for songs and albums), then its canonical `id`, then
`"Unknown"`. `PlaylistEntry` and `PlaylistDetail` keep the playlist name as
`name`; songs inside `getPlaylist` use the same `Child` fallback. Relayed
upstream responses are untouched.

Song objects across song-bearing responses (`getSong`, album songs,
`getMusicDirectory` children, `search`/`search2`/`search3`, starred songs,
random songs, genre songs, playlist entries and similar songs) may include
three optional OpenSubsonic Hi-Res fields when the track is backed by a local
provider file or a downloaded/cached local file:

| Field | Meaning |
|---|---|
| `bitDepth` | bits per sample (integer) |
| `samplingRate` | sample rate in Hz (integer) |
| `channelCount` | number of audio channels (integer) |

The values are read from the actual local/cached audio file via mutagen (the
stream info in the file, not upstream metadata). Each field is omitted when
unknown — for example lossy files without bit depth, unreadable or missing
files, or remote-only tracks — and null/0 placeholders are never emitted.
Relayed upstream/Subsonic proxy responses are untouched: existing keys and
values are neither stripped nor rewritten, and no Hi-Res fields are
synthesized for remote-only tracks.

Song objects also include three optional additive OpenSubsonic fields when
valid enrichment data is present in `Track.extra["enrichment"]` (ADR-0025):

| Field | Meaning |
|---|---|
| `musicBrainzId` | MusicBrainz recording ID from `musicbrainz_trackid` |
| `isrc` | International Standard Recording Code from `isrc` |
| `genres` | array of artist genre labels from `artist_genres` |

Explicit `Track`/provider fields take precedence over enrichment for the same
field. Malformed, partial, or absent enrichment never breaks responses; fields
with no value are omitted. Enrichment `genre` and `year` are not exposed in
Subsonic song objects.

In `search3` song entries only, `isrc` and `musicBrainzId` are also emitted
from the provider-supplied `Track` fields (`Track.isrc` and
`Track.musicbrainz_trackid`, trimmed) when `subsonic.expose_provider_identifiers`
is `true` (default). This is independent of `enrichment.enabled`: it lifts the
`has_subsonic_values` enrichment gate for these two fields only and does not
expose enrichment-only fields such as `genres`, which stay enrichment-gated.
Provider values win over enrichment values when both exist. Absent, `None` or
whitespace-only values omit the field; an empty string is never emitted. Both
fields remain strings. When `subsonic.expose_provider_identifiers` is `false`,
provider-sourced identifiers are not emitted independently of enrichment and
enrichment-sourced values keep their existing behavior. All other endpoints
(`search`, `search2`, `getSong`, album songs, `getMusicDirectory`, starred,
random and genre songs, playlist entries, similar songs and relayed
responses) are unchanged.

### search3

```json
{
  "subsonic-response": {
    "status": "ok",
    "version": "1.16.1",
    "searchResult3": {
      "artist": [
        {
          "id": "yandex:artist:123",
          "name": "Artist Name",
          "coverArt": "...",
          "albumCount": 2,
          "roles": ["albumartist", "artist", "maincredit"],
          "sortName": "Artist Name",
          "musicBrainzId": "...",
          "artistImageUrl": "..."
        }
      ],
      "album": [
        { "id": "yandex:album:456", "name": "Album Title", "artist": "Artist Name", "coverArt": "..." }
      ],
      "song": [
        { "id": "yandex:track:789", "title": "Track", "artist": "Artist", "album": "Album", "duration": 180 }
      ]
    }
  }
}
```
### stream
- Returns a binary stream (`audio/flac`, `audio/mpeg`, `audio/mp4`, and so on).
- Headers: `Content-Type`, `Content-Length`, `Accept-Ranges: bytes`,  
    `Content-Range` (when it is a Range request), plus `ETag` and
    `Last-Modified` when serving a cached local file.
- Supports `Range: bytes=0-` for seeking. Range responses return 206 with a
    matching slice; an unsatisfiable range returns 416 with
    `Content-Range: bytes */<total>`.
- Both `/rest/stream` and `/rest/download` go through
  `StreamService.open_stream`. A cached file in `downloads_dir` or
  `persisted_dir` is served directly, with `Content-Length`, `Range`,
  `ETag` and `Last-Modified` computed from that file; it is tagged once at
  download/promotion time (`_tag_downloaded_file` / `apply_tags`, when
  `tagging.enabled`) and is never re-tagged per request. The cache suffix and
  serving `Content-Type` follow the provider stream container: `.mp3` is
  `audio/mpeg`, real `.flac` is `audio/flac`, and MP4/FLAC-in-MP4 streams such
  as zvuk LOSSLESS `audio/mp4` are saved and tagged as `.mp4` and served as
  `audio/mp4` (never mislabelled `.flac`).
- With `download.enabled: true`, a cache miss waits up to 8 s for the shared
  background download and serves the tagged local file when it completes. On
  timeout or download failure that response proxies provider bytes while the
  download continues in the background; the next request serves the tagged
  cache.
- With `download.enabled: false` (default), a cache miss is pure passthrough:
  provider bytes, including raw provider CDN streams such as zvuk/yandex, are
  forwarded unchanged and untagged and no file is written. `/rest/download`
  also proxies provider bytes on a cache miss in this mode; it does not tag on
  the fly. An explicit `subshim download` (`download_track`) still caches and
  tags the file, and later stream requests serve it from cache.
- Tagging failures log `tagging_failed` and serve the untagged cached file;
  the request never fails with HTTP 500.

### getCoverArt
- Returns a binary image (`image/jpeg`, `image/png`).
- Headers: `Content-Type`, `Content-Length`,  
    `Cache-Control: public, max-age=31536000`.
- A provider-prefixed `id` is split at the first `:` into a registered
  provider prefix and a remainder. The remainder is treated as a canonical
  entity ID only when it starts with `artist:`, `album:`, `playlist:`,
  `song:` or `track:`; any other colons stay part of the external or artwork
  ID. Resolution order:
  1. `<provider>:<kind>:<external>` resolves the entity through
     `get_artist`/`get_album`/`get_track` and passes the entity's `cover_url`
     (with any provider prefix stripped) to the provider's `get_cover`.
  2. `<provider>:<raw-artwork>` passes the remainder unchanged to the
     provider's `get_cover`; this includes raw IDs (`ar-...`, `al-...`,
     `mf-...`, `pl-...`, with or without the upstream hash) and relayed
     `<provider>:<artwork-id>` values.
  3. When a canonical `song`/`track` entity lookup misses or the entity has
     no `cover_url`, its kind-stripped external ID is tried as raw artwork;
     if that returns nothing, the artwork is unavailable.
- A bare upstream ID (no `:` or a canonical kind prefix without a provider
  prefix, for example `al-1`, `mf-1`, `album:al-1` or `song:tr-1`) probes the
  default provider first, then the remaining enabled providers in
  registration/configuration order. Each candidate follows the canonical or
  raw rules above (a provider error or missing artwork is a probe miss); the
  first candidate that returns artwork wins, so ID collisions are
  deterministic.
- An unknown explicit provider prefix resolves to no artwork, does not fall
  back to another provider, and makes no provider calls.
- If no provider resolves a bare ID, the response is HTTP 404 with the
  Subsonic error envelope (`code: 70`, `Cover art not available`) in the
  requested format, exactly like other missing artwork. The cover cache key
  remains the requested `id`.
- Only one primary `coverArt` per entity is supported: the core models,
  provider contract and response schema carry a single `cover_url`, with no
  disc-keyed or non-primary cover metadata or method (ADR-0033 §4). Disc and
  non-primary covers are unsupported/out of scope pending an owner-approved
  additive provider/cover contract; no substitute hook or invented cover ID
  scheme exists.
- Song `coverArt` values are unified to the hashless `mf-<id>` form on every
    song-bearing endpoint (album songs, random songs, music-directory children,
    starred songs, genre songs, playlist entries, search results and `getSong`).
    `getCoverArt` continues to accept both `mf-<id>` and the hashed
    `mf-<id>_<hash>` form unchanged, as well as canonical entity IDs.
- When the ID is unknown, the provider is unknown, the canonical entity does
  not exist or has no cover art, the provider returns `None`, or upstream
  artwork is missing (Subsonic code 70 or upstream HTTP 404/410), the endpoint
  answers **HTTP 404** with the Subsonic error envelope (`code: 70`) in the
  requested format (JSON by default, XML with `f=xml`). Successful covers
  keep HTTP 200 and the headers above. Network and unexpected upstream errors
  keep HTTP 200 with the Subsonic error envelope.

---

## ID format

All IDs in responses are **opaque strings** of the form:

```text
<provider>:<entity_type>:<external_id>
```

Examples:
- `yandex:track:12345`
- `subsonic_upstream:album:67890`
- `local:artist:the-beatles`

Clients must not parse them — they just pass them back in subsequent  
requests.

### Bare upstream IDs

In addition to provider-prefixed IDs, `getSong`, `getCoverArt` and
`scrobble` accept bare upstream IDs: an external ID without a registered
provider prefix, optionally carrying a canonical kind such as `artist:`,
`album:`, `song:` or `track:`. This covers clients and saved IDs that pass
through raw upstream IDs (for example `7CtA4xTTmKHiUZnfM18W5W`, `al-1`,
`album:al-1`, `song:tr-1`).

Resolution rule (deterministic ambiguity rule): a bare ID probes the default
provider first, then the remaining enabled providers in registration/config
order. The first provider that resolves the ID wins:

- `getSong` resolves via `get_track`; the provider receives the raw external
  ID with any `song:`/`track:` kind stripped. An unknown bare ID returns HTTP
  200 with the Subsonic error envelope (`code: 70`, `Song not found`) in
  JSON or XML.
- `getCoverArt` resolves canonical entity kinds through
  `get_artist`/`get_album`/`get_track`, or treats the ID as raw artwork as
  described above. An unknown bare ID returns HTTP 404 with code 70 `Cover
  art not available`.
- `scrobble` resolves the owning provider via `get_track`, then forwards the
  raw external ID to that provider's `scrobble` only when it declares
  `ProviderFeature.RATINGS`; the local play is recorded under the resolved
  provider and raw external ID. An unresolved bare ID keeps the default
  provider and the endpoint's lenient HTTP 200 success response.

Provider-prefixed IDs (`<provider>:<kind>:<external>` and the legacy
`<provider>:<external>`) keep their exact single-provider routing and never
fall back to another provider. An unknown explicit provider prefix keeps the
existing error behaviour (for `getCoverArt`, no artwork and no provider
calls). External IDs sent upstream never carry a doubled provider prefix or
`song:`/`track:` kind segment.

`getLyricsBySongId` shares the `getSong` track lookup and therefore inherits
the same bare-ID fallback. Other ID-taking endpoints — `getMusicDirectory`,
`getAlbum`, `getArtist`, `stream`, `download`, playlists, `star`/`unstar`,
`setRating`, `getSimilarSongs`/`getSimilarSongs2` and the relayed Info
endpoints — keep their existing ID rules: provider-prefixed routing or the
default provider for unqualified IDs, with no cross-provider probing.

Relayed `getArtistInfo2`/`getAlbumInfo2` and legacy `getArtistInfo`/
`getAlbumInfo` accept canonical `subsonic_upstream` IDs as well as raw
upstream IDs. Before relaying, a canonical `id` (`subsonic_upstream:artist:<id>`,
`subsonic_upstream:album:<id>`, song/track forms, or the untyped
`subsonic_upstream:<id>`) is mapped to the raw upstream ID. Legacy requests
are sent to the upstream Info2 endpoint (`.view` suffix preserved); successful
legacy responses are synthesized from the Info2 payload with the legacy
`artistInfo`/`albumInfo` key and raw upstream IDs in
`artistInfo.similarArtist[]` (provider-prefixed IDs are not leaked), while
preserving info fields and omitting empty `coverArt`. In a successful
`getArtistInfo2` response, raw upstream IDs in `artistInfo2.similarArtist[]`
are mapped back to canonical `subsonic_upstream:artist:<id>` IDs; `coverArt`
is preserved when the upstream supplies it and omitted when empty so clients
can fall back to the canonical ID. Raw upstream IDs and other provider
prefixes pass through unchanged, and unknown IDs keep the upstream error
(code 70).

Relayed `getSimilarSongs`/`getSimilarSongs2` fallback and `getTopSongs`
follow the same ADR-0033 ID rewrite. Before forwarding, canonical
`subsonic_upstream` request IDs lose both the provider prefix and the kind
segment (`subsonic_upstream:artist:<id>` and
`subsonic_upstream:song:<id>` reach the upstream as `<id>`); the
`getSimilarSongs` relay fallback also keeps stripping a non-`subsonic_upstream`
provider prefix as before. Relayed `song` entries rewrite `id`, `artistId`
`parent` and `albumId` to canonical `<subsonic_upstream>:<kind>:<external>`
IDs (`parent` uses the album kind) and `coverArt` to
`<subsonic_upstream>:<artwork-id>` in the hashless `mf-<id>` form. Nested
artist references in `artists[]`, `albumArtists[]` and
`contributors[].artist` have their `id` rewritten to
`<subsonic_upstream>:artist:<external>` and their `coverArt` to the same
hashless form. The rewrites are idempotent (already canonical
`subsonic_upstream:` IDs are unchanged); empty ID fields and empty `coverArt`
(top-level or nested) are omitted and the `-1` sentinel is preserved.
Response envelope identity normalization and degraded empty responses are
unchanged. `getTopTracks` is not implemented and remains catch-all relay
passthrough.

---

## Authentication

HTTP Basic Auth (`Authorization: Basic ...`) and query params `u` + `p`
(plaintext or legacy `enc:<hex>` hex-encoded UTF-8) are supported, as is
Subsonic token auth `t`/`s`.

|Method|Status|
|---|---|
|HTTP Basic Auth|supported|
|`u` + `p` (query, plaintext)|supported|
|`u` + `p=enc:<hex>` (query, hex-encoded UTF-8)|supported|
|`t` + `s` (token = MD5(password + salt))|supported|

**Token-auth (`t`/`s`) is verified against the same password store as
plaintext.** If the request contains `t` and/or `s` without both, or with
a bad username, the server returns 401. Malformed tokens and empty salts
are authentication failures, never server errors.

The legacy `p=enc:<hex>` form is decoded for every endpoint: the `enc:`
prefix is case-insensitive, the remainder must be valid hex bytes that decode
as UTF-8, and the decoded password is compared/forwarded exactly like a
plaintext password. Invalid hex or invalid UTF-8 is an authentication failure
(HTTP 200 failed envelope, code 40). Token auth (`t`/`s`) takes precedence
over `p`, and HTTP Basic Auth passwords are always literal (an `enc:` prefix
is not decoded there). Because `enc:` is an encoding rather than encryption,
token auth remains the preferred legacy-compatible mechanism; a configured
password that literally starts with `enc:` cannot be sent through `p` as
plaintext without being interpreted as hex.

### Guest/no-auth mode (`auth.guest_mode`)

Off by default. When enabled explicitly, requests with empty or arbitrary
credentials are accepted as a synthetic non-admin user named `guest`
(recommended only for trusted private networks). Valid configured credentials
still take precedence. See
[docs/configuration.md](configuration.md#guestno-auth-mode-authguest_mode).

> **Warning:** enabling `auth.guest_mode` disables authentication for
> `/rest/*`; never enable it on a publicly exposed server.

The decision is recorded in
[ADR-0022](adr/0022-guest-mode-and-getuser-endpoint.md).

---

## Optional relayed endpoints

Some relayed endpoints are optional enrichments or media collections. When no
upstream is configured, the upstream is unreachable, its circuit breaker is
open, or the upstream reports the endpoint as unsupported (HTTP 5xx for any of
these endpoints, or HTTP 410 Gone for the media collections), Subshim returns
a valid empty success envelope (`status: ok`, HTTP 200) instead of a failed
response:

| Endpoint | Empty payload (JSON) |
|---|---|
| `getArtistInfo2` | `{"artistInfo2": {}}` |
| `getTopSongs` | `{"topSongs": {"song": []}}` |
| `getPodcasts` | `{"podcasts": {"channel": []}}` |
| `getNewestPodcasts` | `{"newestPodcasts": {"episode": []}}` |
| `getVideos` | `{"videos": {"video": []}}` |
| `getChatMessages` | `{"chatMessages": {"chatMessage": []}}` |

In XML the payload is rendered as the corresponding wrapper element (for
example `<podcasts/>`) with no error element. Upstream authentication errors
(HTTP 401/403), malformed-request errors (HTTP 400/422), other non-degraded
4xx responses and upstream Subsonic error envelopes on those statuses are
preserved as failed responses, and non-optional relayed endpoints keep the
failed error envelope for every upstream error status.

---

## Deviations from the specification

|Feature|Status|Comment|
|---|---|---|
|XML format|(supported)|Supported via `f=xml`|
|`getLicense`|(supported)|Returns a valid license (trial/valid)|
|`stream` with `format`/`bitRate`|(planned)|Proxies the request to upstream; transcoding is (planned)|
|`hls`|(not implemented)||
|`jukeboxControl`|(not implemented)||
|`chat` / `share`|(not implemented)||
|`getVideos` / video `stream`|(not implemented)|Audio only|
|`bookmarks`|(not implemented)|Not in MVP|

---

## Compatibility testing

Tested against clients:
- Symfonium (Android)
- DSub (Android)
- Feishin (Web/Desktop)
- substreamer (iOS)
- Ultrasonic (Android)
- Clementine (Desktop)

For a new client: run `ping`, `getIndexes`, `search3`, `stream`. If those  
work, the rest usually does too.

---

## OpenSubsonic extensions
Subshim supports the following OpenSubsonic extensions:

- `search3` (instead of legacy `search`/`search2`)
- `getAlbumList2` (ID3 response format)
- `getOpenSubsonicExtensions` — native endpoint returning `songLyrics` v1 only
- `getTranscodeDecision` / `getTranscodeStream` — subshim does not transcode; both return a clean `code=0` error envelope without contacting upstream

Full list: [https://opensubsonic.netlify.app/](https://opensubsonic.netlify.app/)
