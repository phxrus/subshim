---
modified: 2026-12-21T00:00:00+05:00
---

# Migrating from octo-fiesta to Subshim

Subshim is a rewrite of
[octo-fiesta](https://github.com/V1ck3s/octo-fiesta) from C# to Python. It is
the successor: a thin Subsonic-compatible shim that speaks Subsonic/OpenSubsonic
to your clients and each music source's native API to your providers. This
document maps octo-fiesta concepts to Subshim, lists what is and is not
supported, and gives the migration steps for config and client setup.

## What Subshim is (and is not)

Subshim is **not** a drop-in replacement that reads octo-fiesta's config or
database. It is a separate project with its own config format (`config.yaml` +
`SUBSHIM_*` env vars), its own SQLite index, and its own provider model. It does
not keep a separate music library — it transparently proxies and caches what it
needs.

Key facts about the current shipped state:

- Current release: `1.0.0` (2026-12-21).
- Status: stable 1.0.0 (semver, plugin_api v1.0). Subshim 1.x releases stay
  backwards compatible under semantic versioning; breaking changes require a
  major release, and the provider contract is frozen at plugin_api v1.0.
- Subshim speaks Subsonic API v1.16.1 (OpenSubsonic compatible) — 32 endpoints,
  each also with the `.view` suffix. See
  [docs/subsonic-api.md](subsonic-api.md).
- It has no web UI and renders no HTML; your Subsonic client is the UI.
- Providers are plugins loaded through the `subshim.providers` entry-point
  group. Built-in: `local` (folder) and `subsonic_upstream` (another Subsonic
  server). `yandex` ships in the external package
  `subshim-provider-yandex`. See [docs/providers.md](providers.md).

## Concept mapping: octo-fiesta → Subshim

| octo-fiesta | Subshim equivalent | Notes |
|---|---|---|
| Download index in `.mappings.json` | SQLite index (`library.db` / `library-index.db`) | Migrated once with `subshim migrate-mappings` |
| C# provider model | Python `MusicProvider` ABC, plugins via entry points | Built-in providers `local`, `subsonic_upstream`; `yandex` external |
| Config file (octo-fiesta YAML/JSON) | `config.yaml` + `SUBSHIM_*` env vars | Secrets via env only; `.env` is the documented location |
| Subsonic API server | `subshim serve` (FastAPI) on `http://host:port` | `/rest/*` endpoints, Basic auth / `u`/`p` / token `t`/`s` |
| Local music folder scan | `local` provider (folder scan, lazy index) | `config["url"]` is the folder path |
| Upstream Subsonic server | `subsonic_upstream` provider | Proxies to a Navidrome/Airsonic/Gonic/Supysonic upstream |
| `.mappings.json` track fields (`provider`, `externalId`, `localPath`, …) | SQLite `tracks` table columns (`provider`, `external_id`, `local_path`, …) | Same data, different store |

## What is not supported

Do not assume octo-fiesta behaviour carries over. Based on the shipped code:

- **No direct import of octo-fiesta config.** Subshim reads `config.yaml` and
  `SUBSHIM_*` env vars only; there is no converter for an octo-fiesta config
  file. Rewrite upstream/client entries in Subshim format (see
  [docs/configuration.md](configuration.md)).
- **No automatic migration of downloaded files or library state.** Only the
  `.mappings.json` download index migrates to SQLite. Downloaded audio files
  stay where octo-fiesta left them; re-point your `local` folder at them in
  Subshim config.
- **No octo-fiesta-specific providers beyond `local`/`subsonic_upstream`.** The
  `yandex` provider exists as an external package; any other octo-fiesta
  provider must be ported as a new `subshim.providers` entry-point package
  (see [docs/provider-template.md](provider-template.md)).
- **No web UI.** Subshim renders no HTML; a Subsonic client is required.
- **No separate music library kept by Subshim.** It proxies/caches; it does not
  replace your main server.

## Migration steps

### 1. Install Subshim

```bash
pip install subshim==1.0.0
# or
uv pip install subshim==1.0.0
```

If you used the Yandex provider in octo-fiesta, install the external package:

```bash
pip install subshim-provider-yandex==0.3.0
```

### 2. Migrate the download index (`.mappings.json` → SQLite)

octo-fiesta stored its download index in `.mappings.json` (version 1, with
`provider`, `externalId`, `localPath`, `contentHash`, `title`, `artist`, …).
Subshim stores the same data in SQLite (`tracks` table). Migrate once:

```bash
subshim migrate-mappings --input /path/to/.mappings.json --db /data/library.db
```

Options:
- `--input` / `-i` — path to `.mappings.json` (required)
- `--db` / `-d` — path to the SQLite database (default `/data/library.db`)
- `--dry-run` — only show what will be done; do not write
- `--force` — overwrite existing records (default: skip)
- `--batch-size` — batch size (default 1000)

There is no `--backup` flag: `.mappings.json` is not renamed or deleted
automatically. Keep or delete it manually after verification.

On Windows, when `SUBSHIM_DATA_DIR` is not set, Subshim falls back to
`%LOCALAPPDATA%/Subshim` — point `--db` there instead of `/data/library.db`.

Post-migration checks:

```bash
sqlite3 /data/library.db "SELECT COUNT(*) FROM tracks;"
sqlite3 /data/library.db "SELECT provider, external_id, title, artist FROM tracks LIMIT 5;"
```

### 3. Write Subshim configuration

Create `.env` (secrets) and/or `config.yaml`. Minimal `.env`:

```bash
# .env
SUBSHIM_UPSTREAM_URL=http://your-subsonic-server:4533
SUBSHIM_UPSTREAM_USER=me
SUBSHIM_UPSTREAM_PASS=secret
SUBSHIM_CLIENT_USER=player
SUBSHIM_CLIENT_PASS=secret
SUBSHIM_DATA_DIR=/data
SUBSHIM_STORAGE_MODE=cache
SUBSHIM_CACHE_TTL=3600
```

For a local folder instead of an upstream, use `type: local` in `config.yaml`
with `url` set to the folder path (or configure via the corresponding env
vars — see [docs/configuration.md](configuration.md) for the full reference).

Secrets come from env vars only; `config.yaml` does not expand `${VAR}`.

### 4. Run Subshim

```bash
subshim serve --config ./config.yaml
```

The server listens on `http://localhost:8080` (or configured host/port).

### 5. Re-point your client

Point your Subsonic client at Subshim instead of the octo-fiesta server:

- Server: `http://localhost:8080` (your Subshim host/port)
- Username / password: the `clients` values from config
- API version: `1.16.1`

Then run `ping`, `getIndexes`, `search3`, `stream` to confirm the client works.
For the `local` provider, trigger the first folder scan:

```bash
subshim library scan --config ./config.yaml
```

(Dry run by default; `--fix` removes stale index rows only.)

## Related docs

- [docs/getting-started.md](getting-started.md) — install and first run
- [docs/configuration.md](configuration.md) — full config and env reference
- [docs/subsonic-api.md](subsonic-api.md) — supported Subsonic endpoints
- [docs/security.md](security.md) — secrets, no secrets in DB
- [docs/migration.md](migration.md) — `.mappings.json` → SQLite (detailed)
- [docs/providers.md](providers.md) — provider catalog
