# Security model

Subshim is a Subsonic-compatible music proxy: a FastAPI service that sits
between a music player (the client) and one or more upstream music servers
(the providers). This document lists the main threat surfaces, the
mitigations already present, and the remaining gaps. It is scoped to the
service itself and its configuration; provider packages are out of scope.

## Threat surfaces

### 1. Network exposure of the FastAPI service

The service listens on HTTP (no TLS by default) and exposes:

- `/health` and `/metrics` — no auth.
- `/rest/*` Subsonic API endpoints — authenticated via HTTP Basic auth, plaintext
  query params `u`/`p`, or Subsonic token auth (`u`+`t`+`s`).
- `/docs` (OpenAPI) — only when `server.debug` is true.

**Mitigations already present**

- No inbound ports besides the configured HTTP port; the Docker image runs as a
  non-root user (`appuser`, uid/gid 1000).
- `/docs` is disabled unless `server.debug` is explicitly enabled.
- `max_request_size` (100 MB default) caps request bodies; oversized requests
  are rejected with 413.
- CORS origins are empty by default and only configured origins are allowed.

**Gaps**

- Traffic to/from the service is plaintext HTTP by default. TLS termination
  (reverse proxy or `ssl`/`ssl_cert`/`ssl_key`) is the deployment's
  responsibility and is not enforced by the service.
- `/health` and `/metrics` are unauthenticated. `/metrics` exposes the
  `prometheus_client` default process/Python/GC metrics plus bounded Subshim
  application metrics (HTTP method/route template/status, provider ID and
  allowlisted operation/outcome, download result/reason/kind/bytes). Labels
  never contain raw request paths, query parameters, track/album/artist IDs,
  file paths, exception messages, secrets or token values. The route is
  enabled by default via `observability.metrics_enabled` (set it to `false`
  to disable the route and return 404).

### 2. Provider API tokens

Provider credentials (for example `SUBSHIM_YANDEX_OAUTH_TOKEN` or an upstream
`token`) authenticate Subshim against external music APIs. A leaked token lets
an attacker read or, for write-capable providers, modify the upstream library.

**Mitigations already present**

- Tokens enter the process only through environment variables
  (`SUBSHIM_*` / pydantic-settings `env_nested_delimiter="__"`) — never
  through `config.yaml`, which is documented as not secret-safe
  (`docs/configuration.md`).
- The YAML config is gitignored (`config.yaml`, `.env`, `.env.*` except the
  `.example` files).
- `upstream_credentials()` selects the upstream account, never the client's
  credentials, for relay auth.
- Secrets are redacted before logging in the relay router
  (`_redact` strips `u`/`p`/`t`/`s` query params and configured
  usernames/passwords/tokens from log lines).

**Gaps**

- Token rotation/revocation is not modeled; there is no token vault or
  short-lived credential exchange.
- Token auth (`t` = MD5(password+salt)) uses MD5 because the Subsonic scheme
  mandates it (flagged `noqa: S324`).

### 3. Config file secrets

Client and upstream passwords/tokens are the service's main secrets.

**Mitigations already present**

- All settings load through `pydantic-settings` with `env_prefix="SUBSHIM_"`.
  Secrets are read from `SUBSHIM_*` environment variables (flat fields) or the
  `__`-delimited nested equivalents; `.env` is the documented single location
  for secrets (see `.env.example`).
- `config.yaml` carries only placeholder values (`your_upstream_password`,
  `changeme`) and is explicitly documented as not secret-safe.
- Neither `config.yaml` nor `.env` is committed; `.gitignore` excludes
  `config.yaml`, `.env`, `.env.*` (except `.env.example`).
- The Docker image bakes only a default config with placeholder credentials
  and expects the real config/secrets to be mounted at `/config` or supplied
  via `SUBSHIM_*` env vars at runtime.
- `*_FILE` variables (documented in `docs/configuration.md`) let secrets be
  supplied through Docker secrets / any file mount instead of plain env vars:
  `SUBSHIM_UPSTREAM_PASS_FILE`, `SUBSHIM_CLIENT_PASS_FILE` and
  `SUBSHIM_YANDEX_OAUTH_TOKEN_FILE`. A `_FILE` value wins over its plain
  counterpart, and a missing, unreadable or empty file fails config load
  naming the variable and path, never the secret; all secret values are masked
  (`***`) in logs and config dumps.

**Gaps**

- `docker/config.default.yaml` contains placeholder credentials
  (`admin`/`changeme`) that are clearly marked as placeholders but still ship
  in the image.

### 4. Sidecar writes

The service writes to the data directory (`library.db`, `covers/`,
`downloads/`) and to sidecar files (lyrics embedding writes tags into audio
files). A compromised service could corrupt or exfiltrate these.

**Mitigations already present**

- SQLite is the only storage backend, accessed through the `TrackIndex` ABC
  (no raw SQL in business logic; WAL mode, `synchronous=NORMAL`,
  `busy_timeout=5000`).
- The cache sweep loop deletes expired tmp tracks after `cache_ttl` plus a
  fixed 5-minute sweep interval, bounding the deletion lag.
- Downloads go to a temp folder and move to the permanent folder only on
  favourite/rating (`storage_mode=cache`), so partial writes are not
  mistaken for complete tracks.

**Gaps**

- No integrity verification (signatures/hashes) of downloaded files beyond
  `content_hash` dedup.
- No sandboxing of provider code; providers run in-process.

## Secrets in logs and DB

No secret (upstream/client password, token, OAuth token) is written to logs
or to the SQLite database:

- Logs use structured JSON via `structlog`; the relay router redacts
  credential query params and configured credentials before logging
  (`_redact` in `api/routers/relay.py`).
- `auth.py` never logs the password, token, or salt.
- The SQLite schema (`docs/storage-schema.sql`) has no column for passwords,
  tokens, or OAuth secrets; it stores track/album/artist metadata and cache
  entries only.

## Rate limiting on auth

The service has an auth surface: every `/rest/*` Subsonic endpoint (except
`/ping` and `/getLicense`) requires authentication via HTTP Basic auth, plaintext
query params `u`/`p`, or Subsonic token auth (`u`+`t`+`s`), enforced by
`get_current_client` in `api/auth.py`. There is **no** in-service rate limiting
on these auth endpoints — no middleware, no per-IP or per-username request cap,
and no lockout after repeated failures. A brute-force or credential-stuffing
attack against `u`/`p` or token auth is therefore not throttled by the service
itself.

**Mitigation (documented, not implemented):** enforce rate limiting at the edge
— reverse proxy / ingress / CDN in front of the service (for example nginx
`limit_req`, cloud WAF, or the platform's ingress controller). The service does
not implement in-process rate limiting because AGENTS.md §10 forbids module-level
mutable / global state, and rate limiting is canonically an edge concern rather
than application logic. This is listed as an open gap below.

## Summary of gaps

| Surface | Gap |
|---|---|
| Network | No enforced TLS; `/health`/`/metrics` unauthenticated |
| Provider tokens | No rotation/revocation; MD5 mandated by Subsonic scheme |
| Config secrets | Placeholder credentials ship in the default Docker config |
| Sidecar writes | No file integrity verification; providers run in-process |
| Auth rate limiting | No in-service rate limiting on `/rest/*` auth endpoints; edge-level rate limiting recommended |
