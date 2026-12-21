![CI](https://github.com/phxrus/subshim/actions/workflows/ci.yml/badge.svg)
![Python](https://img.shields.io/badge/python-3.12%2B-blue)
![License](https://img.shields.io/badge/license-MIT-green)
![Status](https://img.shields.io/badge/status-1.0.0%20stable-brightgreen)

# Subshim
A thin shim that speaks Subsonic/OpenSubsonic to your clients and
each source's native API to your music providers.
**Status:** stable 1.0.0 (semver, plugin_api v1.0). A rewrite of
octo-fiesta from C# to Python. Subshim 1.x releases stay backwards
compatible under semantic versioning; the provider contract is frozen
at plugin_api v1.0 and breaking changes require a major release.
## Why this exists
You already run a Subsonic-compatible server (Navidrome, Airsonic,
Gonic, Supysonic) - or you want to connect clients to sources that
do not speak Subsonic at all. Subshim sits between clients and
sources:

```mermaid
flowchart LR
    subgraph clients["Subsonic clients"]
        direction TB
        c1["Symfonium"]
        c2["DSub"]
        c3["Feishin"]
        c4["substreamer"]
    end
    subshim["Subshim<br/>unified library<br/>providers<br/>path templates"]
    subgraph sources["Music sources"]
        direction TB
        s1["Navidrome / Subsonic"]
        s2["Yandex Music"]
        s3["Local folder"]
        s4["..."]
    end
    clients -- "Subsonic API" --> subshim
    subshim -- "native API" --> sources
```

Clients see one ordinary Subsonic server. Subshim decides where to  
fetch a track, how to save it, and what to name the file.

## What Subshim does NOT do
- It does not render HTML and has no web UI. Your client is the UI.
- It does not replace your main server. It is a shim, not a media server.
- It does not keep a separate music library. It transparently proxies  
    and caches what it needs.

## Features

- ☑ Subsonic/OpenSubsonic API: 30 endpoints - `ping`, `getLicense`,  
    `getMusicFolders`, `getIndexes`, `getMusicDirectory`, `getAlbum`,  
    `getArtist`, `getAlbumList`, `getAlbumList2`, `getRandomSongs`,  
    `getSongsByGenre`, `search`, `search2`, `search3`, `stream`, `download`,  
    `getCoverArt`, `getPlaylists`, `getPlaylist`, `createPlaylist`,  
    `updatePlaylist`, `deletePlaylist`, `star`, `unstar`, `setRating`,  
    `scrobble`, `getStarred`, `getStarred2`, `getLyricsBySongId`,  
    `getLyrics`. Each also accepts the `.view` suffix.
- ☑ Providers as plugins (entry_points): `subsonic_upstream` (upstream  
    Subsonic server) and `local` (local folder) ship with core. `yandex`  
    is the external package `subshim-provider-yandex`  
    (`https://github.com/phxrus/subshim-provider-yandex`); install it with  
    `pip install subshim-provider-yandex`, and `providers.yandex` /  
    `SUBSHIM_YANDEX_*` settings then work exactly as before.
- ☑ Path templates with placeholders (`{artist}/{album}/{track} - {title}`,
    `{date:yyyy-MM}`; conditional blocks `{if:field}...{/if}` with an optional
    `{else}` branch).
- ☑ Tag writing (`ID3v2.4` / `Vorbis` / `MP4`) via mutagen on download  
    (`tagging.enabled`; cover embedding controlled by `tagging.embed_cover`).
- ☑ SQLite index of downloaded tracks (replaces .mappings.json), local library.
- ☑ Playlists (read and write), favourites (star/unstar), ratings, scrobble — declared by providers that support them (`subsonic_upstream` declares playlists); `LocalProvider` declares none of these.
- ☑ Playlist sync: pull-only sync of provider playlists into extended-M3U8 files (`subshim playlists sync`, dry-run by default, optional `auto_update` background loop) — see [docs/playlist-sync.md](docs/playlist-sync.md).
- ☑ On-disk cover cache: files at `<dir>/<hash[:2]>/<hash>` with  
    LRU eviction by size limit (`storage.cover_cache_dir`,  
    `storage.cover_cache_max_size`, default 512 MB).
- ☑ /health and /metrics for monitoring.
- ☑ Config via config.yaml plus environment variables.
- ☑ Lyrics from [LRCLIB](https://lrclib.net): `getLyricsBySongId` (native, LRCLIB-backed) and legacy `getLyrics` stub, plus an `.lrc` sidecar written next to downloaded audio when LRCLIB returns lyrics — see [Lyrics](#lyrics).

## Lyrics

Subshim fetches lyrics from [LRCLIB](https://lrclib.net) directly instead of relaying the request to an upstream. The LRCLIB client is configured under `lyrics` in `config.yaml`:

```yaml
lyrics:
  base_url: "https://lrclib.net/api"
  timeout_seconds: 3.0
  user_agent: ""
```

- `lyrics.base_url` — LRCLIB API base URL (default `https://lrclib.net/api`).
- `lyrics.timeout_seconds` — request timeout in seconds; must be greater than `0` (default `3.0`).
- `lyrics.user_agent` — `User-Agent` header; empty resolves to `Subshim/<installed package version>` (default `""`).

Endpoints:

| Endpoint | Behaviour |
|---|---|
| `GET /rest/getLyricsBySongId` | Returns OpenSubsonic `lyricsList.structuredLyrics` from LRCLIB. Synced lyrics carry millisecond start stamps; plain lyrics are returned without stamps. When LRCLIB has nothing for the track or is unreachable, the response is an empty `lyricsList` with HTTP 200. |
| `GET /rest/getLyrics` | Legacy stub: always HTTP 200 with an empty `lyrics` element. |

`.lrc` sidecar on download: when a track download runs and LRCLIB returns lyrics, Subshim writes an `.lrc` file next to the audio file with the same stem and parent directory (for example `song.mp3` and `song.lrc`). Synced lyrics are written with timestamps; unsynced lyrics are written as plain lines. If LRCLIB returns nothing, no sidecar is written. A failed sidecar write is logged and never fails the download.

Optional tag embedding: with `tagging.enabled: true` and `tagging.embed_lyrics: true`, the plain-text lyrics from the same LRCLIB result are embedded in the audio file's lyrics tag (ID3v2.4 `USLT` for MP3, Vorbis `LYRICS` for FLAC/OGG/Opus, MP4 `©lyr` for M4A/MP4). See [docs/configuration.md](docs/configuration.md) for the full `lyrics` and `tagging` reference and environment-variable overrides.

Full reference: [docs/configuration.md](docs/configuration.md). API details: [docs/subsonic-api.md](docs/subsonic-api.md).

## Quick start

### With pip (published release)

Install the stable release from PyPI:

```bash
pip install subshim==1.0.0
# or install the latest release
pip install subshim
```

The `testkit` extra adds the provider conformance suite:

```bash
pip install "subshim[testkit]==1.0.0"
```

`dev` and `docs` extras are available for contributing. See
[docs/getting-started.md](docs/getting-started.md) for configuration and first
run steps.

### With uv (recommended for development)

Install dependencies and prepare the environment:
```bash
uv sync --all-extras
cp .env.example .env
```
Edit .env: set `SUBSHIM_UPSTREAM_URL`, `SUBSHIM_UPSTREAM_USER`, `SUBSHIM_UPSTREAM_PASS`.

Run:
```bash
uv run subshim serve --config ./config.yaml
```

### With Docker (production)

The image is published multi-arch (linux/amd64 and linux/arm64) to
`ghcr.io/phxrus/subshim` from `v*` tags via the [release
workflow](.github/workflows/release-image.yml), and is scanned on every PR
with Trivy (blocking on HIGH and CRITICAL findings).

Build and run locally:
```bash
docker build -t subshim .
docker run -d --name subshim \
  -p 8080:8080 \
  -v "$PWD/config:/config" \
  -v "$PWD/data:/data" \
  -e SUBSHIM_UPSTREAM_URL="https://music.example.com" \
  -e SUBSHIM_UPSTREAM_USER="user" \
  -e SUBSHIM_UPSTREAM_PASS="secret" \
  subshim
```
Pull the published multi-arch image (Docker selects your platform):
```bash
docker pull ghcr.io/phxrus/subshim:<version>
```
Place config.yaml in config/ (see `config.yaml.example`).

Then point your client at:
- Server: [http://localhost:8080](http://localhost:8080/)
- Username / password: values from `config.yaml`, section clients

## Documentation

- [Getting started](docs/getting-started.md) — install, configure, run, connect a client, first index scan
- [FAQ](docs/faq.md) — providers, config/secrets, rate limiting, lyrics/`.lrc`, playlist sync, performance, writing a provider
- [Migration from octo-fiesta](docs/migration-from-octo-fiesta.md) — concept mapping, what is not supported, migration steps
- [Provider catalog](docs/providers.md) — built-in and community providers, capabilities, install steps, plugin_api v1.0 handshake
- [MCP server](docs/mcp.md) — optional `subshim[mcp]` stdio server with `library_status`, `diagnose`, `search` and `add_to_index` tools

Full references: [docs/configuration.md](docs/configuration.md),
[docs/subsonic-api.md](docs/subsonic-api.md), [docs/security.md](docs/security.md),
[docs/performance.md](docs/performance.md), [docs/plugin-api/](docs/plugin-api/).

## Configuration

Minimal `config.yaml`:

```yaml
server:
  host: 0.0.0.0
  port: 8080
upstreams:
  - name: main
    type: subsonic_upstream
    url: https://music.example.com
    username: your_upstream_username
    password: your_upstream_password
    default: true
clients:
  - username: your_client_username
    password: your_client_password
```
Secrets come from environment variables only (`.env`; see `.env.example`), which
override matching fields in `config.yaml`. `${VAR}` substitution inside
`config.yaml` is not performed, so write literal values or omit the upstream and
client fields and use the flat `SUBSHIM_UPSTREAM_*` and `SUBSHIM_CLIENT_*`
variables instead. Validation runs at startup: on error the container does not
start and prints the reason.

Full reference: [docs/configuration.md](docs/configuration.md).

## Architecture

```mermaid
flowchart TB
    subgraph http["HTTP layer (FastAPI)"]
        direction LR
        h1["/rest/*"]
        h2["/health"]
        h3["/metrics"]
    end
    subgraph service["Service layer"]
        direction LR
        s1["Upstream manager"]
        s2["Providers"]
        s3["Path templates"]
    end
    subgraph storage["Storage layer"]
        direction LR
        st1["SQLite index"]
        st2["Cover cache"]
        st3["Config"]
    end
    ext["External providers<br/>(pip packages via entry_points)"]
    http --> service
    service --> storage
    service -.-> ext
```

- The Service layer is separate from HTTP. This is what makes it  
    possible to add a CLI or the optional MCP adapter without rewriting  
    the logic.
- Providers are plugins loaded via entry_points. A third-party  
    provider installs without rebuilding the image. To write one, follow  
    [docs/provider-template.md](docs/provider-template.md).
- No UI. Details: [docs/architecture.md](docs/architecture.md).

## Development

Install dependencies:
```bash
uv sync --all-extras
```

Full check (lint + format + types + tests). The same gate runs on both
platforms:

- Linux/macOS: `make check`
- Windows: `powershell -File scripts/check.ps1` (or `pwsh -File scripts/check.ps1` where PowerShell 7 is installed)

`scripts/check.ps1` runs the gates in order and stops at the first failure,
printing the exit status of each step. It sets `NO_COLOR` and `TERM=dumb`
(unless `FORCE_COLOR` is set) so rich-colored CLI output cannot break the
CLI version test:

```powershell
uv run ruff check .
uv run ruff format --check .
uv run mypy .
uv run pytest -q
uv run pytest -m conformance -q
```

The last step selects the provider conformance suite; while that selector
still matches nothing (item 154), the script prints a warning instead of
failing.

Local run:
```bash
uv run subshim serve --config ./config.yaml
```

Requirements: Python 3.12+, uv, Docker (for integration tests).

Contributor and agent rules: [AGENTS.md](AGENTS.md). Architecture  
decisions: [docs/adr/](docs/adr/).

## Contributing
See [CONTRIBUTING.md](CONTRIBUTING.md): how to run checks, PR format, commit
conventions. Read the [Code of Conduct](CODE_OF_CONDUCT.md) before
contributing.

## Security
If you find a vulnerability, report it privately via [GitHub Security Advisories](https://github.com/phxrus/subshim/security/advisories/new)  
or by email to the repository owner. Do not open a public issue.

## Monitoring
- GET `/health` returns {"status":"ok","version":"1.0.0"} (the installed
    package version; no upstream field).
- GET `/metrics` exposes `prometheus_client` default process metrics, gated by  
    `SUBSHIM_OBSERVABILITY_METRICS_ENABLED` (default true); no Subshim-specific  
    application metrics are collected yet (see `docs/configuration.md`).
- Logs are structured JSON (structlog), readable with jq and  
    collectable by Loki/Grafana.

There is no web UI and none is planned.

## Library status and diagnose

Two read-only commands inspect the library index and the installation:

| Command | What it does |
|---|---|
| `subshim status [--db <path>] [--format json\|table]` | Counts library files per root (`downloads` / `persisted`), last scan id, trash entries per root, and every provider candidate's status plus declared capabilities. Read-only; never writes to the index. |
| `subshim diagnose [<track_id>] [--db <path>] [--local <path>]` | Without an argument: self-check of config importability, `subshim.testkit` importability, conformance command name, and provider entry points. With a track id: ordered checks against the fixture DB plus a local file (fixture DB present/valid, local file present, track in fixture DB, local file readable). Skip never fails; exit code is non-zero only on a hard fail. |

```bash
uv run subshim status --format json
uv run subshim diagnose
uv run subshim diagnose track:1 --db ./library-index.db --local ./track.mp3
```

## Origin
Subshim is a rewrite of [octo-fiesta](https://github.com/V1ck3s/octo-fiesta) from C# to Python. 
The reasons and architectural decisions are recorded in [docs/adr/](docs/adr/).

Provider ideas and structure are inspired by  [Music Assistant](https://github.com/music-assistant/server). 
Some  endpoints are cross-checked against [Supysonic](https://github.com/spl0k/supysonic) and [Meelo](https://github.com/Arthi-chaud/Meelo).
## License
MIT. See [LICENSE](LICENSE).
## Acknowledgements
- [OpenSubsonic](https://opensubsonic.netlify.app/) - specification.
- [Music Assistant](https://github.com/music-assistant/server) - reference for the provider architecture.
- [Supysonic](https://github.com/spl0k/supysonic),  [Meelo](https://github.com/Arthi-chaud/Meelo),  [Navidrome](https://github.com/navidrome/navidrome) - reference Subsonic servers.
