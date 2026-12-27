# 0013 Deployment Modes and Passthrough

Status: Accepted

Date: 2026-12-12

Amended: 2026-12-27 (ADR-0033 unified ID scheme: relayed
getSimilarSongs/getSimilarSongs2 fallback and getTopSongs rewrite entity ids
(`id`, `artistId`, `albumId`) to
`<subsonic_upstream>:<kind>:<external>` and `coverArt` to
`<subsonic_upstream>:<artwork-id>`, and strip the kind segment for
`subsonic_upstream` ids before the relay call; envelope identity
normalization is unchanged)

## Context

The standalone server implements 28 endpoints:

| Feature | Endpoints |
|---|---|
| Ping | `GET /rest/ping` |
| License | `GET /rest/getLicense` |
| Music folders | `GET /rest/getMusicFolders` |
| Indexes | `GET /rest/getIndexes` |
| Music directory | `GET /rest/getMusicDirectory` |
| Album | `GET /rest/getAlbum` |
| Artist | `GET /rest/getArtist` |
| Album list | `GET /rest/getAlbumList`, `GET /rest/getAlbumList2` |
| Random songs | `GET /rest/getRandomSongs` |
| Songs by genre | `GET /rest/getSongsByGenre` |
| Search | `GET /rest/search`, `GET /rest/search2`, `GET /rest/search3` |
| Stream | `GET /rest/stream` |
| Download | `GET /rest/download` |
| Cover art | `GET /rest/getCoverArt` |
| Playlists | `GET/POST /rest/getPlaylists`, `GET /rest/getPlaylist`, `GET/POST /rest/createPlaylist`, `GET/POST /rest/updatePlaylist`, `GET /rest/deletePlaylist` |
| Starred / ratings | `GET /rest/star`, `GET /rest/unstar`, `GET /rest/setRating`, `GET /rest/getStarred2`, `GET /rest/getStarred` |
| Scrobble | `GET /rest/scrobble` |

12 common client calls are missing:

`getSong`, `getAlbumInfo2`, `getArtistInfo2`, `getTopSongs`, `getSimilarSongs2`,
`getTranscodeDecision`, `getOpenSubsonicExtensions`, `getScanStatus`, `getShares`,
`getBookmarks`, `getPlayQueue`, `getLyrics`.

An unknown route currently returns `404 {"detail":"Not Found"}` — a FastAPI default,
not a Subsonic error envelope.

## Decision

### 1) Passthrough for unknown endpoints

Any `/rest/*` endpoint that Subshim does not implement natively is relayed to the
configured Subsonic upstream. Passthrough is always on when an upstream exists.

### 2) Deployment modes: `server.mode`

`server.mode` accepts `standalone` (default, current behaviour: local
authentication, own library) and `gateway` (delegates client authentication to
the upstream `ping`; the local `clients` list is ignored; token auth `t`/`s` is
accepted when the upstream accepts it).

A rewrite into a proxy is explicitly out of scope: gateway is a mode, not a
replacement for standalone.

### 3) No upstream

When no upstream is configured and an unknown endpoint is called, Subshim returns
a Subsonic error envelope — `status: failed`, `error.code: 0`, message
"Endpoint not supported by this server" — not an HTTP 404.

## Relay contract

- Preserve method, query, body, status, `Content-Type`, `Range` and all
  non-hop-by-hop headers (including `X-*`).
- Do not buffer the whole body (stream the request and the response).
- Enforce timeouts and a maximum request size.
- Relay only to the configured upstream (SSRF guard).
- Redact passwords and `t`/`s` in logs.

## Alternatives considered

- **(a) Pure proxy with no own library** — rejected: loses ownership of the
  library, playlists and metadata, i.e. the point of the plugin ecosystem.
- **(b) Keep returning 404** — rejected: that is not a missing feature, that is a
  broken client.
- **(c) Implement the 12 endpoints one by one** — rejected as more expensive and
  still incomplete.

## Consequences

- Two modes must stay green (one smoke test per mode).
- `docs/configuration.md` and `docs/compatibility.md` describe the modes and a
  "native / relayed" table.
- This ADR changes no contract: `MusicProvider` ABC, `core/models.py`,
  `config.yaml` format and `/rest/*` response format are unchanged.

## Verification

```bash
uv run pytest tests/ -q
```

runs one smoke test per mode (standalone and gateway).

## Revision history

None — this is the first revision.

## Revision 2026-12-12

Relay request credentials now follow `server.mode`:

- In `standalone` mode the relay authenticates to the upstream with the
  upstream block's configured credentials (`u`/`p` or the configured token).
  The client's `u`, `p`, `t`, `s`, `Authorization` header, any
  credential-bearing `X-*` header, any credential-bearing cookie and the same
  credential fields in an `application/x-www-form-urlencoded` body are removed
  from the relayed request. They are never forwarded and never logged.
- In `gateway` mode the client's credentials are forwarded unchanged, because
  the upstream is the authority that verifies them.

Credentials are only recognised in the query string and in an
`application/x-www-form-urlencoded` body. Other bodies (binary, octet-stream and
JSON) are streamed unchanged in both modes; a JSON body that happens to carry
credentials is not inspected or rewritten.

The reason is twofold: in `standalone` the upstream has its own identity and
the client's credentials are not valid there, and forwarding them would leak a
client secret to a third party.
