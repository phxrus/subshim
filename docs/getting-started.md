---
modified: 2026-12-21T18:10:00+05:00
---

# Getting started with Subshim

Subshim is a thin Subsonic-compatible shim: it speaks Subsonic/OpenSubsonic to
your music clients (Symfonium, DSub, Feishin, substreamer, …) and each music
source's native API to your providers (a Subsonic-compatible upstream such as
Navidrome, a local folder, Yandex Music, or a community provider). Clients see
one ordinary Subsonic server; Subshim decides where to fetch a track, how to
save it, and what to name the file. A WebDAV, SMB or NFS library is supported
by mounting it at the OS level and pointing the built-in `local` provider at
the mount — see
[Remote file sources (WebDAV/SMB/NFS)](providers.md#remote-file-sources-webdavsmbnfs).

This guide walks through installing Subshim, configuring it, running it, and
connecting a client for the first time.

## 1. Install Subshim

### With pip

```bash
pip install subshim==1.0.0
```

### With uv (recommended for development)

```bash
uv pip install subshim==1.0.0
```

Subshim requires Python 3.12+. The package provides the `subshim` console
command (see [Configuration](#configuration) below).

The `testkit` extra installs the provider conformance suite:

```bash
pip install "subshim[testkit]==1.0.0"
```

The optional `mcp` extra installs the stdio MCP server (`subshim mcp serve`);
the base install pulls no MCP dependencies. See [MCP server](mcp.md).

### Optional: a provider package

The built-in `local` and `subsonic_upstream` providers ship with core. The
`yandex` provider is a separate package:

```bash
pip install subshim-provider-yandex==0.6.4
```

Community providers install through the `subshim.providers` entry-point group
— see [docs/providers.md](providers.md) and
[docs/plugin-api/CHANGELOG.md](plugin-api/CHANGELOG.md).

## 2. Create the configuration

Configuration loads in priority order: `config.yaml` (file), then
`SUBSHIM_*` environment variables, then CLI flags when launching
`subshim serve`. Secrets come from environment variables only — never from
`config.yaml`. See the full reference in
[docs/configuration.md](configuration.md).

### The fastest way: flat environment variables (.env)

Create a `.env` next to where you run Subshim:

```bash
# .env
SUBSHIM_UPSTREAM_URL=http://navidrome:4533
SUBSHIM_UPSTREAM_USER=me
SUBSHIM_UPSTREAM_PASS=secret
SUBSHIM_CLIENT_USER=player
SUBSHIM_CLIENT_PASS=secret
SUBSHIM_DATA_DIR=/data
SUBSHIM_STORAGE_MODE=cache
SUBSHIM_CACHE_TTL=3600
SUBSHIM_PATH_TEMPLATE={artist}/{album}/{track:02d} - {title}
```

These flat variables assemble one upstream (type `subsonic_upstream`) and one
client without any YAML. `SUBSHIM_DATA_DIR` is where state (`library.db`,
`covers/`) lives (`/data` in Docker; on Windows without it set, Subshim falls
back to `%LOCALAPPDATA%/Subshim`). Media defaults to `/cache` when it exists
and is writable (`/cache/downloads` and `/cache/persisted`), otherwise it falls
back under the effective data directory for 1.5.x/1.6.0 compatibility.

### Or a full config.yaml

```yaml
# config.yaml
server:
  host: "0.0.0.0"
  port: 8080

upstreams:
  - name: "main"
    type: "subsonic_upstream"
    url: "http://navidrome:4533"
    username: "me"
    password: "secret"
    default: true
    priority: 10

clients:
  - username: "player"
    password: "secret"

storage:
  backend: "sqlite"
  sqlite_path: "/data/library.db"
  wal_mode: true

observability:
  metrics_enabled: true
  metrics_path: "/metrics"
```

Place `config.yaml` in `./config` (Docker) or next to your `.env`. Nested
settings use a double underscore in env vars, e.g.
`SUBSHIM_SERVER__PORT=8080`. `config.yaml` does not expand `${VAR}` — write
real values or nothing.

## 3. Run the server

### Locally (development)

```bash
subshim serve --config ./config.yaml
```

Flags: `--config`/`-c` (path to the config file, default `./config.yaml`),
`--port` (overrides config), `--host`. Env overrides take precedence over the
file.

If the file passed to `--config` does not exist (or is empty), `serve` logs a
warning naming the missing path and starts with the built-in defaults plus any
`SUBSHIM_*` environment variables instead of exiting. It does not create a
config file. Other commands that take `--config` (for example `library scan`,
`library upgrade` and `library trash purge`) still treat a missing file as an
error and exit non-zero.

```bash
# Example: override the port from the environment
SUBSHIM_SERVER__PORT=8080 subshim serve --config ./config.yaml
```

The server listens on `http://localhost:8080` (or the configured host/port).

### With Docker (production)

The published multi-arch image (linux/amd64, linux/arm64) is
`ghcr.io/phxrus/subshim`, built from `v*` tags and scanned on every PR with
Trivy (blocking on HIGH and CRITICAL findings). It runs as non-root user
`appuser` (uid 1000, gid 1000) and includes a HEALTHCHECK that polls
`http://localhost:8080/health` every 30s.

Pull and run:

```bash
docker pull ghcr.io/phxrus/subshim:1.0.0
docker run -d --name subshim \
  -p 8080:8080 \
  -v "$PWD/config:/config:ro" \
  -v "$PWD/data:/data" \
  -v "$PWD/cache/downloads:/cache/downloads" \
  -v "$PWD/cache/persisted:/cache/persisted" \
  -v "$PWD/plugins:/plugins:ro" \
  -e SUBSHIM_UPSTREAM_URL="http://navidrome:4533" \
  -e SUBSHIM_UPSTREAM_USER="me" \
  -e SUBSHIM_UPSTREAM_PASS="secret" \
  -e SUBSHIM_CLIENT_USER="player" \
  -e SUBSHIM_CLIENT_PASS="secret" \
  -e SUBSHIM_DATA_DIR="/data" \
  -e SUBSHIM_DOWNLOAD__ENABLED="true" \
  ghcr.io/phxrus/subshim:1.0.0
```

Or build locally:

```bash
docker build -t subshim:local .
docker run -d --name subshim \
  -p 8080:8080 \
  -v "$PWD/config:/config:ro" \
  -v "$PWD/data:/data" \
  -v "$PWD/cache/downloads:/cache/downloads" \
  -v "$PWD/cache/persisted:/cache/persisted" \
  -v "$PWD/plugins:/plugins:ro" \
  subshim:local
```

`docker-compose.yml` passes variables from `.env` into the container and mounts
`./config` to `/config:ro`, `./data` to `/data`, `./cache/downloads` to
`/cache/downloads`, `./cache/persisted` to `/cache/persisted`, and `./plugins`
to `/plugins:ro`. The compose mounts match the baked default config
(`docker/config.default.yaml`: `downloads_dir: /cache/downloads`,
`persisted_dir: /cache/persisted`), so no download-env overrides are needed for
the default layout. `/data` is state to back up; `/cache` is disposable media
cache and can be deleted safely. See the Compose file for the full variable
list (`SUBSHIM_STORAGE_MODE`, `SUBSHIM_CACHE_TTL`, …).

Host prep (run once): create the bind dirs and chown them to uid/gid 1000 so the
container's `appuser` can write to them — Docker creates missing bind dirs as
`root:root`, which `appuser` cannot write to:

```bash
mkdir -p config data cache/downloads cache/persisted plugins
chown -R 1000:1000 config data cache plugins
```

Inside the container these are `/config`, `/data`, `/cache/downloads` and
`/cache/persisted`; `/plugins` is the plugin target, owned by
uid/gid 1000 and mounted read-only for serving. `appuser` is uid/gid 1000.

The image's entry point is `subshim serve --config /config/config.yaml`; mount
your own `config.yaml` to `/config/config.yaml` or supply `SUBSHIM_*` env vars
at runtime. If `/config/config.yaml` is missing (for example when an empty host
directory is bind-mounted over `/config`), the server logs a warning naming
`/config/config.yaml` and starts with built-in defaults and the `SUBSHIM_*`
environment variables instead of crash-looping.

**Upgrading from 1.0.0 or earlier:** the image now runs as uid/gid `1000`
(previously uid `10000`) so bind-mounted volumes match the usual first host user.
Volumes created by the old image are still owned by `10000`; fix ownership once
from the host:

```bash
sudo chown -R 1000:1000 ./data ./cache ./config ./plugins
```

**Upgrade note — 1.6 state/cache split:** state stays under `/data`
(`library.db*`, covers), while media returns to `/cache`: `/cache/downloads`
(temp cache, swept by TTL) and `/cache/persisted` (promoted tracks, never
swept; renamed from the 1.5.0 default `/data/downloads-persisted`). Existing
deployments that want the new default layout should move persisted files from
`/data/downloads-persisted` to `/cache/persisted` and mount
`./cache/downloads:/cache/downloads` and `./cache/persisted:/cache/persisted`,
or keep old mounts by setting `SUBSHIM_DOWNLOAD__DOWNLOADS_DIR` and
`SUBSHIM_DOWNLOAD__PERSISTED_DIR` explicitly. Without a writable `/cache`,
media falls back under `SUBSHIM_DATA_DIR`, so `SUBSHIM_DATA_DIR=/data` alone
keeps working. Moving files alone does not rewrite `tracks.local_path` in
SQLite; re-scan after moving. `/data` should be backed up; `/cache` is safe to
delete because metadata survives and missing files are returned as Subsonic
404 (code 70) and re-downloaded in the background when downloads are enabled.
Persisted files are never swept, so back up `/cache/persisted` if you want to
keep them without re-downloading.

## 4. Connect a Subsonic client

Point your client at the running server:

- Server: `http://localhost:8080` (or your host/port)
- Username / password: the `clients` values from config (`.env`:
  `SUBSHIM_CLIENT_USER` / `SUBSHIM_CLIENT_PASS`)
- API version: `1.16.1` (Subshim implements Subsonic API v1.16.1,
  OpenSubsonic compatible — see [docs/subsonic-api.md](subsonic-api.md))

Supported clients include Symfonium, DSub, Feishin, substreamer, Ultrasonic,
and Clementine. For a new client, run `ping`, `getIndexes`, `search3`, and
`stream` — if those work, the rest usually does too.

Feishin's login form requires a non-empty username and password and calls
`GET /rest/getUser` after login; Subshim answers `getUser` natively for the
authenticated user. If a client still forces a login form on a trusted private
network, you can opt into guest/no-auth mode with `auth.guest_mode: true` (env:
`SUBSHIM_AUTH__GUEST_MODE=true`): missing or arbitrary credentials are then
accepted as the synthetic `guest` user (a non-admin with all roles `false`).
The default is `false`, and normal authentication is unchanged while it is off.

> **Warning:** `auth.guest_mode: true` disables authentication for `/rest/*`.
> Anyone who can reach the server is treated as an authenticated user. Never
> enable it when Subshim is exposed to the public internet or an untrusted
> network. See [docs/configuration.md](configuration.md#guestno-auth-mode-authguest_mode).

## 5. First index scan

Subshim builds its library index lazily. For the `local` provider, the folder
is scanned on first use. To scan and inspect the index explicitly:

```bash
subshim library scan --config ./config.yaml
```

Default is a dry run: it reports missing, untracked, and modified entries
without writing anything. With `--fix` it removes stale index rows (index-only;
it never touches library files).

To see what was indexed:

```bash
subshim library index --json
subshim status --format json
```

`status` shows the index path, file counts per root (`downloads` /
`persisted`), last scan id, trash entries, and each provider's status with
declared capabilities. `diagnose` runs a self-check of config importability and
provider entry points:

```bash
subshim diagnose
```

## What comes next

- Full config reference: [docs/configuration.md](configuration.md)
- Subsonic API endpoints: [docs/subsonic-api.md](subsonic-api.md)
- Provider catalog and how to install a provider: [docs/providers.md](providers.md)
- Security model (secrets, rate limiting at the edge): [docs/security.md](security.md)
- Performance numbers: [docs/performance.md](performance.md)
- FAQ: [docs/faq.md](faq.md)
- Deployment examples (docker-compose + reverse proxy): [docs/deployment.md](deployment.md)
