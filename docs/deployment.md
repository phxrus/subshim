---
modified: 2026-12-27T00:00:00+05:00
---

# Deployment examples

Deployment examples for Subshim: Docker Compose stacks and reverse-proxy
configs. All examples are platform-neutral (Linux-style container paths;
Windows bind mounts use host path syntax) and use the actual current
environment/config names (`SUBSHIM_*`, `/data`, `/cache/downloads`,
`/cache/persisted`, `/plugins`, `/metrics`, `*_FILE` secrets).

They do not change any core defaults; they only show how to run the
existing image/config.

## Docker Compose examples

| Example | Upstream | File |
|---|---|---|
| Subshim + Navidrome | `subsonic_upstream` (Navidrome on the same Docker network) | [`docker-compose.navidrome.yml`](deployment-examples/docker-compose.navidrome.yml) |
| Subshim + Yandex Music | `yandex` provider (external package `subshim-provider-yandex`) | [`docker-compose.yandex.yml`](deployment-examples/docker-compose.yandex.yml) |

### Common setup (all Compose examples)

Host prep (run once): create the bind dirs and chown them to uid/gid 1000 so
the container's `appuser` can write to them — Docker creates missing bind dirs
as `root:root`, which `appuser` cannot write to:

```bash
mkdir -p config data cache/downloads cache/persisted plugins
chown -R 1000:1000 config data cache plugins
```

Copy `.env.example` to `.env` and fill in the real values:

```bash
cp .env.example .env
```

Then start the stack (run from the repo root):

```bash
docker compose -f docs/deployment-examples/docker-compose.navidrome.yml up -d
```

or

```bash
docker compose -f docs/deployment-examples/docker-compose.yandex.yml up -d
```

Point your Subsonic client at `http://localhost:8080` with the client
credentials from `.env` (`SUBSHIM_CLIENT_USER` / `SUBSHIM_CLIENT_PASS`).

The compose mounts match the baked default config
(`docker/config.default.yaml`: `downloads_dir: /cache/downloads`,
`persisted_dir: /cache/persisted`),
so no download-env overrides are needed for the default layout.

### Navidrome upstream

Subshim reaches Navidrome at `http://navidrome:4533` on the same Docker
network. Set `SUBSHIM_UPSTREAM_URL=http://navidrome:4533` in `.env` (the
Compose file defaults it). See
[docs/providers.md#subsonic-upstream](providers.md#subsonic-upstream).

### Yandex Music upstream

The `yandex` provider is installed offline from `/config/plugins.yaml` into
`./plugins` (mounted at `/plugins`, writable for the one-off
`plugins sync`, read-only for serving):

```yaml
# /config/plugins.yaml
plugins:
  - subshim-provider-yandex==0.6.3
```

Run the sync once:

```bash
docker compose -f docs/deployment-examples/docker-compose.yandex.yml run --rm plugins-sync
```

Then serve with `./plugins:/plugins:ro` and restart. Set
`SUBSHIM_YANDEX_OAUTH_TOKEN` (or the `*_FILE` secret mount) in `.env`.
See [docs/providers.md#yandex-music](providers.md#yandex-music) and
[docs/configuration.md#file-secrets](configuration.md#file-secrets).

## Reverse-proxy configs

| Proxy | File | TLS |
|---|---|---|
| Caddy | [`Caddyfile`](deployment-examples/Caddyfile) | automatic (ACME) |
| Nginx | [`nginx.conf`](deployment-examples/nginx.conf) | Let's Encrypt (certbot) |
| Traefik | [`traefik.yml`](deployment-examples/traefik.yml) + [`traefik-dynamic.yml`](deployment-examples/traefik-dynamic.yml) | automatic (ACME) |

All three terminate TLS in front of Subshim (`http://subshim:8080`) and
forward `/rest/*`, `/health` and `/metrics`.

### Streaming / range-request settings (all proxies)

Audio streaming (`/rest/stream`) and downloads (`/rest/download`) depend on
chunked/streamed responses reaching the client without the proxy buffering
the whole body, and on range headers (`Accept-Ranges`, `Content-Range`)
passing through so clients can seek within a track.

The example configs therefore:

- disable response buffering (`proxy_buffering off` in Nginx; Traefik and
  Caddy stream by default and add no buffering middleware),
- disable request-body buffering (`proxy_request_buffering off` in Nginx),
- keep `Connection: keep-alive` for long-lived streams,
- pass `X-Forwarded-For` / `X-Forwarded-Proto` / `X-Forwarded-Host` through,
- give reads/sends generous timeouts (300s) for long downloads,
- and do not set `maxBodyBytes` / `buffering` / any equivalent that would
  break streaming.

No core defaults are changed by any of these configs.

## Platform handling

- Container-side paths are Linux-style (`/config`, `/data`,
  `/cache/downloads`, `/cache/persisted`, `/plugins`, `/metrics`). `/data` is
  state to back up; `/cache` is safe to delete.
- On Windows, bind mounts use the host path syntax (`C:\…` or
  `\\?\C:\…`); container-side paths stay `/config`, `/data`, … and line
  endings in checked-in files are LF.
- Secrets come from `.env` or `*_FILE` secret mounts only — never from
  `config.yaml` (see `.env.example` and
  [docs/configuration.md#file-secrets](configuration.md#file-secrets)).

## Related

- [Getting started — Docker (production)](getting-started.md#with-docker-production)
- [FAQ — rate limiting at the edge](faq.md#is-there-rate-limiting)
- [Configuration reference](configuration.md)
- [Provider catalog](providers.md)
