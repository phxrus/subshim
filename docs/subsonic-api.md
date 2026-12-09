---
modified: 2026-12-09T23:36:30+05:00
---

# Subsonic / OpenSubsonic API Specification

Subshim implements Subsonic API v1.16.1 (OpenSubsonic compatible). This
document lists supported endpoints, request/response formats, and
deviations. 28 endpoints are mounted (each also with the `.view` suffix).

**Base path:** `/rest`
**Formats:** JSON (default), XML (via the `f=xml` query param)
**Auth:** HTTP Basic Auth or query params `u`/`p` (plus `v`); token-auth
`t`/`s` is not supported (see [Authentication](#authentication))

---

## Common parameters

| Parameter | Type | Description |
|---|---|---|
| `u` / `username` | string | Client username |
| `p` / `password` | string | Password (plaintext, legacy) |
| `t` / `token` | string | Token (MD5(password + salt)) — **not supported**, request rejected with 401 |
| `s` / `salt` | string | Salt for the token — **not supported**, request rejected with 401 |
| `v` / `version` | string | Client API version (for example `1.16.1`) |
| `c` / `client` | string | Client identifier |
| `f` / `format` | `json` \| `xml` | Response format (default `json`) |

**The response is always wrapped:**

```json
{
  "subsonic-response": {
    "status": "ok",
    "version": "1.16.1",
    "type": "navidrome",
    "serverVersion": "0.1.0"
  }
}
```

`type` is `subshim` (or `navidrome` if you are emulating one for  
compatibility with clients that refuse unknown server types).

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

### Navigation / Library

|Method|Parameters|Description|
|---|---|---|
|`GET /rest/getMusicFolders`|—|List of "music folders" (in Subshim: the list of upstreams).|
|`GET /rest/getIndexes`|`ifModifiedSince` (optional)|Artist index grouped by first letter (`A`–`Z`; non-Latin and digits go into `#`).|
|`GET /rest/getMusicDirectory`|`id` (required)|Contents of a folder/album/artist by ID.|
|`GET /rest/getAlbum`|`id` (required)|Album info plus track list.|
|`GET /rest/getArtist`|`id` (required)|Artist info plus albums.|
|`GET /rest/getAlbumList`|`type` (newest/frequent/recent), `size`, `offset`|Album lists.|
|`GET /rest/getAlbumList2`|`type`, `size`, `offset`|Album lists in ID3 format (OpenSubsonic).|
|`GET /rest/getRandomSongs`|`size`, `genre`, `fromYear`, `toYear`, `musicFolderId`|Random tracks.|
|`GET /rest/getSongsByGenre`|`genre`, `count`, `offset`|Tracks by genre.|

### Search

|Method|Parameters|Description|
|---|---|---|
|`GET /rest/search3`|`query` (required), `offset`, `limit`, `artistCount`, `albumCount`, `songCount`|Full-text search (OpenSubsonic).|
|`GET /rest/search2`|`query`, `offset`, `limit`, `artistCount`, `albumCount`, `songCount`|Legacy search (alias of search3).|
|`GET /rest/search`|`query`, `offset`, `limit`|Legacy search (alias of search3).|

### Stream / Download

|Method|Parameters|Description|
|---|---|---|
|`GET /rest/stream`|`id` (required), `format`, `bitRate`, `timeOffset`, `size`, `maxBitRate`|Stream a track. Supports the `Range` header.|
|`GET /rest/download`|`id` (required)|Download a file (Content-Disposition: attachment).|

### Cover art

|Method|Parameters|Description|
|---|---|---|
|`GET /rest/getCoverArt`|`id` (required), `size` (optional)|Album/track/artist cover art.|

### Playlists, ratings, scrobble

|Method|Parameters|Description|
|---|---|---|
|`GET/POST /rest/getPlaylists`|—|List playlists.|
|`GET/POST /rest/getPlaylist`|`id`|Playlist tracks.|
|`GET/POST /rest/createPlaylist`|`name`, `songId*`|Create a playlist.|
|`GET/POST /rest/updatePlaylist`|`playlistId`, `name`, `songId*`|Update a playlist.|
|`GET/POST /rest/deletePlaylist`|`playlistId`|Delete a playlist.|
|`GET /rest/star`|`id`, `albumId`, `artistId`|Add to favourites.|
|`GET /rest/unstar`|`id`, `albumId`, `artistId`|Remove from favourites.|
|`GET /rest/setRating`|`id`, `rating` (0–5)|Rate a track.|
|`GET /rest/scrobble`|`id`, `submission`, `time`|Record a play.|
|`GET /rest/getStarred`|—|Favourites (v1 format).|
|`GET /rest/getStarred2`|—|Favourites (ID3 format).|

Playlist methods are mounted both as `GET` and `POST` (Subsonic clients  
traditionally send them as `POST`). Every method also accepts the  
`.view` suffix (for example, `getPlaylist.view`), handled by the same  
handler.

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
    "serverVersion": "0.1.0"
  }
}
```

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
            { "id": "yandex:artist:123", "name": "Artist Name" }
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

### getMusicDirectory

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
          "path": "Artist/Album/01 - Track.flac"
        }
      ]
    }
  }
}
```
### search3

```json
{
  "subsonic-response": {
    "status": "ok",
    "version": "1.16.1",
    "searchResult3": {
      "artist": [
        { "id": "yandex:artist:123", "name": "Artist Name", "coverArt": "..." }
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
- Returns a binary stream (`audio/flac`, `audio/mpeg`, and so on).
- Headers: `Content-Type`, `Content-Length`, `Accept-Ranges: bytes`,  
    `Content-Range` (when it is a Range request).
- Supports `Range: bytes=0-` for seeking.

### getCoverArt
- Returns a binary image (`image/jpeg`, `image/png`).
- Headers: `Content-Type`, `Content-Length`,  
    `Cache-Control: public, max-age=31536000`.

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

---

## Authentication

Only **plaintext authentication** is supported: HTTP Basic Auth  
(`Authorization: Basic ...`) or query params `u` + `p`.

|Method|Status|
|---|---|
|HTTP Basic Auth|(supported)|
|`u` + `p` (query)|(supported)|
|`t` + `s` (token = MD5(password + salt))|(rejected with HTTP 401)|

**Token-auth (`t`/`s`) is rejected on purpose, not silently ignored.**  
If the request contains `t` and/or `s`, the server returns 401 with the  
message `Token authentication (t/s) is not supported; use plaintext password (p)`. Reasons:
- Silently ignoring the token would look like "token accepted", when in  
    fact it is not being checked. That would mask a misconfigured client  
    and make diagnosis harder.
- Checking the token partially without MD5 comparison would give  
    false-positive access, i.e. weaken credential verification.

**Consequence for clients:** a client configured only for token-auth  
(some players default to this) will get 401 until it is switched to a  
plaintext password (`p`) or Basic Auth. Enabling token-auth is  
(planned); it will require storing the salt and constant-time MD5  
comparison.

---

## Deviations from the specification

|Feature|Status|Comment|
|---|---|---|
|XML format|(supported)|Supported via `f=xml`|
|`getLicense`|(supported)|Returns a valid license (trial/valid)|
|`stream` with `format`/`bitRate`|(planned)|Proxies the request to upstream; transcoding is (planned)|
|`hls`|(not implemented)||
|token-auth (`t`/`s`)|(not implemented)|Only plaintext (`u`+`p`/Basic); `t`/`s` rejected with 401|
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

Full list: [https://opensubsonic.netlify.app/](https://opensubsonic.netlify.app/)