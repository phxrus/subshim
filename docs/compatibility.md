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
| Token `t` + salt `s` | supported (``u`` + ``t`` + ``s``, ``t`` = hex MD5 of password+salt) |

## Plugin API compatibility

Core declares `PLUGIN_API_VERSION = "1"` in `src/subshim/core/provider.py`.
Community providers declare compatibility in their package metadata via a
`Provides-Extra` extra named `subshim-plugin-api-<N>`, where `<N>` is the
declared plugin API version. Core reads this at discovery time without
importing the provider's code (isolation preserved).

| Declared `Provides-Extra` | Result |
|---|---|
| Exactly one `subshim-plugin-api-<PLUGIN_API_VERSION>` | Provider is loaded |
| Zero `subshim-plugin-api-*` extras | Provider is skipped (`no_plugin_api_extra`) |
| More than one `subshim-plugin-api-*` extra | Provider is skipped (`multiple_plugin_api_extra`) |
| `subshim-plugin-api-<N>` where `<N> != PLUGIN_API_VERSION` | Provider is skipped (`version_mismatch`) |
| Built-in provider (package `subshim`) | Loaded — compatible by definition, no version check |

A skipped provider is never imported, its code never runs, and startup
continues. The failure is reported as a warning, not a crash.

### `subshim plugins list` output

The `subshim plugins list` command reports all discovered providers:

| Name | Version | Plugin API | Status | Reason |
|------|---------|------------|--------|--------|
| local | <core-version> | built-in | loaded | — |
| subsonic_upstream | <core-version> | built-in | loaded | — |
| yandex | 1.2.0 | 1 | loaded | — |
| broken_provider | 0.1.0 | 1 | failed | import error: No module named ... |
| unknown_provider | 0.1.0 | — | skipped | no_plugin_api_extra |

For built-in providers the `Plugin API` column shows `built-in` because
they have no separate package metadata. Status values: `loaded`,
`failed`, `skipped`. `Reason` is populated for `failed` and `skipped`
providers.

Contract source: [ADR 0011](adr/0011-plugin-system-contract.md).
