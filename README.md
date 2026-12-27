![CI](https://github.com/phxrus/subshim/actions/workflows/ci.yml/badge.svg)
[![PyPI](https://img.shields.io/pypi/v/subshim)](https://pypi.org/project/subshim/)
[![Python](https://img.shields.io/pypi/pyversions/subshim)](https://pypi.org/project/subshim/)
[![License](https://img.shields.io/github/license/phxrus/subshim)](LICENSE)
[![OpenSubsonic](https://img.shields.io/badge/OpenSubsonic-compatible-blue)](https://opensubsonic.netlify.app/)

![subshim](docs/assets/subshim-banner.jpeg)

# Subshim

A thin shim that speaks **Subsonic/OpenSubsonic** to your clients and each
source's **native API** to your music providers.

Clients see one ordinary Subsonic server. Subshim decides where to fetch a
track, how to save it, and what to name the file.

**Status:** stable 1.x series under semantic versioning. The provider contract
(`plugin_api v1.0`) is frozen; breaking changes require a major release.

## Why this exists

You already run a Subsonic-compatible server (Navidrome, Airsonic, Gonic,
Supysonic) — or you want to connect clients to sources that do not speak
Subsonic at all. Subshim sits between clients and sources:

```
  Subsonic clients    Subshim           Music sources
  ----------------    -------           -------------
  Symfonium           /rest/* API       Navidrome
  DSub                path templates    Yandex Music (plugin)
  Feishin             SQLite index      local folder
  substreamer         cover cache       your provider
  your client         providers
```

Requests arrive as Subsonic API calls, are routed to whichever provider
serves the track, and are returned in Subsonic shape.

### What Subshim does NOT do

- It does not render HTML and has no web UI. Your client is the UI.
- It does not replace your main server. It is a shim, not a media server.
- It does not keep a separate music library. It transparently proxies and
  caches what it needs.

## Features

- **Subsonic/OpenSubsonic API** — 30 endpoints, each also accepting the
  `.view` suffix: `ping`, `getLicense`, `getMusicFolders`, `getIndexes`,
  `getMusicDirectory`, `getAlbum`, `getArtist`, `getAlbumList`,
  `getAlbumList2`, `getRandomSongs`, `getSongsByGenre`, `search`, `search2`,
  `search3`, `stream`, `download`, `getCoverArt`, `getPlaylists`,
  `getPlaylist`, `createPlaylist`, `updatePlaylist`, `deletePlaylist`,
  `star`, `unstar`, `setRating`, `scrobble`, `getStarred`, `getStarred2`,
  `getLyricsBySongId`, `getLyrics`. Full reference:
  [docs/subsonic-api.md](docs/subsonic-api.md).
- **Providers as plugins** — discovered via `entry_points`. `subsonic_upstream`
  and `local` ship with core; `yandex` is the external package
  [`subshim-provider-yandex`](https://github.com/phxrus/subshim-provider-yandex).
- **Path templates** — placeholders such as
  `{artist}/{album}/{track} - {title}` and `{date:yyyy-MM}`, plus conditional
  blocks `{if:field}...{/if}` with an optional `{else}` branch.
- **Tag writing on download** — `ID3v2.4`, `Vorbis`, `MP4` via mutagen
  (`tagging.enabled`, cover embedding via `tagging.embed_cover`).
- **SQLite index** of downloaded tracks (replacing `.mappings.json`) and a
  local library view.
- **Playlists, favourites, ratings, scrobble** — declared by providers that
  support them (`subsonic_upstream` declares playlists; `LocalProvider`
  declares none).
- **Playlist sync** — pull-only sync of provider playlists into extended-M3U8
  files (`subshim playlists sync`, dry-run by default, optional `auto_update`
  background loop; see [docs/playlist-sync.md](docs/playlist-sync.md)).
- **On-disk cover cache** — files at `<dir>/<hash[:2]>/<hash>` with LRU
  eviction by size limit (`storage.cover_cache_dir`,
  `storage.cover_cache_max_size`, default 512 MB).
- **Lyrics from [LRCLIB](https://lrclib.net)** — native
  `getLyricsBySongId`, legacy `getLyrics`, `.lrc` sidecar on download,
  optional tag embedding. See [Lyrics](#lyrics).
- **Observability** — `/health` and `/metrics`; structured JSON logs.
- **Config** — `config.yaml` plus environment variables.

## Plugins and the community ecosystem

Subshim core stays small on purpose: music sources live in ordinary Python
packages that anyone can publish. A third-party provider installs into the
same environment (or image) without rebuilding anything.

```bash
pip install subshim-provider-yandex
```

Install the package, and its `providers.<name>` / `SUBSHIM_<NAME>_*` settings
work exactly like the built-in ones.

- **Catalog** — built-in and community providers, their capabilities and
  install steps: [docs/providers.md](docs/providers.md). Add yours with a PR.
- **Enricher catalog** — built-in MusicBrainz enricher and external enricher
  plugins, template, install and conformance steps:
  [docs/enrichers.md](docs/enrichers.md).
- **Write a provider** — [docs/provider-template.md](docs/provider-template.md),
  contract in [docs/plugin-api/](docs/plugin-api/) (`plugin_api v1.0`).
- **Test a provider or enricher** — the `testkit` extra ships the conformance
  suite: `pip install "subshim[testkit]"` and `pytest --conformance` (or
  `pytest -m conformance` inside the checkout). It covers installed
  `subshim.providers` and `subshim.enrichers` entry points.
- **Provider ideas and provider structure** are inspired by
  [Music Assistant](https://github.com/music-assistant/server).

## Quick start

### pip (published release)

```bash
pip install subshim
# with the provider and enricher conformance suite
pip install "subshim[testkit]"
```

`dev` and `docs` extras are available for contributing. Configuration and
first-run steps: [docs/getting-started.md](docs/getting-started.md).

### Docker (production)

The image is published multi-arch (linux/amd64, linux/arm64) to
`ghcr.io/phxrus/subshim` from `v*` tags via the
[release workflow](.github/workflows/release-image.yml), and is scanned on
every PR with Trivy (blocking on HIGH and CRITICAL findings).

```bash
docker pull ghcr.io/phxrus/subshim:<version>

docker run -d --name subshim \
  -p 8080:8080 \
  -v "$PWD/config:/config:ro" \
  -v "$PWD/data:/data" \
  -v "$PWD/cache/downloads:/cache/downloads" \
  -v "$PWD/cache/persisted:/cache/persisted" \
  -v "$PWD/plugins:/plugins:ro" \
  -e SUBSHIM_UPSTREAM_URL="https://music.example.com" \
  -e SUBSHIM_UPSTREAM_USER="user" \
  -e SUBSHIM_UPSTREAM_PASS="secret" \
  -e SUBSHIM_CLIENT_USER="player" \
  -e SUBSHIM_CLIENT_PASS="secret" \
  -e SUBSHIM_DOWNLOAD__ENABLED="true" \
  ghcr.io/phxrus/subshim:<version>
```

Host prep (run once): create the bind dirs and chown them to uid/gid 1000 so the container's `appuser` can write to them — Docker creates missing bind dirs as `root:root`, which `appuser` cannot write to:

```bash
mkdir -p config data cache/downloads cache/persisted plugins
chown -R 1000:1000 config data cache plugins
```

`SUBSHIM_DOWNLOAD__ENABLED=true` is required for downloads to actually run; without it nothing is staged in the image's baked download directories. `/data` holds state only (`library.db` and covers), while `/cache` holds media: the baked default config (`docker/config.default.yaml`) uses `/cache/downloads` (TTL-swept temp cache, disposable) and `/cache/persisted` (tracks rated≥`promote_min_rating` or starred, promoted on `setRating`/`star`, never swept). When `/cache` is absent or not writable, media falls back under `SUBSHIM_DATA_DIR`; explicit `SUBSHIM_DOWNLOAD__*` or `SUBSHIM_CACHE_DIR` overrides the defaults.

### Volumes and backups

- **Back up `/data`** — it contains the SQLite library state (`library.db*`) and covers. Losing it loses track metadata, ratings, and playlist state.
- **`/cache` is safe to delete** — it is disposable media cache (`downloads` and `persisted`). Deleting it keeps the library metadata in `/data`; tracks with missing local files return Subsonic 404 (code 70) and are re-downloaded in the background when `download.enabled=true`. Back up `/cache/persisted` only if you want to keep promoted files without re-downloading them.

Plugins: the image bakes `SUBSHIM_PLUGINS_DIR=/plugins` and creates `/plugins` owned by uid/gid 1000; the example above mounts `./plugins:/plugins:ro` so the container starts with no providers installed. Install providers offline from a manifest — run `docker compose run --rm --entrypoint subshim plugins sync --manifest /config/plugins.yaml --target /plugins` with a writable `./plugins` mount (the sync target must be writable), then serve with `./plugins:/plugins:ro` and restart — check status with `subshim plugins list` (see the "Plugins" section of [docs/configuration.md](docs/configuration.md)). Only `subshim plugins sync` writes to `/plugins`; `serve` never reads `plugins.yaml` and never installs anything at startup.

Place `config.yaml` in `config/` (see `config.yaml.example`).

To build the image locally instead:

```bash
docker build -t subshim .
```

Then point your client at `http://localhost:8080` with the username/password
from the `clients` section of `config.yaml`.

### uv (recommended for development)

```bash
uv sync --all-extras
cp .env.example .env      # set SUBSHIM_UPSTREAM_URL / _USER / _PASS
uv run subshim serve --config ./config.yaml
```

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

Secrets come from environment variables only (`.env`; see `.env.example`),
which override matching fields in `config.yaml`. `${VAR}` substitution inside
`config.yaml` is not performed, so write literal values or omit the upstream
and client fields and use the flat `SUBSHIM_UPSTREAM_*` and
`SUBSHIM_CLIENT_*` variables instead. Validation runs at startup: on error the
container does not start and prints the reason.

Full reference: [docs/configuration.md](docs/configuration.md).

## Architecture

```text
  +----------------------------------------------------+
  | HTTP      FastAPI  /rest/*  /health  /metrics      |
  |            30 endpoints, OpenSubsonic              |
  +----------------------------------------------------+
  | Service   provider registry (entry_points)         |
  |           path templates  playlists  lyrics        |
  +----------------------------------------------------+
  | Storage   SQLite index  cover cache  config        |
  +----------------------------------------------------+
            ^ entry_points: pip packages
            subshim-provider-yandex, ...
```

- The service layer is separate from HTTP. This is what makes it possible to
  add a CLI or the optional MCP adapter without rewriting the logic.
- Providers are plugins loaded via `entry_points`. A third-party provider
  installs without rebuilding the image. To write one, follow
  [docs/provider-template.md](docs/provider-template.md).
- No UI. Details: [docs/architecture.md](docs/architecture.md).
- The optional `subshim[mcp]` stdio server exposes `library_status`,
  `diagnose`, `search` and `add_to_index`: [docs/mcp.md](docs/mcp.md).

## Lyrics

Subshim fetches lyrics from [LRCLIB](https://lrclib.net) and `.lrc` sidecars
directly instead of relaying the request to an upstream.

| Endpoint | Behaviour |
|---|---|
| `GET /rest/getLyricsBySongId` | Returns OpenSubsonic `lyricsList.structuredLyrics` from LRCLIB. Synced lyrics carry millisecond start stamps; plain lyrics are returned without stamps. When LRCLIB has nothing for the track or is unreachable, the response is an empty `lyricsList` with HTTP 200. |
| `GET /rest/getLyrics` | Legacy lyrics by artist/title: matching library `.lrc` sidecar first, then LRCLIB `/get`. Returns `lyrics.value` (plain text, lines joined with `\n`), `lyrics.artist` and `lyrics.title` from track metadata; XML renders `<lyrics artist="..." title="...">value</lyrics>`. On a miss returns HTTP 200 with an empty-value lyrics object (`{"artist":"","title":"","value":""}` in JSON). |

`.lrc` sidecar on download: when a download runs and LRCLIB returns lyrics,
Subshim writes an `.lrc` file next to the audio file with the same stem
(`song.mp3` and `song.lrc`). Synced lyrics are written with timestamps;
unsynced lyrics as plain lines. If LRCLIB returns nothing, no sidecar is
written. A failed sidecar write is logged and never fails the download.

Optional tag embedding: with `tagging.enabled: true` and
`tagging.embed_lyrics: true`, plain-text lyrics from the same LRCLIB result are
embedded in the audio file's lyrics tag (`USLT` for MP3, `LYRICS` for
FLAC/OGG/Opus, `©lyr` for M4A/MP4).

Configuration (`config.yaml` → `lyrics`):

```yaml
lyrics:
  base_url: "https://lrclib.net/api"   # LRCLIB API base URL
  timeout_seconds: 3.0                 # must be > 0
  user_agent: ""                       # empty → Subshim/<version>
```

Full reference: [docs/configuration.md](docs/configuration.md).

## Operations

**Monitoring**

- `GET /health` → `{"status":"ok","version":"<installed package version>"}`
  (no upstream field).
- `GET /metrics` — `prometheus_client` default process metrics, gated by
  `SUBSHIM_OBSERVABILITY_METRICS_ENABLED` (default true); no
  Subshim-specific application metrics yet (see
  [docs/configuration.md](docs/configuration.md)).
- Logs are structured JSON (structlog), readable with `jq` and collectable by
  Loki/Grafana.

**Inspecting the library**

| Command | What it does |
|---|---|
| `subshim config validate [--config <path>]` | Validates the effective configuration (YAML plus `SUBSHIM_*` environment overlay) offline and read-only; exits non-zero and prints every error with its key path. |
| `subshim config dump [--config <path>]` | Prints the effective merged configuration as YAML with secret values masked (`***`); never writes a file and has no secret-show flag. |
| `subshim status [--db <path>] [--format json\|table]` | Counts library files per root (`downloads` / `persisted`), last scan id, trash entries per root, and every provider candidate's status plus declared capabilities. Read-only; never writes to the index. |
| `subshim diagnose [<track_id>] [--db <path>] [--local <path>]` | Without an argument: self-check of config importability, `subshim.testkit` importability, conformance command name, and provider entry points. With a track id: ordered checks against the fixture DB plus a local file. Skip never fails; exit code is non-zero only on a hard fail. |

```bash
uv run subshim status --format json
uv run subshim diagnose
uv run subshim diagnose track:1 --db ./library-index.db --local ./track.mp3
```

**Security** — if you find a vulnerability, report it privately via
[GitHub Security Advisories](https://github.com/phxrus/subshim/security/advisories/new)
or by email to the repository owner. Do not open a public issue.

## Documentation

- [Getting started](docs/getting-started.md) — install, configure, run,
  connect a client, first index scan
- [Configuration](docs/configuration.md) — full `config.yaml` and environment
  reference
- [Subsonic API](docs/subsonic-api.md) — endpoints and supported parameters
- [FAQ](docs/faq.md) — providers, config/secrets, rate limiting, lyrics/`.lrc`,
  playlist sync, performance, writing a provider
- [Deployment examples](docs/deployment.md) — docker-compose (subshim + Navidrome,
  subshim + Yandex) and reverse-proxy configs (Caddy, Nginx, Traefik) with
  streaming-critical settings
- [Provider catalog](docs/providers.md) — built-in and community providers,
  capabilities, install steps, `plugin_api v1.0` handshake
- [Enricher catalog](docs/enrichers.md) — built-in MusicBrainz enricher,
  external enricher plugins, template, install and conformance steps
- [Coming from octo-fiesta](docs/migration-from-octo-fiesta.md) — concept
  mapping, what is not supported, migration steps
- [MCP server](docs/mcp.md) — optional `subshim[mcp]` stdio server
- [Architecture](docs/architecture.md) · [Security](docs/security.md) ·
  [Performance](docs/performance.md) · [ADRs](docs/adr/) ·
  [Plugin API](docs/plugin-api/)

## Development

```bash
uv sync --all-extras
```

Full check (lint + format + types + tests). The same gate runs on both
platforms:

- Linux/macOS: `make check`
- Windows: `powershell -File scripts/check.ps1` (or `pwsh -File scripts/check.ps1`
  where PowerShell 7 is installed)

`scripts/check.ps1` runs the gates in order, stops at the first failure, and
prints the exit status of each step. It sets `NO_COLOR` and `TERM=dumb`
(unless `FORCE_COLOR` is set) so rich-coloured CLI output cannot break the CLI
version test:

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

Requirements: Python 3.12+, uv, Docker (for integration tests). Contributor and
agent rules: [AGENTS.md](AGENTS.md).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for how to run checks, PR format and
commit conventions, and the [Code of Conduct](CODE_OF_CONDUCT.md) before
contributing.

Contributions that need no core change are especially welcome: a provider
package, an entry in [docs/providers.md](docs/providers.md), a fix in
[docs/](docs/). Open an issue first if the change touches `plugin_api` —
it is frozen at v1.0.

## Origin

Subshim is **inspired by** [octo-fiesta](https://github.com/V1ck3s/octo-fiesta),
a C# project that first connected Subsonic clients to music sources outside
the Subsonic ecosystem. Subshim takes that idea as its starting point and
builds it in Python around a plugin-first core: providers are separate pip
packages rather than code inside the server. The reasoning and the
architectural decisions are recorded in [docs/adr/](docs/adr/).

Provider ideas and structure are inspired by
[Music Assistant](https://github.com/music-assistant/server). Some endpoints
are cross-checked against [Supysonic](https://github.com/spl0k/supysonic) and
[Meelo](https://github.com/Arthi-chaud/Meelo).

## Acknowledgements

- [OpenSubsonic](https://opensubsonic.netlify.app/) — specification.
- [Music Assistant](https://github.com/music-assistant/server) — reference for
  the provider architecture.
- [Supysonic](https://github.com/spl0k/supysonic),
  [Meelo](https://github.com/Arthi-chaud/Meelo),
  [Navidrome](https://github.com/navidrome/navidrome) — reference Subsonic
  servers.

## License

MIT. See [LICENSE](LICENSE).
