---
modified: 2026-12-30T14:20:00+05:00
---

# Frequently asked questions

## Providers

### Which providers exist?

Three provider types exist:

| Provider | Type | Ships with | What it serves |
|---|---|---|---|
| Local folder | `local` | core (`subshim`) | Audio files in a local folder |
| Subsonic upstream | `subsonic_upstream` (alias `subsonic`) | core (`subshim`) | Another Subsonic-compatible server (Navidrome, Airsonic, Gonic, Supysonic) |
| Yandex Music | `yandex` | external package `subshim-provider-yandex==0.6.5` | Yandex Music |

Built-in providers declare capabilities on their class (`ProviderFeature`):
- `local` — `SEARCH`, `GET_TRACK`, `GET_ALBUM`, `GET_ARTIST`, `STREAM`, `COVER_ART`, `LIBRARY_TRACKS`, `WRITE`, `DELETE`
- `subsonic_upstream` — `SEARCH`, `GET_TRACK`, `GET_ALBUM`, `GET_ARTIST`, `STREAM`, `COVER_ART`, `PLAYLISTS`
- `yandex` — declared in `subshim-provider-yandex`; see that package's `manifest.json` and `ProviderFeature` set

`subshim plugins list` shows every discovered provider, its status, declared
capabilities, and the skip reason when a provider fails to load. See
[docs/providers.md](providers.md) for the full catalog.

### Why do Yandex and KION show the same album twice?

The Yandex and KION providers share the Yandex Music catalogue and schema:
KION uses the `yandex-music` client against its Yandex-compatible proxy, so
the same album can appear once per provider with distinct canonical ids
(`yandex:album:<external-id>` and `kion:album:<external-id>`).

Cross-provider aggregation deduplicates by exact canonical id
([ADR-0034](adr/0034-cross-provider-artist-aggregation.md)), so that album is
listed twice in cross-provider album results (`search3`,
`getAlbumList`/`getAlbumList2`) and both entries count toward `albumCount`.
This is expected, not a bug: each id routes to its own provider for streaming
and cover art ([ADR-0007](adr/0007-provider-selection.md),
[ADR-0033](adr/0033-unified-id-scheme.md)), and there is no cross-provider
entity merge. No dedupe is planned unless a future owner-approved ADR defines
cross-provider album identity.

### Why do optional endpoints return empty when an upstream is down?

`getArtistInfo2`, `getTopSongs`, `getPodcasts`, `getNewestPodcasts`,
`getVideos` and `getChatMessages` are optional enrichments or media
collections. When the relay has no upstream configured, the upstream cannot be
reached (DNS failure, connection error, HTTP 5xx), or the upstream answers
HTTP 410 Gone for an optional media collection, Subshim answers with a valid
empty success envelope (`artistInfo2: {}`, `topSongs: {song: []}`,
`podcasts: {channel: []}`, `newestPodcasts: {episode: []}`,
`videos: {video: []}` or `chatMessages: {chatMessage: []}`) instead of a
failed response, so clients still render the page. Auth and malformed-request
errors are preserved, and other relayed endpoints keep returning the failure
envelope.

Search stays usable: a provider that fails with a transient connection/DNS
error is retried once and then skipped while the remaining search-target
providers return results.

If logs show `upstream unreachable` with `Name or service not known` and Subshim and
Navidrome run as separate Docker Compose services, put both services on the
same Docker network (or use a hostname that resolves from the Subshim
container, such as the service or container alias). If no upstream is used
at all, remove the `upstreams` entry (or unset `SUBSHIM_UPSTREAM_URL`) so the
relay stays off and optional info endpoints return empty responses without
connection attempts.

### Where does config live, and where do secrets go?

Configuration loads in priority order: `config.yaml` (file), then
`SUBSHIM_*` environment variables, then CLI flags on `subshim serve`.
Secrets come **only** from environment variables — `config.yaml` does not
expand `${VAR}` and is documented as not secret-safe. `.env` is the documented
single location for secrets (see `.env.example`).

