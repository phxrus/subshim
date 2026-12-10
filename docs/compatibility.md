# Subsonic API Compatibility Matrix

Compatibility of Subshim's Subsonic API v1.16.1 implementation with common Subsonic clients.

Source of truth for Subshim support: `src/subshim/api/routers/` and `docs/subsonic-api.md`.
Client support is marked `unknown` where the repository does not contain data on that client's capabilities — no client capabilities are invented here.

## Clients

| Client | Platform | Notes |
|---|---|---|
| Symfonium | Android | — |
| DSub | Android | — |
| Feishin | Web / Desktop | — |
| substreamer | — | — |

## Feature coverage

| Feature | Subshim endpoints | subshim (server) | Symfonium | DSub | Feishin | substreamer |
|---|---|---|---|---|---|---|
| Ping | `GET /rest/ping` | supported | unknown | unknown | unknown | unknown |
| License | `GET /rest/getLicense` | supported | unknown | unknown | unknown | unknown |
| Music folders | `GET /rest/getMusicFolders` | supported | unknown | unknown | unknown | unknown |
| Indexes | `GET /rest/getIndexes` | supported | unknown | unknown | unknown | unknown |
| Music directory | `GET /rest/getMusicDirectory` | supported | unknown | unknown | unknown | unknown |
| Album | `GET /rest/getAlbum` | supported | unknown | unknown | unknown | unknown |
| Artist | `GET /rest/getArtist` | supported | unknown | unknown | unknown | unknown |
| Album list | `GET /rest/getAlbumList`, `GET /rest/getAlbumList2` | supported | unknown | unknown | unknown | unknown |
| Random songs | `GET /rest/getRandomSongs` | supported | unknown | unknown | unknown | unknown |
| Songs by genre | `GET /rest/getSongsByGenre` | supported | unknown | unknown | unknown | unknown |
| Search | `GET /rest/search`, `GET /rest/search2`, `GET /rest/search3` | supported | unknown | unknown | unknown | unknown |
| Stream | `GET /rest/stream` | supported | unknown | unknown | unknown | unknown |
| Download | `GET /rest/download` | supported | unknown | unknown | unknown | unknown |
| Cover art | `GET /rest/getCoverArt` | supported | unknown | unknown | unknown | unknown |
| Playlists | `GET/POST /rest/getPlaylists`, `GET /rest/getPlaylist`, `GET/POST /rest/createPlaylist`, `GET/POST /rest/updatePlaylist`, `GET /rest/deletePlaylist` | supported | unknown | unknown | unknown | unknown |
| Starred / ratings | `GET /rest/star`, `GET /rest/unstar`, `GET /rest/setRating`, `GET /rest/getStarred2`, `GET /rest/getStarred` | supported | unknown | unknown | unknown | unknown |
| Scrobble | `GET /rest/scrobble` | supported | unknown | unknown | unknown | unknown |

## Legend

| Value | Meaning |
|---|---|
| supported | Subshim implements and serves this endpoint (verified in `src/subshim/api/routers/`). |
| unknown | The repository does not contain data on this client's support for the feature. Not claimed either way. |

## Authentication

| Method | Subshim |
|---|---|
| HTTP Basic Auth (`Authorization: Basic …`) | supported |
| Query params `u` + `p` | supported |
| Token `t` + salt `s` | not supported (rejected with HTTP 401) |