No secret (upstream/client password, token, OAuth token) is written to logs or
to the SQLite database. The SQLite schema (`docs/storage-schema.sql`) stores
track/album/artist metadata and cache entries only — no column for passwords,
tokens, or OAuth secrets. See [docs/security.md](security.md) ("Secrets in
logs and DB").

### Is there rate limiting?

No. There is **no** in-service rate limiting on `/rest/*` auth endpoints — no
middleware, no per-IP or per-username cap, and no lockout after repeated
failures. Rate limiting is an edge concern: enforce it at the reverse proxy /
ingress / CDN in front of the service (for example nginx `limit_req`, a cloud
WAF, or the platform's ingress controller). This is a documented gap, not
implemented in-service. See [docs/security.md](security.md) ("Rate limiting on
auth").

## Lyrics and `.lrc` sidecar

Subshim fetches lyrics from LRCLIB and `.lrc` sidecars directly (it does not
relay to an upstream provider). The Subsonic endpoints:
- `getLyricsBySongId` — returns OpenSubsonic `lyricsList.structuredLyrics` from
  LRCLIB, with millisecond start stamps for synced lyrics and no stamps for
  plain lyrics. Empty `lyricsList` with HTTP 200 when LRCLIB has nothing or is
  unreachable.
- `getLyrics` (legacy) — looks up a matching library track's `.lrc` sidecar
  first, then LRCLIB `/get` with `artist`/`title`. On a hit it returns the
  plain text in `lyrics.value` (lines joined with `\n`) and correct
  `lyrics.artist`/`lyrics.title` from track metadata; in XML they are
  attributes on `<lyrics>` and `value` is its text content. On a miss it
  returns HTTP 200 with an empty-value lyrics object.

On a download, when LRCLIB returns lyrics, Subshim writes an `.lrc` sidecar
next to the audio file (same stem and parent directory, e.g.
`downloads/Artist/Title.lrc` next to `downloads/Artist/Title.mp3`). Synced
lyrics keep their timestamps; unsynced lyrics are written as plain lines. If
LRCLIB returns nothing, no sidecar is written. A failed sidecar write is logged
and never fails the download.

With `tagging.enabled` and `tagging.embed_lyrics`, the plain-text lyrics are
also embedded in the audio file's lyrics tag (ID3v2.4 `USLT` for MP3, Vorbis
`LYRICS` for OGG/Opus/FLAC, MP4 `©lyr` for M4A/MP4). The LRC renderer
prepends an `[au:<artist>]` tag when LRCLIB provides the artist. See
[docs/lyrics.md](lyrics.md) and the lyrics/`.lrc` section of
[docs/configuration.md](configuration.md).

### Why does Feishin show no lyrics even though Subshim advertises songLyrics?

Observed with Feishin: the client sent no `getLyrics*` requests at all even
though Subshim returns `openSubsonic: true` and advertises the `songLyrics`
extension (v1) from `getOpenSubsonicExtensions`. In Feishin, set the lyrics
source to "server" and recreate the connection so the client applies that
setting; if lyrics are still empty, inspect what Feishin expects from
`getOpenSubsonicExtensions` (the request/response shape it uses to detect
server-side lyrics support).

## Playlist sync

Playlist sync is **pull-only** (ADR-0021): a sync job reads a provider
playlist, resolves its tracks against the local library index, and writes a
local extended-M3U8 file (provider playlist → local library → `.m3u8`). It
never writes back to the provider and never downloads missing tracks (they are
reported as `missing_local`).

Command:

```bash
subshim playlists sync            # dry run: reports, writes nothing
subshim playlists sync --apply    # write changed .m3u8 files
subshim playlists sync --name favorites --apply
```

The `.m3u8` file is the sync state — the previous sync is the current file
content. Diff counts: `added`, `removed`, `moved`, `unchanged_count`,
`missing_local`. `auto_update` is off by default (`playlist_sync.auto_update`).
See [docs/playlist-sync.md](playlist-sync.md) and ADR-0021.

## Performance

Measured on the dev host (2026-12-20, 16 vCPU, 30 GiB, Linux container,
Python 3.12.14 venv, `scripts/benchmark.py` defaults):

| Metric | Measured | Target | Status |
|---|---|---|---|
| Search p95 | 0.045 ms | < 200 ms | PASS |
| Search p50 | 0.029 ms | — | — |
| Search p99 | 0.052 ms | — | — |
| Idle RSS | 37.3 MB | < 200 MB | PASS |
| Load: 10 concurrent `open_stream` | 10/10 (100 %) | 100 % | PASS |

All numbers are environment-dependent (CPU, disk, Python version, library load
time, container load) — a snapshot, not a contract. Run the benchmark yourself:

```bash
uv run python scripts/benchmark.py
```

See [docs/performance.md](performance.md) for the full table, how to run, and
what is not measured (no detached `subshim serve` lifecycle, no HTTP round
trips).

## Writing a provider

A provider is a separate installable Python package that subclasses
`MusicProvider` and registers it in the `subshim.providers` entry-point group.
Core is a PyPI dependency (`subshim>=1.0.0`); never pin a VCS revision.

Steps:
1. Scaffold from the reference template:
   [github.com/phxrus/subshim-provider-template](https://github.com/phxrus/subshim-provider-template)
   (`git clone https://github.com/phxrus/subshim-provider-template.git my-provider`).
2. Declare `subshim>=1.0.0` and exactly one extra `subshim-plugin-api-1` (the
   plugin_api v1.0 handshake; `PLUGIN_API_VERSION = "1"`).
3. Register the entry point in `pyproject.toml`:
   `[project.entry-points."subshim.providers"] myprovider =
   "subshim_provider_myprovider.provider:MyProvider"`.
4. Implement the abstract methods (`search`, `get_track`, `get_album`,
   `get_artist`, `open_stream`) and declare `capabilities` as a
   `frozenset[ProviderFeature]`.
5. Run `uv run pytest --conformance` locally and in CI.

The full guide is [docs/provider-template.md](provider-template.md); the
frozen contract is recorded in
[docs/plugin-api/CHANGELOG.md](plugin-api/CHANGELOG.md).

## Deployment

### Can I run Subshim behind a reverse proxy?

Yes. Subshim runs behind Caddy, Nginx or Traefik for TLS termination; see
[docs/deployment.md](deployment.md) for ready-to-use configs with the
streaming-critical settings (no response buffering that breaks audio
streaming/download, range headers passed through for seeking).

Rate limiting is an edge concern: enforce it at the reverse proxy / ingress /
CDN in front of the service (for example nginx `limit_req`, a cloud WAF, or
the platform's ingress controller). See [docs/security.md](security.md)
("Rate limiting on auth").

## Miscellaneous

### Does Subshim have a web UI?

No. It does not render HTML and has no web UI; your client is the UI. None is
planned.

### What version is shipping?

The current shipped release is `1.0.0` (2026-12-21). Subshim follows semantic
versioning; the provider contract is frozen at plugin_api v1.0. See
[CHANGELOG.md](../CHANGELOG.md).
