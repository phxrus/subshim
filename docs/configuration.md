---
modified: 2027-01-01T12:00:00+05:00
---

# Subshim Configuration Reference
Configuration is loaded in priority order (later overrides earlier):
1. `config.yaml` (file)
2. Environment variables with the `SUBSHIM_` prefix
3. CLI flags (when launching via `subshim serve`)
Environment variables override `config.yaml` field by field, including nested
sections: for example `SUBSHIM_LOGGING__LEVEL=debug` overrides
`logging.level` from the file without touching the other `logging` fields.

For `subshim serve`, a missing or empty `--config` file is not fatal: `serve`
logs a warning naming the path and starts with the built-in defaults and any
`SUBSHIM_*` environment variables. It never creates the file. Other commands
that take `--config` (`library scan`, `library upgrade`, `library trash purge`,
`config validate`, `config dump`) still require an existing file and exit
with an error if it is missing.
Secrets come **only** from environment variables. `${VAR}` substitution
inside `config.yaml` is not performed: pydantic does not expand it and
reads the value literally. In YAML, write real values or nothing.

---
## Editor validation (JSON Schema)

`docs/config.schema.json` is a JSON Schema 2020-12 schema generated from the
actual config model (`src/subshim/core/config.py`) by the dev-only script
`scripts/generate_config_schema.py`. It covers every config key, including all
Stage A/B keys (for example `server.shutdown_timeout_seconds`, the B1/B2
`download.*` keys, B3 `negative_cache`, B5 `circuit_breaker`, B8
secrets/`*_FILE`-related fields, and B9 `observability.metrics_*` keys), and is
kept in sync by CI: the `check` job runs
`scripts/generate_config_schema.py --check` and fails when the schema has
drifted from the config model.

Enable inline validation in editors that support the yaml-language-server by
keeping the first line of `config.yaml.example`:

```yaml
# yaml-language-server: $schema=./docs/config.schema.json
```

Regenerate the schema after any config-model change:

    uv run python scripts/generate_config_schema.py

The schema is dev-tooling only: no runtime code validates config against it,
and `jsonschema` is a dev/test-only dependency, not a runtime dependency.

---
## Quick start via .env
A single upstream and a single client can be set up without YAML at all -
with flat environment variables:
```bash
SUBSHIM_UPSTREAM_URL=http://navidrome:4533
SUBSHIM_UPSTREAM_USER=me
SUBSHIM_UPSTREAM_PASS=secret
SUBSHIM_CLIENT_USER=player
SUBSHIM_CLIENT_PASS=secret
SUBSHIM_DATA_DIR=/data
```

From these, one `upstreams` entry (with `default: true`) and one `clients`  
entry are assembled. If the same lists are described in YAML, the flat  
variables update the first entry rather than creating a second one.

## Full config.yaml example

```yaml
# server - HTTP server settings
server:
  host: "0.0.0.0"           # bind interface
  port: 8080                # port
  ssl: false                # enable HTTPS (requires cert/key)
  ssl_cert: ""              # path to certificate (if ssl: true)
  ssl_key: ""               # path to key (if ssl: true)
  debug: false              # enable /docs (OpenAPI); errors are not made verbose
  cors_origins: []          # list of allowed CORS origins
  request_timeout: 30       # upstream request timeout (seconds)
  max_request_size: 104857600  # 100 MB max body size
  mode: "standalone"        # deployment mode: standalone (default) | gateway
  shutdown_timeout_seconds: 15.0  # graceful shutdown: max seconds to drain in-flight requests and teardown services (must be > 0)

# upstreams - music sources (providers)
upstreams:
  - name: "main"                    # unique upstream name
    type: "subsonic_upstream"       # entry point name; the alias "subsonic" also works
    url: "http://navidrome:4533"    # base URL
    username: "me"                  # username
    password: "secret"              # password
    default: true                   # used by default
    priority: 10                    # priority when multiple sources exist
    timeout: 15                     # request timeout for this upstream
    max_connections: 20             # max concurrent connections
    search_target: true             # participates in ADR-0034 aggregation (search/search2/search3, getArtists/getAlbumArtists, getIndexes, getAlbumList/getAlbumList2)
    verify: true                    # verify upstream TLS certificates (default true)
    ca_bundle: ""                   # optional custom CA bundle path (requires verify: true)

# clients - accounts for Subsonic clients
clients:
  - username: "player"
    password: "secret"
    # Optional:
    # max_bitrate: 320000        # bitrate limit for this client (bit/s)
    # allowed_upstreams: []      # empty = all upstreams

# auth - client authentication
auth:
  guest_mode: false               # true accepts missing/arbitrary credentials as guest; UNSAFE on public networks

# cache_dir - effective media cache directory. Defaults to /cache when it
# exists and is writable, otherwise to the effective data directory (1.5.x/1.6.0
# compatibility). Explicit cache_dir in YAML or SUBSHIM_CACHE_DIR wins.
# cache_dir: "/cache"

# storage - index and cache settings
storage:
  backend: "sqlite"               # sqlite
  sqlite_path: "/data/library.db" # path to DB file
  wal_mode: true                  # enable WAL (recommended)
  busy_timeout: 5000              # DB lock timeout (ms)
  synchronous: "NORMAL"           # FULL | NORMAL | OFF
  cover_cache_dir: "/data/covers" # cover cache directory
  cover_cache_max_size: 536870912 # max cover cache size (bytes, 512 MB)

# logging - logging settings (environment variables override these values)
logging:
  level: "info"                   # debug | info | warning | error | critical
  format: "console"               # console | json
  extra_fields:
    service: "subshim"
  suppress:
    - "httpx"
    - "httpcore"
    - "httpx2"
    - "httpcore2"
  # Optional persistent JSONL access log (ADR-0037); opt-in, independent of logging.access.
  # access_log:
  #   enabled: false
  #   dir: ""                    # empty = {effective data dir}/logs/access
  #   retention_days: 14

# observability - monitoring and metrics
observability:
  health_check_interval: 30       # upstream health check interval (seconds)
  metrics_enabled: true           # enable GET /metrics (default runtime + Subshim application metrics; see Observability and metrics)
  metrics_path: "/metrics"        # metrics endpoint path

# circuit_breaker - per-upstream circuit breaker (ADR-0029)
circuit_breaker:
  enabled: true                   # enable per-upstream circuit breaker; false bypasses all breaker checks
  failure_threshold: 5            # consecutive upstream failures before the breaker opens (must be >= 1)
  cooldown_seconds: 30.0          # seconds the breaker stays open before allowing a probe (must be > 0)

# path_templates - path templates for downloaded files
path_templates:
  default: "{artist}/{album}/{track:02d} - {title}"

# tagging - write tags into downloaded audio files (mutagen)
tagging:
  enabled: true                   # write tags after download
  embed_cover: true               # embed cover (if provider supplies it)
  embed_lyrics: false             # embed LRCLIB lyrics in the lyrics tag
  cover_max_size: 1048576         # max cover size (bytes, 1 MiB); larger covers are skipped
  write_cover_sidecar: false      # write album cover.jpg/cover.png next to saved audio

# lyrics - LRCLIB client settings
lyrics:
  base_url: "https://lrclib.net/api"  # LRCLIB API base URL
  timeout_seconds: 3.0            # request timeout in seconds (must be > 0)
  user_agent: ""                  # empty = Subshim/<version>

# negative_cache - generic negative-TTL cache (B3)
negative_cache:
  ttl_seconds: 300.0              # how long a negative result is remembered; 0 disables
  max_entries: 1024               # maximum number of cached negative results; must be >= 1

# download - background track download during streaming
download:
  enabled: false                   # true - on stream miss, cache the track in background
  concurrent_downloads: 3
  chunk_size: 8192
  # Defaults resolve to {cache_dir}/downloads and {cache_dir}/persisted.
  # Explicit values (YAML or env) override these defaults.
  # downloads_dir: "/cache/downloads"
  # persisted_dir: "/cache/persisted"
  min_free_bytes: 0                # refuse new downloads when free space is below this (0 = disabled)
  max_total_bytes: 0               # delete oldest cached downloads above this total size (0 = disabled)
```

---
## Storage mode

`storage_mode` determines what happens to a downloaded file.

|Mode|Behavior|
|---|---|
|`cache` (default)|file is downloaded to a temp folder; when rated `>= promote_min_rating` (`setRating`) or starred (`star`), it is moved to the persistent folder; otherwise it is deleted after `cache_ttl` minutes|
|`persist`|a fully downloaded file is immediately moved to the persistent folder and never deleted|
```yaml
storage_mode: "cache"
cache_ttl: 3600   # minutes
promote_min_rating: 5   # 0–5: rating threshold for promotion to the persistent folder
```

`stream` and `download` first try to serve a file from cache (`download.persisted_dir`  
first, then `download.downloads_dir`); both are resolved relative to the
effective `cache_dir` (`/cache` when it exists and is writable, else the
effective data directory). If the SQLite index records a local file that is
missing on disk (for example after deleting `/cache`), the stream request
returns HTTP 404 with Subsonic error code 70 (`Local file not found`); when
`download.enabled: true`, a background re-download is scheduled so the next
request is served from the restored file. If no cache entry exists, the client
gets the stream directly from the provider; and when `download.enabled: true`,
the service also downloads the track in parallel into `download.downloads_dir`
and records it in the SQLite index (`state="tmp"`). The first request therefore
does not wait for the full download; the next request for the same track is
served from the file. Duplicate downloads of the same track are not started.
`setRating` with rating `>= promote_min_rating` and `star` trigger promotion: a
cached track is moved from `download.downloads_dir` to `download.persisted_dir`.
`unstar` and a rating decrease do not demote: a persisted track stays in
`download.persisted_dir`. In `persist` mode, the record is marked `persisted`
immediately. In `cache` mode, a background cleanup runs every 5 minutes:  
tmp-tracks older than `cache_ttl` minutes are removed from disk and from the  
SQLite index; records with state `persisted` are left untouched. With  
`cache_ttl: 0`, cleanup is disabled (behavior is the same as `persist`: files  
remain). On service shutdown, unfinished background downloads are cancelled.

After each TTL sweep removes expired tmp files, now-empty album/artist
directories under `download.downloads_dir` are also removed, deepest first.
Only truly empty directories are removed: any remaining entry (including hidden
files) keeps the directory, and files are never deleted by this cleanup.
`download.downloads_dir` itself and `download.persisted_dir` are never removed;
symlinked directories are left untouched and never traversed. Directories that
become non-empty concurrently or disappear on their own are left as-is, and
other errors (such as permission denied) are logged and ignored so the sweep
still succeeds.

`storage_mode` only governs files produced by the download feature. With
`download.enabled: false` (the default), `/rest/stream` proxies directly from
the provider and neither `download.downloads_dir` nor `download.persisted_dir`
is read or created, so `cache` mode works without any download directory.
Actual caching/promotion requires `download.enabled: true` and both directories:
downloads are staged in `download.downloads_dir` and promoted tracks move to
`download.persisted_dir`. Both directories are created on demand (download and
promotion) and by startup preflight. Effective directories resolve as:

1. explicit YAML/env `cache_dir` / `SUBSHIM_CACHE_DIR` wins;
2. otherwise `/cache` when it exists and is writable;
3. otherwise the effective `data_dir` (for example `/data`), preserving
   1.5.x/1.6.0 compatibility for deployments with only `SUBSHIM_DATA_DIR=/data`.

`download.downloads_dir` defaults to `{cache_dir}/downloads` and
`download.persisted_dir` defaults to `{cache_dir}/persisted` (renamed from the
old default `downloads-persisted`). Explicit `download.downloads_dir` /
`download.persisted_dir` values in YAML or env
(`SUBSHIM_DOWNLOAD__DOWNLOADS_DIR` / `SUBSHIM_DOWNLOAD__PERSISTED_DIR`) override
the cache_dir defaults. In the Docker image the baked default config
(`docker/config.default.yaml`) sets `downloads_dir: /cache/downloads` and
`persisted_dir: /cache/persisted`; explicit YAML or `SUBSHIM_DOWNLOAD__*`
values apply directly. `tracks.local_path` in SQLite stays relative to
`downloads_dir` / `persisted_dir` (never absolute, never joined with `data_dir`).
If a background download cannot create its directory, the failure is logged as
`background_download_failed` and streaming still serves the provider bytes.

**Limits and semantics (Docker volume layout):**
- The sweeper deletes `state=tmp` files only (tracks still cached, not promoted);
  persisted files are **never touched** and grow unbounded — back up
  `/cache/persisted` if you want to keep promoted media; `/cache/downloads` is
  disposable and, when `download.max_total_bytes` is set, additionally capped
  by the LRU size quota (otherwise it is bounded only by host quota). `/data`
  holds state and must be backed up; `/cache` is safe to delete.
- `cache_ttl` is in minutes; `0` disables the sweeper entirely.
- Promotion happens on `setRating` when rating `>= promote_min_rating` or on
  `star`, and only for already-cached tracks — starring an uncached track does
  **not** download it, and an already-persisted track is left untouched. There
  is no demotion on unstar or on a rating drop to `0`.
- `storage_mode=cache`: staged in `downloads_dir`, promoted to `persisted_dir`,
  tmp files swept after `cache_ttl`. `storage_mode=persist`: a fully downloaded
  file is moved straight to the persistent folder and never deleted.

### Migration note — 1.5.0 downloads moved from `/cache/*` to `/data/*`

The pre-1.5.0 image stored downloads under `/cache/downloads` (temp cache,
swept by TTL) and `/cache/persisted` (promoted tracks, never swept). The 1.5.0
image uses `/data/downloads` and `/data/downloads-persisted` under
`SUBSHIM_DATA_DIR=/data`; the baked image `ENV` values
`SUBSHIM_DOWNLOAD__DOWNLOADS_DIR=/cache/downloads` and
`SUBSHIM_DOWNLOAD__PERSISTED_DIR=/cache/persisted` are gone. Existing
deployments that mounted data at `/cache/*` must remap those mounts
(`./downloads` to `/data/downloads`, `./persisted` to
`/data/downloads-persisted`) or set `SUBSHIM_DOWNLOAD__DOWNLOADS_DIR` /
`SUBSHIM_DOWNLOAD__PERSISTED_DIR` explicitly; files still under `/cache/*`
(including those referenced by SQLite `local_path`) will not be found at the
new paths until moved or remapped — moving the files alone does **not** rewrite
the SQLite `tracks.local_path` index, so re-scan after moving.

To keep using old paths, set `SUBSHIM_DOWNLOAD__DOWNLOADS_DIR` /
`SUBSHIM_DOWNLOAD__PERSISTED_DIR` to the old locations. Before removing old
host data, copy any persisted files you want to keep — persisted files are
never swept and grow unbounded.

### Migration note — 1.6 state/cache split

1.6 restores the state/cache split: `/data` holds state only (`library.db*`
and covers), while `/cache` holds media (`/cache/downloads` and
`/cache/persisted`; the persisted default was renamed from
`/data/downloads-persisted`). `/cache` is used automatically when it exists
and is writable; otherwise media falls back under the effective data directory,
so `SUBSHIM_DATA_DIR=/data` alone continues to work. Mount
`./cache/downloads:/cache/downloads` and
`./cache/persisted:/cache/persisted` (or set `SUBSHIM_DOWNLOAD__*` explicitly
to keep old locations). Moving files alone does not rewrite SQLite
`tracks.local_path`; re-scan after moving. Back up `/data`; deleting `/cache`
keeps metadata and missing files are returned as HTTP 404 code 70 and
re-downloaded in the background when downloads are enabled.

---

## Download free-space guard (`download.min_free_bytes`)

`download.min_free_bytes` refuses a **new** download when the filesystem that
would hold the target file in `download.downloads_dir` has less free space
than the configured threshold.

|Field|Type|Default|What it does|
|---|---|---|---|
|`download.min_free_bytes`|int (bytes)|`0`|minimum free bytes required before a new download starts; `0` disables the check and keeps the previous behavior|

```yaml
download:
  min_free_bytes: 2147483648   # 2 GiB; 0 = disabled (default)
```

With a nonzero threshold, the free space of the target filesystem is checked
before any `.part` file is created (using the nearest existing ancestor when
`download.downloads_dir` does not exist yet). If free space is below the
threshold, the download is refused before `.part`/`.tagging`/final files are
written, a structured `download_insufficient_space` warning is logged with
`target`, `available_bytes`, and `required_bytes`, and no index entry is
created. The stream request still succeeds through the provider proxy/fallback
path; refusal is never surfaced as HTTP 500. Equality (`available ==
min_free_bytes`) allows the download to proceed.

**Migration note:** the default `0` leaves downloads unchanged. Setting a
nonzero value is opt-in and changes behavior only by refusing new downloads
that would start with less free space than the threshold; existing cached or
promoted files are untouched.

If the disk-usage query itself fails (`OSError`), the failure is logged as
`download_disk_usage_failed` (with `target` and `error`) and the download
proceeds (fail-open) so a stat error never crashes the server or turns into an
HTTP 500.

---

## Orphan temp-file sweep (`download.orphan_max_age_seconds`)

`download.orphan_max_age_seconds` sweeps stale ``.part``/``.tagging`` temp
files from `download.downloads_dir`. Every 5 minutes the sweep scans
`downloads_dir` (recursively, never following symlinks) and deletes regular
files whose extension matches ``.part`` or ``.tagging`` and whose mtime age is
at least `orphan_max_age_seconds` seconds. A temp path belonging to an active
(in-flight) download is never deleted, even if old; missing files and unlink
failures are logged and never crash the sweep or the server.

|Field|Type|Default|What it does|
|---|---|---|---|
|`download.orphan_max_age_seconds`|int (seconds)|`86400`|delete ``.part``/``.tagging`` temp files older than this many seconds; `0` disables the sweep entirely|

```yaml
download:
  orphan_max_age_seconds: 86400   # 24 h; 0 = disabled (default)
```

Temp files are created by A1 download staging (``.part`` while streaming, then
``.tagging`` during tagging, then atomically moved into place). A crash or
network failure can leave them behind; the sweep bounds how long they can linger.
Only files under `download.downloads_dir` are ever considered — never
`download.persisted_dir`, never outside `downloads_dir`, never other extensions,
never directories, never symlinks.

Structured events: `download_orphan_swept` (path, age_seconds) on removal and
`download_orphan_sweep_failed` (path, error) on unlink failure. Cadence is fixed
at 5 minutes (no second config key); set `orphan_max_age_seconds` to `0` to opt
out.

---

## Download size quota (`download.max_total_bytes`)

`download.max_total_bytes` caps the total size of regular files stored under
`download.downloads_dir`. After a download file is saved and indexed, if the
total bytes in `downloads_dir` exceed the configured limit, the oldest regular
files by mtime (LRU, oldest first) are deleted until the total is at most the
limit or no eligible files remain.

|Field|Type|Default|What it does|
|---|---|---|---|
|`download.max_total_bytes`|int (bytes)|`0`|maximum total bytes kept in `download.downloads_dir`; `0` disables the quota entirely (no scan, no deletion)|

```yaml
download:
  max_total_bytes: 10737418240   # 10 GiB; 0 = disabled (default)
```

The environment variable is `SUBSHIM_DOWNLOAD__MAX_TOTAL_BYTES`; it must be an
integer not less than zero (negative, float and boolean values fail config
validation). With the default `0`, no quota scan or deletion runs and download
behavior is unchanged.

The quota considers only regular files under `download.downloads_dir`,
recursively, and never follows or deletes symlinks or directories; symlinked
entries and non-regular files are skipped. `download.persisted_dir` and paths
outside `downloads_dir` are never touched or counted. The file just written by
the active download and temp files belonging to other in-flight downloads are
protected: they are never deleted by quota cleanup, and the request that
triggered cleanup still succeeds. Quota enforcement runs independently of both
`download.min_free_bytes` and the TTL sweep: the free-space guard keeps refusing
new downloads below its threshold, and TTL cleanup keeps removing expired tmp
tracks according to `cache_ttl` as before. After quota deletions, now-empty
directories under `downloads_dir` are pruned with the same bottom-up rules as
the TTL sweep (`download_dir_removed`).

Files are removed oldest-mtime first, and deletion stops as soon as the total is
at or below the limit (an exact boundary fits without deletion). Missing files
and deletion errors (permission denied, locked file, directory gone) are logged
and skipped so they never fail the active download; if some files cannot be
deleted the total may remain above the limit and cleanup retries on the next
download. Structured events: `download_quota_enforced` (summary with
`freed_bytes`, `removed_files`, `removed_dirs`, `total_bytes_before`,
`total_bytes_after`, `max_total_bytes`) and `download_quota_file_removed`
(path, size_bytes) on removal; `download_quota_remove_failed` and
`download_quota_scan_failed` (path, error) for errors, and
`download_quota_failed` if the quota pass itself fails unexpectedly.

---

## Logging

The `logging` section configures both `structlog` events and stdlib loggers in
the `subshim.*` namespace (provider discovery, provider loading, the Subsonic
upstream client):

|Field|Type|Default|What it does|
|---|---|---|---|
|`logging.level`|str|`info`|minimum level: `debug`, `info`, `warning`, `error`, or `critical` (exactly five); case-insensitive|
|`logging.format`|str|`console`|`console` (default): one human-readable colored line per event; `json`: one JSON object per line on stdout|
|`logging.extra_fields`|object|`{"service": "subshim"}`|fields added to every log line; event fields win on a name collision|
|`logging.suppress`|list|`["httpx", "httpcore", "httpx2", "httpcore2"]`|logger names (and their children) dropped from output at every level; the `httpx2`/`httpcore2` names cover the HTTP stack used by the optional MCP SDK and Starlette test client|
|`logging.component_levels`|object|`{}`|per-component minimum level overrides, e.g. `{"relay": "debug"}`; keys are component names (last logger segment), values are any valid `logging.level`; case-insensitive. Env alias: `LOG_LEVEL_<COMPONENT>=debug`|
|`logging.upstream_interval`|int|`60`|seconds between `upstream still down` WARN repeats while an upstream stays down; `0` disables still-down periodic logging (R5). First failure (`upstream unreachable`) and recovery (`upstream recovered`) are logged once per state change; JSON `state_event` keeps `upstream_unreachable`/`upstream_still_down`/`upstream_recovered`|
|`logging.access`|bool|`true`|when `true`, emits one INFO access line per HTTP request (`method`, `path` with masked query params, `status`, `dur` ms); when `false`, no per-request access lines are emitted (errors still logged via error handlers)|
|`logging.access_log.enabled`|bool|`false`|when `true`, enables the persistent JSONL access log (ADR-0037); independent of `logging.access` and `logging.level`; `false` creates no directory, file, queue or writer|
|`logging.access_log.dir`|str|`""`|directory for daily `requests-YYYY-MM-DD.jsonl` files; empty = `{effective data dir}/logs/access` (for example `/data/logs/access`); relative paths resolve against the process working directory; absolute paths are used as-is|
|`logging.access_log.retention_days`|int|`14`|UTC days of daily access log files to keep including today (`>= 1`); older matching files are deleted at startup and on each UTC day rollover|

All logs go to stdout, except the MCP stdio server (`subshim mcp serve`),
which writes them to stderr so stdout stays reserved for JSON-RPC. JSON lines
contain at least `timestamp`, `level`, `event` and `logger`, plus
`extra_fields` and the event's own fields.
Invalid `logging.level` or `logging.format` values fail startup with a
`ValidationError` naming the field.

### Enabling DEBUG

Environment variables win over `config.yaml`, including the
`logging.level: info` baked into the Docker image's default config. Enable
debug output with:

```bash
SUBSHIM_LOGGING__LEVEL=debug
```

In Docker:

```bash
docker run -e SUBSHIM_LOGGING__LEVEL=debug ... subshim
```

or in `docker-compose.yml` under `environment:`:

```yaml
SUBSHIM_LOGGING__LEVEL: debug
```

`LOG_FORMAT=json` switches to the JSON renderer (the default is `console`).
The short container env names `LOG_LEVEL`, `LOG_FORMAT`, `LOG_ACCESS` and
`LOG_LEVEL_<COMPONENT>` (for example `LOG_LEVEL_RELAY=debug`) are honored as
aliases as well; an explicit `SUBSHIM_LOGGING__*` variable wins when both are
set. Nested values are supplied as JSON, for example
`SUBSHIM_LOGGING__EXTRA_FIELDS={"service":"subshim","env":"prod"}` or
`SUBSHIM_LOGGING__SUPPRESS=["httpx","httpcore","httpx2","httpcore2"]`.

### Console format (`logging.format: console`)

With `format: console`, each event renders as one plain human line:

```
2026-12-23 09:37:46.312 WARN relay upstream request failed  dur=7.7ms error="Name or service not known" method=GET path=/rest/getPlayQueue.view provider=main
```

Layout is `<timestamp> <LEVEL> <component> <message>  <key=value ...>`:

* `<timestamp>` is local time ISO-8601 with milliseconds (`YYYY-MM-DD HH:MM:SS.mmm`).
* `<LEVEL>` is a 4-char padded name: `DBG`, `INFO`, `WARN`, `ERR`, `CRIT`.
* `<component>` is the last logger segment (`relay`, `deps`, `library`).
* `<message>` is a short human phrase.
* `key=value` fields follow, sorted by name; values containing spaces, `=`,
  `&` or quotes are double-quoted. Durations render as `dur=7.7ms`.
* URLs are `scheme://host/path` with userinfo/credential params masked; the
  query is dropped entirely (the full query is never logged in console lines;
  JSON keeps the masked full URL).
* ANSI color codes are always emitted, including non-TTY `docker logs` /
  Portainer / filters; they are disabled only when `NO_COLOR` is set.

Errors and upstream failures follow the same line rules:

* One failure produces one line, logged by the layer that handled it (the
  relay WARN; inner layers do not repeat it) and a client 503 gets its own
  access INFO line instead of a WARN.
* A traceback follows its `ERROR` line as raw lines (no `key=value` wrapper,
  timestamp/level only on the first line); in JSON the exception stays
  embedded in the single JSON object for that line.
* Upstream reachability is tracked per `(provider, upstream)`: the first
  failure logs `WARN ... upstream unreachable  host=navidrome:4533 provider=main suppressing_repeats=1`,
  repeats are suppressed, while down a periodic `WARN ... upstream still down`
  is emitted at most every `logging.upstream_interval` seconds, and recovery
  logs `INFO ... upstream recovered  after=45s failed=18 failures=19`.
  Console labels: `failed=` is the suppressed-repeat count (`suppressed_repeats`
  in JSON), `failures=` is the total failed-observation count (`failed` in
  JSON) and `after=` is downtime in seconds (`down_s` in JSON). JSON field
  names and `state_event` values (`upstream_unreachable`,
  `upstream_still_down`, `upstream_recovered`) are unchanged.

JSON lines contain at least `timestamp`, `level`, `event` and `logger`, plus
`extra_fields` and the event's own fields.

### Startup banner

On startup the server logs one INFO block, one line per parameter, each with
timestamp and level: `version`, `commit`, `config` (config path), `level`
(effective `LOG_LEVEL`), `format` (effective `LOG_FORMAT`), `listen`
(`host:port`), `provider` entries (`<name> <version> loaded|disabled`),
`enricher` entries (or `enricher none`) and `ready` (`<seconds>s`). A missing
config, a failed provider/enricher plugin or an unknown upstream type is
emitted as a WARN `startup_problem` line inside the same block before `ready`,
with a one-phrase reason. The banner never contains secrets.

`commit` is the short git commit: `SUBSHIM_COMMIT` when set (baked into the
image by the build argument of the same name; the release-image workflow
passes the git sha), then the checked-out git repository for source runs, else
`unknown`.

The full effective config is logged separately as a DEBUG-only `startup_config`
event (never part of the banner): secret dict keys (`password`, `token`) are
masked as `***` and configured secret values are scrubbed from the text.

### Third-party loggers and access log

Records from `uvicorn`, `uvicorn.access`, `httpx`, `httpx2`, `aiohttp` and
`sqlalchemy` go through the same renderer and effective `logging.level` as
Subshim events (and the `logging.suppress` / `logging.component_levels`
filters). uvicorn runs with `log_config=None, access_log=False`, so its
default `INFO: 127.0.0.1` access lines never appear.

The app logs one INFO `access` line per HTTP request in the console format:
`method`, `path` (query params masked), `status` and `dur` (ms, one decimal),
including requests rejected with 503 during shutdown. Set
`logging.access: false` (or `LOG_ACCESS=0`) to disable access lines.

At `debug` level the server logs what it is doing: each incoming `/rest`
request (HTTP method, Subsonic method, auth ok/fail, status, duration),
provider resolution/selection, every upstream HTTP call (method, sanitized URL,
status, `duration_ms`, bytes), stream start/end (track id, optional `Range`,
status, bytes), cache hit/miss on read, and error codes returned to clients.
Per-provider profiling events add a `duration_ms` breakdown: `search_all_completed`
carries the total `duration_ms` plus a `providers` map whose entries report
per-provider `duration_ms` and `results` (failed providers still report timing
with `results: 0`), and is logged before an all-failed error is raised. Both
`get_track_completed` and `stream_open_completed` emit `provider`,
`external_id` and `duration_ms` at debug level, including on failures;
`get_track_completed` also emits `found` and is logged once per attempted
provider (including probe misses). Successful downloads log `download_profile`
with the total `duration_ms` and a `breakdown` map covering `path_template`,
`tagger` and `storage`. Nested maps are preserved in `json` log format and
rendered as text in `console` format.
Expected upstream errors are logged at warning/info without a traceback.
Successful requests and upstream calls are debug-only, so `info` keeps normal
operation quiet.

### Persistent access log (`logging.access_log`)

`logging.access_log` is an opt-in durable access trail (ADR-0037), independent
of the stdout `logging.access` line and of Prometheus metrics. When
`enabled: true`, every HTTP request handled by the app (including `/health`,
`/metrics`, `/docs`, unknown paths, error responses and shutdown `503`
rejections; excluding WebSocket and lifespan events) appends one JSON object
line to a daily UTC file `requests-YYYY-MM-DD.jsonl` directly inside
`logging.access_log.dir`:

```yaml
logging:
  access_log:
    enabled: true
    dir: ""          # empty = {effective data dir}/logs/access
    retention_days: 14
```

With an empty `dir`, the directory resolves to `{effective data dir}/logs/access`
(for example `/data/logs/access` on Linux, or the Windows data directory
under `%LOCALAPPDATA%/Subshim`). A non-empty relative path is resolved against
the process working directory; an absolute path is used as-is. The directory
is created only when `enabled: true`, with parents as needed. The access-log
directory is not part of startup directory preflight: an unwritable or
uncreatable directory logs a warning and does not fail startup or requests.
`logging.access_log.retention_days` must be an integer `>= 1`; disable the
feature with `enabled: false` rather than `retention_days: 0`.

Each JSONL record has exactly these fields (no BOM, no header line, one
object terminated by `\n`, UTF-8):

| Field | Type | Value |
|---|---|---|
| `timestamp` | string | Request completion time in UTC, `YYYY-MM-DDTHH:MM:SS.mmmZ`; also selects the file's UTC date |
| `client` | string | Direct peer IP without port (never `X-Forwarded-For`); `""` when unavailable |
| `method` | string | HTTP method as received |
| `path` | string | Request path only (no query string), sanitized |
| `params` | object | Decoded query parameters; values sanitized strings, repeated names become arrays of strings, `{}` when absent |
| `status` | int | HTTP status sent to the client (`500` if an exception escapes before a response starts, `503` for shutdown rejections) |
| `duration_ms` | number | Non-negative request duration in milliseconds (fractional allowed) |
| `response_size` | int | Non-negative response body bytes actually sent (counted from `http.response.body` chunks; `0` when none) |
| `user_agent` | string | `User-Agent` header or `""`, sanitized |

Example:

```json
{"timestamp":"2026-12-31T12:34:56.789Z","client":"192.0.2.10","method":"GET","path":"/rest/search3","params":{"u":"***","t":"***","s":"***","c":"my-client","v":"1.16.1","f":"json","query":"radiohead"},"status":200,"duration_ms":42.3,"response_size":18432,"user_agent":"MyClient/1.0"}
```

Files are opened lazily on the first record for a UTC day in append mode, so a
same-day restart appends; when the UTC date changes the writer switches to the
new day's file without a restart. Records are flushed as complete
newline-terminated lines. Retention keeps today and the previous
`retention_days - 1` UTC dates (at most `retention_days` files), deleting
regular files directly in the directory whose names exactly match
`requests-YYYY-MM-DD.jsonl` with a valid older date where
`(today_utc - file_date).days >= retention_days`. Cleanup runs at startup and
on each UTC day rollover; it never recurses or follows symlinks and leaves
unrelated, malformed, future-dated and symlinked entries untouched. Cleanup
errors are logged and do not fail requests or prevent logging.

Sanitization is applied to every string before JSON encoding. Query parameter
names match case-insensitively with `-`/`_` normalized: `p`, `t`, `s`,
`password`, `token` and the existing logging scrubber credential keys and
markers have their values replaced with `***`. The parameter names themselves
are preserved, and non-credential values such as `c`, `v`, `f`, `id`, `query`,
`albumId`, `artistId`, `limit` and `offset` remain visible. URL userinfo
(`scheme://user:pass@host` -> `scheme://***@host`) and configured secret values
(client/upstream passwords, tokens and usernames from settings/environment)
are scrubbed from any logged string. Only `User-Agent` is recorded from
request headers; `Authorization`, `Proxy-Authorization`, `Cookie` and
`Set-Cookie` headers, request bodies and response bodies are never logged.
The files contain privacy-sensitive metadata (IPs, paths, search terms, user
agents): restrict access to the log directory and do not serve or share it.

With `enabled: true`, the request path only enqueues the completed record to a
bounded in-process queue; a dedicated background writer performs the appends
off the event loop. Queue-full and write/open errors log warnings at a
bounded rate and may drop records, but never change the request's status or
body. `enabled: false` creates no directory, file, queue or writer task.

---

## Observability and metrics

Logs go to stdout in `console` (default) or `json` format. The `logging`
section above controls their level, format and fields; at `debug` they cover
incoming `/rest/*` requests, provider selection, upstream HTTP calls, stream
lifecycle, cache hit/miss events, and per-provider duration profiling
(`search_all`, `get_track`, stream opens and the download breakdown).
`GET /health` returns the service status and installed version.

### Application metrics

`observability.metrics_enabled` (default `true`) registers
`GET <observability.metrics_path>` (default `/metrics`), which serves the
default `prometheus_client` Python/process/GC collectors together with the
bounded Subshim application families from ADR-0030. Subshim owns an explicit
`CollectorRegistry` (isolated per app/test) and a single metrics facade;
instrumentation is exception-safe and never changes request or download
behaviour. When `metrics_enabled` is `false` the facade is a no-op and the
configured metrics path returns HTTP 404.

| Family | Type | Labels | Meaning |
|---|---|---|---|
| `subshim_http_requests_total` | counter | `method`, `route`, `status` | HTTP responses by method, matched route template and status code. |
| `subshim_http_request_duration_seconds` | histogram | `method`, `route` | HTTP request duration in seconds; the metrics endpoint itself is excluded. |
| `subshim_provider_requests_total` | counter | `provider`, `operation`, `outcome` | Upstream provider calls by registered provider ID, allowlisted operation and outcome. |
| `subshim_provider_request_duration_seconds` | histogram | `provider`, `operation` | Upstream provider call duration in seconds. |
| `subshim_downloads_total` | counter | `result` | Terminal download outcomes. |
| `subshim_download_failures_total` | counter | `reason` | Download failures by bounded reason. |
| `subshim_downloaded_bytes_total` | counter | `result` | Actual chunk bytes downloaded for terminal outcomes that received data. |
| `subshim_downloads_active` | gauge | — | Downloads currently in progress. |
| `subshim_downloads_swept_total` | counter | `kind` | Orphan temp files successfully swept by kind (`.part`, `.tagging`). |
| `subshim_circuit_breaker_transitions_total` | counter | `provider`, `upstream_host`, `from`, `to` | Circuit breaker state transitions (actual transitions only). |
| `subshim_circuit_breaker_state` | gauge | `provider`, `upstream_host` | Current breaker state: 0=closed, 1=open, 2=half_open. |
| `subshim_singleflight_coalesced_total` | counter | `operation` | Singleflight follower calls coalesced onto an in-flight leader. |
| `subshim_cache_hits_total` | counter | `cache`, `operation` | Negative cache hits by bounded cache kind and operation. |
| `subshim_cache_misses_total` | counter | `cache`, `operation` | Negative cache misses by bounded cache kind and operation. |
| `subshim_negative_cache_entries` | gauge | — | Current entries in the bounded negative TTL cache. |
| `subshim_plugins_loaded` | gauge | `group`, `state` | Discovered plugins currently loaded by group (`provider`/`enricher`) and state (`loaded`/`failed`/`skipped`). |
| `subshim_plugin_load_total` | counter | `group`, `state` | Plugin load outcomes by group and load state. |
| `subshim_upstream_state` | gauge | `provider`, `upstream_host` | Upstream availability derived from breaker state: 1=available, 0=unavailable. |

Label values are closed/bounded:

- `route` is the FastAPI route template (for example `/rest/{endpoint}` or
  `/items/{item_id}`); unmatched requests use `unmatched`. Raw paths, query
  strings and path parameters are never labels.
- `method` is an uppercase HTTP method or `OTHER`; `status` is a 3-digit code
  in 100-599 or `other`.
- `provider` is the registered provider ID or `unknown`; `operation` is a
  bounded allowlist value (metadata reads plus star/unstar/rating/playlist,
  cover, scrobble and stream operations) or `other`.
- Provider `outcome`: `success`, `error`, `timeout`, `circuit_open`,
  `cancelled`.
- Download `result`: `promoted`, `failed`, `refused_space`,
  `validation_failed`, `cancelled`.
- Download failure `reason`: `insufficient_space`, `validation_empty`,
  `validation_content_length_mismatch`, `cancelled`, `circuit_open`, `timeout`,
  `upstream_error`, `io`, `other`.
- Sweep `kind`: `.part`, `.tagging`.
- Circuit breaker `from`/`to` states: `closed`, `open`, `half_open`; unknown
  values map to `unknown`.
- `cache` is `negative`; `cache` operation is a bounded metadata-read allowlist
  value or `other`.
- Plugin `group`: `provider` or `enricher`; plugin `state`: `loaded`, `failed`
  or `skipped`; unknown values map to `unknown`.

`subshim_downloads_total` and `subshim_downloaded_bytes_total` use the same
closed result enum; bytes increment only when more than zero chunks were
received (including a validation-failed attempt), and a local cache hit is not
counted as a download. `subshim_download_failures_total` increments exactly
once for every non-promoted terminal attempt (`failed`, `refused_space`,
`validation_failed`, `cancelled`) using the matching bounded reason, so the
sum of failure reasons equals `downloads_total - promoted`. The active gauge
increments when a download attempt starts and decrements in its terminal path,
including cancellation and exceptions.

Histogram buckets are part of the exposition contract:
HTTP `0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30` seconds;
provider `0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60` seconds.
Labels never carry secrets, tokens, file paths, track/album/artist IDs,
exception messages or raw request URLs. All Subshim families are bounded,
process-local (single-process only; no `prometheus_client` multiprocess mode
and no additional dependency), and metrics failures are logged at debug and
never change behavior.

---


## Lyrics (`getLyricsBySongId` / legacy `getLyrics`)

Lyrics come from [LRCLIB](https://lrclib.net) and `.lrc` sidecars natively:
Subshim queries LRCLIB directly instead of relaying the request to an
upstream, and legacy `getLyrics` checks a matching library track's `.lrc`
sidecar before LRCLIB.

- `getLyricsBySongId` (native, LRCLIB-backed): returns OpenSubsonic
  `lyricsList.structuredLyrics` for a track id. Synced lyrics are returned with
  millisecond start stamps; unsynced (`plainLyrics`) lines are returned without
  stamps. When LRCLIB has nothing for the track or is unreachable, the response
  is an empty `lyricsList` with HTTP 200.
- `getLyrics` (legacy): served natively, not relayed to an upstream. Looks up
  a matching library track's `.lrc` sidecar first, then LRCLIB `/get` with
  `artist`/`title`. On a hit, `lyrics.value` carries the plain lyrics text
  (line values joined with `\n`, no timestamps) and `lyrics.artist` /
  `lyrics.title` come from track metadata (matched library track or request
  parameters, never the first lyric line). JSON returns
  `{"lyrics":{"artist":"...","title":"...","value":"..."}}`; XML returns
  `<lyrics artist="..." title="...">value</lyrics>` with escaped text and
  attributes. On a miss it returns HTTP 200 with a success envelope and an
  empty-value lyrics object: `{"artist":"","title":"","value":""}` in JSON
  and `<lyrics artist="" title=""></lyrics>` in XML.

### Configuration

The LRCLIB client is configured under `lyrics`:

|Field|Type|Default|What it does|
|---|---|---|---|
|`lyrics.base_url`|str|`https://lrclib.net/api`|base URL of the LRCLIB API|
|`lyrics.timeout_seconds`|float|`3.0`|request timeout in seconds; must be greater than `0`|
|`lyrics.user_agent`|str|`""`|`User-Agent` header; an empty value resolves to `Subshim/<installed package version>`|

The `lyrics.miss_cache_*` fields are deprecated in favour of
`negative_cache.ttl_seconds` / `negative_cache.max_entries` (see
the migration note below).

```yaml
lyrics:
  base_url: "https://lrclib.net/api"
  timeout_seconds: 3.0
  user_agent: ""

negative_cache:
  ttl_seconds: 300.0
  max_entries: 1024
```

A `lyrics.timeout_seconds` value less than or equal to zero fails startup with a
`ValidationError` that names `lyrics.timeout_seconds`.
A negative `negative_cache.ttl_seconds` or a `negative_cache.max_entries`
below one likewise fails startup with a `ValidationError` naming the field.

### Deprecated aliases (lyrics.miss_cache_*)

The legacy `lyrics.miss_cache_ttl_seconds` / `lyrics.miss_cache_max_entries`
keys (env `SUBSHIM_LYRICS__MISS_CACHE_TTL_SECONDS` /
`SUBSHIM_LYRICS__MISS_CACHE_MAX_ENTRIES`) still work and map onto the canonical
`negative_cache.*` keys with a deprecation warning logged at startup. When both
a canonical key and its alias are set, the canonical key wins and a warning
naming both keys is logged (never the values).

Migration: replace `lyrics.miss_cache_ttl_seconds` / `lyrics.miss_cache_max_entries`
with `negative_cache.ttl_seconds` / `negative_cache.max_entries`.

Lyrics misses (a track for which LRCLIB returned no usable lyrics, including a
404/error/timeout response) are cached in memory per track id for
`negative_cache.ttl_seconds`, so repeated requests for the same track return
an empty `lyricsList` without another upstream call. Positive results are not
cached.

Before recording a miss, if the exact title query returns no result, Subshim
retries LRCLIB once with common non-title suffixes removed (for example
`[Official Audio]`, `(Official Video)`, or `Remastered 2011`). A fallback hit
is returned normally and is not cached as a miss.

### `.lrc` sidecar

When a download runs and LRCLIB returns lyrics, the lyrics are written to an
`.lrc` sidecar next to the audio file. The sidecar has the same name and parent
directory as the audio file, with the `.lrc` extension (e.g.
`downloads/Artist/Title.lrc` next to `downloads/Artist/Title.mp3`). The sidecar
is written whenever a download runs and LRCLIB returns lyrics; `download.enabled`
only gates the background download that a stream request triggers. If LRCLIB
returns no lyrics, no sidecar is written.

For a fresh download, lyrics are fetched from LRCLIB once and the same result
is reused for the `.lrc` sidecar and, when `tagging.embed_lyrics` is enabled,
for the lyrics tag. A failed sidecar write is logged and never fails the
download. Lyrics fetching itself never blocks a stream or download response.

### `[au:]` tag and escaping

When LRCLIB provides an artist, rendered LRC output begins with an
`[au:<artist>]` metadata tag so players can display the artist alongside the
lyrics. Plain (unsynced) lyrics emit the tag as their first line above the
plain lines:

```
[au:Test Artist]
First line of lyrics
```

Synced LRC rendering is unchanged: when the artist is present, the tag is
prepended before the timestamped lines:

```
[au:Test Artist]
[00:12.50] Chorus
```

The artist string is sanitised before embedding: control characters (including
`\r` and `\n`) and `]` are stripped so the tag can never span multiple lines or
be closed early by the artist string itself. When the artist is unknown
(LRCLIB provides none), the `[au:]` tag is omitted entirely.

---

## Environment variables

Nested fields use a double underscore: `SUBSHIM_SERVER__PORT`. Flat  
variables work without a double underscore.

|Variable|Field|Description|
|---|---|---|
|`SUBSHIM_UPSTREAM_TYPE`|upstream type|provider type, defaults to `subsonic_upstream`|
|`SUBSHIM_UPSTREAM_URL`|upstream url|upstream server URL|
|`SUBSHIM_UPSTREAM_USER`|upstream username|upstream username|
|`SUBSHIM_UPSTREAM_PASS`|upstream password|upstream password|
|`SUBSHIM_UPSTREAM_PASS_FILE`|upstream password (file)|path to a file whose content (exactly one trailing newline stripped) is the upstream password; wins over `SUBSHIM_UPSTREAM_PASS`; a missing, unreadable or empty file fails config load naming the variable and path, never the secret|
|`SUBSHIM_UPSTREAM_VERIFY`|upstreams[0].verify|verify the upstream TLS certificate (default `true`)|
|`SUBSHIM_UPSTREAM_CA_BUNDLE`|upstreams[0].ca_bundle|path to a custom CA bundle file (requires `verify: true`)|
|`SUBSHIM_CLIENT_USER`|clients[0].username|player username|
|`SUBSHIM_CLIENT_PASS`|clients[0].password|player password|
|`SUBSHIM_CLIENT_PASS_FILE`|client password (file)|path to a file whose content (exactly one trailing newline stripped) is the client password; wins over `SUBSHIM_CLIENT_PASS`; a missing, unreadable or empty file fails config load naming the variable and path, never the secret|
|`SUBSHIM_AUTH__GUEST_MODE`|auth.guest_mode|accept missing or arbitrary credentials as the synthetic `guest` user (default `false`); UNSAFE for public exposure|
|`SUBSHIM_SUBSONIC__EXPOSE_PROVIDER_IDENTIFIERS`|subsonic.expose_provider_identifiers|emit provider-sourced `isrc` and `musicBrainzId` on `search3` song entries when the provider supplied them, independent of enrichment (default `true`)|
|`SUBSHIM_DATA_DIR`|data_dir|state directory: `library.db`, `covers/` (media falls back here if `/cache` is unavailable)|
|`SUBSHIM_CACHE_DIR`|cache_dir|media cache directory (default: `/cache` when it exists and is writable, else the effective data directory)|
|`SUBSHIM_PLUGINS_DIR`|— (environment only)|plugin directory: appended to the end of `sys.path` before plugin discovery for both `subshim.providers` and `subshim.enrichers` (baked as `/plugins` in the image); default target for `subshim plugins sync --target`; unset or empty/whitespace disables the loader; a missing directory is ignored|
|`SUBSHIM_DOWNLOAD__ENABLED`|download.enabled|background track download on stream miss (default `false`)|
|`SUBSHIM_DOWNLOAD__DOWNLOADS_DIR`|download.downloads_dir|directory downloads are staged in (default `{cache_dir}/downloads`; the Docker image's baked default config uses `/cache/downloads`)|
|`SUBSHIM_DOWNLOAD__PERSISTED_DIR`|download.persisted_dir|directory promoted tracks move to (default `{cache_dir}/persisted`; the Docker image's baked default config uses `/cache/persisted`)|
|`SUBSHIM_DOWNLOAD__MIN_FREE_BYTES`|download.min_free_bytes|minimum free bytes required before a new download starts; `0` disables the check (default `0`)|
|`SUBSHIM_DOWNLOAD__MAX_TOTAL_BYTES`|download.max_total_bytes|maximum total bytes kept in `download.downloads_dir`, deleting oldest files by mtime above it; `0` disables the quota (default `0`)|
|`SUBSHIM_DOWNLOAD__ORPHAN_MAX_AGE_SECONDS`|download.orphan_max_age_seconds|delete ``.part``/``.tagging`` temp files older than this many seconds; `0` disables the sweep (default `86400`)|
|`SUBSHIM_PATH_TEMPLATE`|path_templates.default|path template for the downloaded file|
|`SUBSHIM_STORAGE_MODE`|storage_mode|`cache` or `persist`|
|`SUBSHIM_CACHE_TTL`|cache_ttl|cache retention in minutes in `cache` mode|
|`SUBSHIM_PROMOTE_MIN_RATING`|promote_min_rating|rating threshold 0–5 for promotion to the persistent folder|
|`SUBSHIM_SERVER__HOST`|[server.host](https://server.host/)|bind interface|
|`SUBSHIM_SERVER__PORT`|server.port|port|
|`SUBSHIM_SERVER__DEBUG`|server.debug|enable `/docs` (OpenAPI)|
|`SUBSHIM_SERVER__MODE`|server.mode|deployment mode: `standalone` (default) or `gateway`|
|`SUBSHIM_SERVER__SHUTDOWN_TIMEOUT_SECONDS`|server.shutdown_timeout_seconds|graceful shutdown bound in seconds: drain in-flight requests and teardown services; finite and must be > 0 (default `15.0`)|
|`SUBSHIM_STORAGE__SQLITE_PATH`|storage.sqlite_path|path to DB file|
|`SUBSHIM_STORAGE__WAL_MODE`|storage.wal_mode|WAL mode|
|`SUBSHIM_STORAGE__COVER_CACHE_DIR`|storage.cover_cache_dir|cover cache directory (reserved)|
|`SUBSHIM_STORAGE__COVER_CACHE_MAX_SIZE`|storage.cover_cache_max_size|cover cache size limit, bytes (reserved)|
|`SUBSHIM_TAGGING__ENABLED`|tagging.enabled|enable tag writing|
|`SUBSHIM_TAGGING__EMBED_COVER`|tagging.embed_cover|embed cover into the file|
|`SUBSHIM_TAGGING__EMBED_LYRICS`|tagging.embed_lyrics|embed LRCLIB lyrics in the file's lyrics field (requires `tagging.enabled`)|
|`SUBSHIM_TAGGING__COVER_MAX_SIZE`|tagging.cover_max_size|max cover size for embedding, bytes|
|`SUBSHIM_TAGGING__WRITE_COVER_SIDECAR`|tagging.write_cover_sidecar|write album cover sidecar next to saved audio (default `false`)|
|`SUBSHIM_LYRICS__BASE_URL`|lyrics.base_url|LRCLIB API base URL (default `https://lrclib.net/api`)|
|`SUBSHIM_LYRICS__TIMEOUT_SECONDS`|lyrics.timeout_seconds|LRCLIB request timeout in seconds (default `3.0`, must be greater than 0)|
|`SUBSHIM_LYRICS__USER_AGENT`|lyrics.user_agent|LRCLIB `User-Agent`; empty = `Subshim/<installed version>`|
|`SUBSHIM_NEGATIVE_CACHE__TTL_SECONDS`|negative_cache.ttl_seconds|negative cache TTL in seconds; `0` disables (default `300.0`, must be >= 0)|
|`SUBSHIM_NEGATIVE_CACHE__MAX_ENTRIES`|negative_cache.max_entries|maximum cached negative results; must be >= 1 (default `1024`)|
|`SUBSHIM_LYRICS__MISS_CACHE_TTL_SECONDS`|lyrics.miss_cache_ttl_seconds|deprecated alias for `negative_cache.ttl_seconds`; warns and maps to canonical key|
|`SUBSHIM_LYRICS__MISS_CACHE_MAX_ENTRIES`|lyrics.miss_cache_max_entries|deprecated alias for `negative_cache.max_entries`; warns and maps to canonical key|
|`SUBSHIM_LOGGING__LEVEL`|logging.level|log level: `debug`, `info`, `warning`, `error`, `critical`; overrides `config.yaml` (alias: `LOG_LEVEL`)|
|`SUBSHIM_LOGGING__FORMAT`|logging.format|log format: `console` (default) or `json` (alias: `LOG_FORMAT`)|
|`SUBSHIM_LOGGING__EXTRA_FIELDS`|logging.extra_fields|JSON object of fields added to every log line|
|`SUBSHIM_LOGGING__SUPPRESS`|logging.suppress|JSON array of logger names to drop (default `["httpx","httpcore","httpx2","httpcore2"]`)|
|`SUBSHIM_LOGGING__UPSTREAM_INTERVAL`|logging.upstream_interval|seconds between `upstream still down` WARN repeats while an upstream stays down; `0` disables still-down periodic logging (R5)|
|`SUBSHIM_LOGGING__ACCESS`|logging.access|`true` enables INFO access lines per HTTP request; `false` disables them (alias: `LOG_ACCESS=0`)|
|`SUBSHIM_LOGGING__ACCESS_LOG__ENABLED`|logging.access_log.enabled|`true` enables the persistent JSONL access log (default `false`)|
|`SUBSHIM_LOGGING__ACCESS_LOG__DIR`|logging.access_log.dir|access log directory (default `{effective data dir}/logs/access`; relative paths resolve against the working directory)|
|`SUBSHIM_LOGGING__ACCESS_LOG__RETENTION_DAYS`|logging.access_log.retention_days|UTC days of access log files to keep including today (default `14`, must be >= 1)|
|`SUBSHIM_LOGGING__COMPONENT_LEVELS`|logging.component_levels|per-component level overrides as a JSON object (alias per component: `LOG_LEVEL_<COMPONENT>=debug`)|
|`SUBSHIM_OBSERVABILITY__METRICS_ENABLED`|observability.metrics_enabled|enable `/metrics`|
|`SUBSHIM_OBSERVABILITY__METRICS_PATH`|observability.metrics_path|metrics endpoint path|
|`SUBSHIM_PLAYLIST_SYNC__AUTO_UPDATE`|playlist_sync.auto_update|enable automatic playlist updates (default `false`)|
|`SUBSHIM_PLAYLIST_SYNC__INTERVAL_SECONDS`|playlist_sync.interval_seconds|interval in seconds between automatic updates|
|`SUBSHIM_PLAYLIST_SYNC__PLAYLISTS`|playlist_sync.playlists|playlist entries as a JSON array of objects|
|`SUBSHIM_CIRCUIT_BREAKER__ENABLED`|circuit_breaker.enabled|enable per-upstream circuit breaker (default `true`); `false` bypasses all breaker checks|
|`SUBSHIM_CIRCUIT_BREAKER__FAILURE_THRESHOLD`|circuit_breaker.failure_threshold|consecutive upstream failures before the breaker opens (default `5`, must be >= 1)|
|`SUBSHIM_CIRCUIT_BREAKER__COOLDOWN_SECONDS`|circuit_breaker.cooldown_seconds|seconds the breaker stays open before allowing a probe (default `30.0`, must be > 0)|

### File secrets (`*_FILE`)

For Docker and other secret-store deployments, three secrets can be loaded
from files instead of plain environment variables:

- `SUBSHIM_UPSTREAM_PASS_FILE` -> `SUBSHIM_UPSTREAM_PASS` (upstream password)
- `SUBSHIM_CLIENT_PASS_FILE` -> `SUBSHIM_CLIENT_PASS` (client password)
- `SUBSHIM_YANDEX_OAUTH_TOKEN_FILE` -> `SUBSHIM_YANDEX_OAUTH_TOKEN` (Yandex
  OAuth token)

Rules:

- Each `_FILE` variable is read as UTF-8 text and exactly one trailing
  newline is stripped (other whitespace and embedded newlines are preserved).
- A `_FILE` variable wins over its plain counterpart. When both are set,
  startup logs a warning naming the variables (never the values).
- A missing, unreadable or empty-after-strip file fails config load with an
  error naming the variable and the path — never the secret content — so the
  service fails fast before serving.
- All secret values are masked (`***`) in config dumps, log records and
  error output by variable name, so POSIX-style (`/run/secrets/...`) and
  Windows-style (`C:\secrets\...`) path strings are masked alike without being
  parsed.
- `SUBSHIM_YANDEX_OAUTH_TOKEN_FILE` has no settings field; its resolved value
  is kept in `SUBSHIM_YANDEX_OAUTH_TOKEN` in the environment for the yandex
  provider package.

`SUBSHIM_DATA_DIR` fills in `storage.sqlite_path` and
`storage.cover_cache_dir`, but only when they are not set explicitly - a value
from YAML takes precedence. Media directories are resolved from `cache_dir`
(`/cache` if it exists and is writable, else the effective data directory),
with `download.downloads_dir` / `download.persisted_dir` defaulting below it;
explicit values win.


On Windows, when `SUBSHIM_DATA_DIR` is not set at all, Subshim falls back to `%LOCALAPPDATA%/Subshim` (e.g. `C:\Users\<user>\AppData\Local\Subshim`) so the database and covers land in a user-writable location instead of the Linux-style `/data/` path; media falls back there too when `/cache` is absent. Startup logs a warning naming both paths.

`SUBSHIM_PLUGINS_DIR` is an environment-only setting for plugin packaging:
when set, the directory is appended to the end of `sys.path` (never prepended,
so core and site-packages keep import precedence) before provider and enricher
entry-point discovery. Installed plugin distributions under that directory are
then discovered like any other installed package. Unset or empty/whitespace
leaves `sys.path` and plugin discovery unchanged. The directory is not created
by the loader, and a missing directory is tolerated.

### Startup directory preflight

Before `subshim serve` accepts requests it creates and checks every effective
runtime directory: the `storage.sqlite_path` parent, `download.downloads_dir`,
`download.persisted_dir`, `storage.cover_cache_dir` (when non-empty), and
`SUBSHIM_PLUGINS_DIR` (when the environment variable is set; plugins may be
read-only). Missing directories are created with their parents; a path that
exists as a file, or a directory that is not writable, stops startup with a
non-zero exit and an error naming the offending path, uid 1000 hint, and errno.
When `download.min_free_bytes` is set, free space is checked on the filesystem
of each checked writable directory (plugins are excluded). Mounted
volumes/directories must be writable by uid 1000, because the container runs as
uid 1000. Other CLI commands (`plugins list`, `library index`, …) do not run
this preflight and still work with read-only data directories.
`logging.access_log.dir` is not part of this preflight: when the persistent
access log is enabled, its directory is created by the access-log sink at
startup and directory failures are non-fatal warnings.

## Configuration CLI (`subshim config validate` / `dump`)

Two commands inspect the effective configuration without starting the server:

```bash
subshim config validate --config ./config.yaml
subshim config dump --config ./config.yaml
```

Both commands take `--config` / `-c` (default `./config.yaml`; the file must
exist) and use the **same effective-config resolution as `subshim serve`**:
built-in defaults < YAML file < `SUBSHIM_*` environment variables (and
`.env`). Environment variables override YAML fields one by one, including
nested sections (`SUBSHIM_LOGGING__LEVEL` overrides `logging.level`), and flat
environment shortcuts (for example `SUBSHIM_UPSTREAM_*`,
`SUBSHIM_CLIENT_*`) are folded into `upstreams` / `clients` before
validation. `*_FILE` secrets follow the same rules as startup: the resolved
file value wins over the matching plain environment variable. The `--host` /
`--port` flags belong to `serve` only and are not part of these commands.

### `config validate`

- Exits `0` and prints `Configuration is valid: <path>` when the effective
  configuration passes full schema and cross-field validation. It also prints
  the effective directories (`cache_dir`, `storage.sqlite_path`,
  `storage.cover_cache_dir`, `download.downloads_dir`,
  `download.persisted_dir`). `logging.access_log.dir` is resolved in the
  effective configuration but is not created or path-validated by this
  command.
- Exits non-zero and prints **every** validation error, each with its
  configuration key path (for example `server.port: Input should be a valid
  integer`, `upstreams.0.ca_bundle: ...`, or `config: Value error, ...` for a
  whole-configuration rule). Explicitly configured filesystem paths that are
  invalid or read-only are reported with their key path (for example
  `download.downloads_dir: ...` or `cache_dir: ...`).
- Does not contact the network, does not import providers, does not write or
  create any file, and does not run startup directory preflight or create
  directories.
- Invalid YAML and unreadable or missing secret files also exit non-zero with
  an error that never includes secret content.

### `config dump`

- Prints the effective merged configuration (all canonical sections and their
  defaults, after YAML and environment overlay) to stdout as parseable YAML;
  includes the effective `cache_dir`, `storage`, and `download` directories;
  includes `logging.access_log` with its resolved `dir`;
  flat environment shortcut fields are resolved into their canonical
  sections and are not repeated as top-level keys.
- All secret values are masked with `***` using the B8 masker
  (`core/config_secrets.py`): `upstreams[].password`,
  `clients[].password`, `upstreams[].extra.token`, and secret values loaded
  via `*_FILE`. There is deliberately no flag to reveal secrets.
- Exits non-zero with the same key-path error report as `config validate`
  when the effective configuration is invalid or an explicitly configured
  filesystem path is invalid/read-only; nothing is written to disk.
- Output is host-neutral YAML; path strings from the file or environment are
  emitted verbatim (POSIX-style and Windows-style paths alike) and are never
  parsed with a host-specific path flavour.

## Plugins (`plugins.yaml` and `subshim plugins sync`)

Plugin **installation** is driven by a separate manifest, `/config/plugins.yaml`
(`--manifest PATH` overrides it). It is deliberately not part of `config.yaml`
and is read only by `subshim plugins sync`; `subshim serve` does not read or
require it and never installs anything at startup.

The manifest schema has one key — a list of PEP 508 requirement strings with
exact pins:

```yaml
plugins:
  - subshim-provider-yandex==0.6.8
```

Only exact `name==version` pins are accepted; unpinned names, version ranges
(`>=`, `~=`, `==1.2.*`), extras, markers, direct URLs, duplicate names,
unknown top-level keys and entries naming the core `subshim` package are
rejected with a clear error and leave the target untouched. Provider
parameters do **not** move into the manifest: they stay in `config.yaml`
(`upstreams[].type`, `extra`) and `SUBSHIM_<NAME>_*` environment variables.
The provider catalog lives in [`docs/providers.md`](providers.md).

`subshim plugins sync` fills the plugin target:

```bash
subshim plugins sync --manifest /config/plugins.yaml --target /plugins
```

- `--target` defaults to `SUBSHIM_PLUGINS_DIR`; if neither is set the command
  exits non-zero with an error.
- The command is idempotent and offline when nothing changed: the target holds
  `.plugins-state.json` (manifest SHA-256 plus installed plugins and shared
  versions). If the manifest matches and the recorded distributions are
  present, sync exits 0 without running pip or touching the network.
- It installs the plugin package with `--no-deps` and checks every
  `Requires-Dist` against the core environment. `subshim` itself is never
  installed into the target — only the core `subshim` version is checked
  against the plugin's requirement. Shared dependencies already satisfied by
  core are not copied into the target; dependencies absent from core are
  installed into the target (with their own requirements resolved the same
  way). Core pins come from `/app/constraints.txt` when present (the image
  exports them from the lockfile), otherwise from installed core package
  metadata.
- If a plugin requires a core package outside the core pin/constraints, sync
  fails with a clear error; it never silently shadows core versions. Installs
  happen in a staging directory and the target is swapped only after
  validation. Any manifest, pip, conflict or validation error cleans staging
  and leaves the target unchanged.
- Adding, removing or updating a plugin is: edit the pin in `plugins.yaml`,
  run `subshim plugins sync`, then restart the container. The old
  manifest-managed version/dist-info is removed without rebuilding the image.
- Discovery runs once at startup, so a running container must be restarted
  after a sync. `subshim plugins list` remains the only status check
  (`loaded`/`skipped`/`failed` with reasons). Enrichers are installed and
  discovered through the same manifest and mechanism; no auto-update and no
  install on `serve` startup.

## Server mode (`server.mode`)

`server.mode` selects the deployment mode. Two values are supported:

| Mode | Behaviour |
|---|---|
| `standalone` (default) | Local authentication via the `clients` list; Subshim serves its own library natively. Current behaviour. |
| `gateway` | Client authentication is delegated to the upstream `ping`; the local `clients` list is ignored. Token auth `t`/`s` is accepted when the upstream accepts it. |

**Requirement:** `gateway` requires at least one subsonic upstream configured.
Without an upstream, `gateway` cannot authenticate clients and must not be
started (validation error).

### Unknown-endpoint behaviour

| Mode | With upstream | Without upstream |
|---|---|---|
| `standalone` | Unknown `/rest/*` endpoint is relayed to the Subsonic upstream (passthrough). | Unknown endpoint returns the Subsonic error envelope (`status: failed`, `error.code: 0`, message "Endpoint not supported by this server"), not an HTTP 404. |
| `gateway` | Unknown `/rest/*` endpoint is relayed to the Subsonic upstream (passthrough). | Unknown endpoint returns the Subsonic error envelope, not an HTTP 404. |

Passthrough is always on when an upstream exists, in both modes. A rewrite into
a proxy is out of scope: gateway is a deployment option, not a replacement for
standalone. Relayed successful responses are forwarded from the upstream
without value normalization; see
[docs/compatibility.md](compatibility.md#passthrough-response-normalization).

## Graceful shutdown (`server.shutdown_timeout_seconds`)

`server.shutdown_timeout_seconds` (default `15.0`, must be a finite number > 0)
bounds graceful shutdown. When the server stops (e.g. `docker stop` sends
SIGTERM and uvicorn runs the lifespan shutdown), shutdown:

1. **Stops accepting new requests**: uvicorn closes its listening sockets
   before the lifespan shutdown runs, so no new HTTP request is accepted once
   shutdown begins.
2. **Drains in-flight requests**: waits for active HTTP requests to finish,
   bounded by `shutdown_timeout_seconds`. If the drain times out, remaining
   in-flight work is force-cancelled and shutdown continues — requests are not
   left to run past the bound.
3. **Stops background work**: the auto-update loop, cache sweep, orphan sweep,
   and background downloads are cancelled; no new download or singleflight
   work is started after shutdown begins.
4. **Closes services and resources** with one bounded timeout each: stream
   service (background downloads), enrichment service (enrichers), provider
   registry (providers), then storage. If a step exceeds the timeout or fails,
   it is logged as a warning and shutdown continues to the next step — one
   slow or failing subsystem cannot block shutdown forever, and storage is
   closed last with a SQLite WAL checkpoint so the DB stays consistent.
5. **Exits with code 0** after clean teardown. A second SIGINT/SIGTERM during
   shutdown causes immediate exit instead of waiting for the timeouts.

Uvicorn handles SIGTERM/SIGINT by default and runs the lifespan shutdown on
server stop, so no extra signal wiring is required.

Docker compose sets `stop_grace_period: 20s` on the app service — above the
default 15s shutdown timeout — so `docker stop` waits for the graceful
teardown before stopping the container.

## Guest/no-auth mode (`auth.guest_mode`)

`auth.guest_mode` is an explicit opt-in switch, **off by default**. When it is
`false`, normal authentication is unchanged: requests must present a configured
client's credentials, and missing or wrong credentials return the Subsonic
error envelope with code `40`.

When it is `true`, requests with empty credentials or arbitrary/rejected
credentials (including unknown usernames, wrong passwords and bad tokens) are
accepted as a synthetic user named `guest`. Valid configured credentials still
authenticate as that client first. The synthetic guest has every role set to
`false` (`adminRole`, `settingsRole`, `downloadRole`, `uploadRole`,
`playlistRole`, `coverArtRole`, `commentRole`, `podcastRole`, `shareRole`,
`videoConversionRole`), while configured clients keep the full role set.

This lets clients that force a login form connect without real credentials (for
example Feishin, which requires a non-empty username and password), and allows
standalone mode to start with no `clients` entries. It is intended for trusted
private networks only.

The decision is recorded in
[ADR-0022](adr/0022-guest-mode-and-getuser-endpoint.md).

> **Warning:** `auth.guest_mode: true` disables authentication for `/rest/*`.
> Anyone who can reach the server is treated as an authenticated user. Do not
> enable it when Subshim is reachable from the public internet or an untrusted
> network.

```yaml
auth:
  guest_mode: true
```

Environment variable: `SUBSHIM_AUTH__GUEST_MODE=true`.

## Upstream TLS verification (`upstreams[].verify`, `upstreams[].ca_bundle`)

Each entry in `upstreams` accepts two optional TLS fields:

|Field|Type|Default|What it does|
|---|---|---|---|
|`upstreams[].verify`|bool|`true`|verify the upstream server's TLS certificate chain and hostname|
|`upstreams[].ca_bundle`|str|`""`|path to an existing PEM file with additional/custom CA certificates to trust; empty means the system trust store|

The default stays secure: an upstream with no TLS fields verifies certificates
normally. To trust an upstream signed by a private CA, mount the CA PEM file
into the container (or host) and point `ca_bundle` at it:

```yaml
upstreams:
  - name: "main"
    type: "subsonic_upstream"
    url: "https://navidrome.internal:4533"
    username: "me"
    password: "secret"
    default: true
    verify: true
    ca_bundle: "/config/ca.pem"
```

`verify: false` disables TLS certificate verification for that upstream. Use
it only for trusted private networks or development; it makes upstream traffic
vulnerable to man-in-the-middle attacks:

```yaml
upstreams:
  - name: "main"
    type: "subsonic_upstream"
    url: "https://navidrome.internal:4533"
    username: "me"
    password: "secret"
    default: true
    verify: false
```

Environment variables: `SUBSHIM_UPSTREAM_VERIFY` and
`SUBSHIM_UPSTREAM_CA_BUNDLE` update the first upstream, with the same
environment-over-YAML precedence as the other flat `SUBSHIM_UPSTREAM_*`
variables. Multiple upstreams configure TLS per entry in YAML.

The settings apply to all HTTP calls to that upstream: the
`subsonic_upstream` provider, passthrough `/rest/*` relay requests and the
gateway authentication ping. Invalid configuration fails startup with a
`ValidationError` naming the field: `verify` must be a boolean, a non-empty
`ca_bundle` must name an existing file, and `ca_bundle` cannot be combined
with `verify: false`.

The decision is recorded in
[ADR-0024](adr/0024-upstream-tls-verification-options.md).

### Yandex provider (installed plugin)

The `yandex` provider ships in the external package `subshim-provider-yandex`
(`https://github.com/phxrus/subshim-provider-yandex`), not in core. Install it
alongside subshim:

```bash
pip install subshim-provider-yandex
```

It registers the `yandex` entry point in the `subshim.providers` group.
Configure it as an entry in `upstreams` with `type: yandex`:

```yaml
upstreams:
  - name: "yandex"
    type: "yandex"
    default: true
```

A `yandex` upstream only resolves when the package is installed: discovery
reads entry points before any provider code is imported, and without the
package there is no `yandex` entry point, so configuring a `yandex` upstream
fails at provider selection time — the service starts, but that upstream
cannot be loaded.

With the package installed, the settings below work:
- `SUBSHIM_YANDEX_OAUTH_TOKEN` - Yandex Music OAuth token (config `token`, or
  this env var)
- `SUBSHIM_YANDEX_OAUTH_TOKEN_FILE` - Yandex Music OAuth token (file): path to
  a file whose content (exactly one trailing newline stripped) is the OAuth
  token; wins over `SUBSHIM_YANDEX_OAUTH_TOKEN`; read into the environment so
  the yandex provider package can consume it
- `SUBSHIM_YANDEX_QUALITY` - stream quality (config `extra.quality`, or this
  env var; default `MP3_320`)
- `SUBSHIM_YANDEX_INCLUDE_UNAVAILABLE` - include unavailable tracks (config
  `extra.include_unavailable`, or this env var; `true`/`"true"`/`1`)

### KION provider (installed plugin)

The `kion` provider ships in the external package `subshim-provider-kion`
(`https://github.com/phxrus/subshim-provider-kion`), not in core. Install it
alongside subshim:

```bash
pip install subshim-provider-kion
```

It registers the `kion` entry point
(`kion = subshim_provider_kion.provider:KionProvider`) in the
`subshim.providers` group. Configure it as an entry in `upstreams` with
`type: kion`:

```yaml
upstreams:
  - name: "kion"
    type: "kion"
    token: "your-kion-oauth-token"
    default: true
    extra:
      base_url: "https://music.mts.ru/ya_proxy_api"
      quality: "MP3_320"
      include_unavailable: false
```

A `kion` upstream only resolves when the package is installed: without the
`kion` entry point, a configured `kion` upstream fails at provider selection
time — the service starts, but that upstream cannot be loaded. The default
`base_url` is `https://music.mts.ru/ya_proxy_api`; the endpoint is unofficial
and configurable. `https://api.music.yandex.net` has been observed to work as
a KION-compatible base URL via `extra.base_url` / `SUBSHIM_KION_BASE_URL`;
the documented default remains `https://music.mts.ru/ya_proxy_api`.

With the package installed, the settings below work:
- `SUBSHIM_KION_OAUTH_TOKEN` - KION Music OAuth token (config `token`, or
  this env var)
- `SUBSHIM_KION_BASE_URL` - KION Music API base URL (config `extra.base_url`,
  `base_url`, or `url`, or this env var; alias `SUBSHIM_PROVIDER_KION__URL`;
  default `https://music.mts.ru/ya_proxy_api`)
- `SUBSHIM_KION_QUALITY` - default audio quality (config `extra.quality`, or
  this env var; a named core quality such as `MP3_320`; default `MP3_320`;
  unknown names are rejected when the provider is constructed)
- `SUBSHIM_KION_INCLUDE_UNAVAILABLE` - include unavailable tracks (config
  `extra.include_unavailable`, or this env var; `true`/`"true"`/`1`/`yes`;
  default false)

### Zvuk provider (installed plugin)

The `zvuk` provider ships in the external package `subshim-provider-zvuk`
(`https://github.com/phxrus/subshim-provider-zvuk`), not in core. Install it
alongside subshim:

```bash
pip install subshim-provider-zvuk
```

It registers the `zvuk` entry point
(`zvuk = subshim_provider_zvuk.provider:ZvukProvider`) in the
`subshim.providers` group. Configure it as an entry in `upstreams` with
`type: zvuk`:

```yaml
upstreams:
  - name: "zvuk"
    type: "zvuk"
    token: "your-zvuk-token"
    default: true
    extra:
      quality: "high"
```

A `zvuk` upstream only resolves when the package is installed: without the
`zvuk` entry point, a configured `zvuk` upstream fails at provider selection
time — the service starts, but that upstream cannot be loaded.

With the package installed, the settings below work:
- `SUBSHIM_ZVUK_TOKEN` - Zvuk manual token (config `token`, or `extra.token`,
  or this env var)
- `SUBSHIM_ZVUK_QUALITY` - default audio quality (config `extra.quality`, or
  this env var; default `high` (MP3 320) with mid fallback; `LOSSLESS`
  selects non-DRM `flac` (FLAC-in-MP4, `audio/mp4`); `flacdrm` is never
  selected)

**Plugin API handshake.** Core declares `PLUGIN_API_VERSION = "1"`. A
community provider package must declare exactly one `Provides-Extra` extra named
`subshim-plugin-api-<PLUGIN_API_VERSION>`. A package declaring a different
plugin API version (or zero, or more than one such extra) is skipped with a
named reason — `no_plugin_api_extra`, `multiple_plugin_api_extra`, or
`version_mismatch` — its code is never imported, and startup continues. Built-in
providers (`subsonic_upstream`, `local`) are compatible by definition and are
never skipped for a version mismatch.

---

## Tag writing (`tagging`)

The `core/tagging.py` module writes tags via `mutagen` for `.mp3` (ID3v2.4),  
`.ogg`/`.opus` (Vorbis comment), `.flac` (Vorbis comment + Picture), and  
`.m4a`/`.m4b`/`.mp4` (MP4 atoms), extending existing tags without  
overwriting them. The ISRC tag is not written for MP4 (non-standard atom).

|Field|Type|Default|What it does|
|---|---|---|---|
|`tagging.enabled`|bool|`true`|enables tag writing after download|
|`tagging.embed_cover`|bool|`true`|embeds the cover into the file|
|`tagging.embed_lyrics`|bool|`false`|embeds LRCLIB lyrics in the format's lyrics field; requires `tagging.enabled`|
|`tagging.cover_max_size`|int (bytes)|`1048576`|covers larger than the threshold are skipped (not resized)|
|`tagging.write_cover_sidecar`|bool|`false`|writes an album cover sidecar file next to saved audio|

Writing is triggered from `StreamService.download_track()` right after the  
downloaded file is renamed. Without `enabled`, tags are not written. With  
`embed_cover`, the cover is fetched via `get_cover`; an error in cover  
fetching or tag writing is logged and the download is not interrupted.  
On promotion, the file is moved as-is - no re-tagging (but the cover sidecar
is written next to the promoted file when `tagging.write_cover_sidecar` is
enabled).

### Album cover sidecar (`tagging.write_cover_sidecar`)

When `tagging.write_cover_sidecar` is `true` (default `false`, which preserves
the previous behavior), saving a track into an album folder also writes the
album cover next to the audio: in `download.downloads_dir` on download and in
`download.persisted_dir` on promotion. The file name is chosen from the
cover's magic bytes, not from the original filename or extension:

|Cover bytes|Sidecar file|
|---|---|
|JPEG|`cover.jpg`|
|PNG|`cover.png`|
|anything else (GIF, WebP, unknown)|skipped, no file written|

The sidecar is written atomically (a temporary file in the same album folder,
then `os.replace`) and is never resized. An existing `cover.jpg` or
`cover.png` in the album folder is left untouched (never replaced or deleted,
and symlinks are not followed); if either sidecar already exists, nothing is
written. The existing `tagging.cover_max_size` limit applies to the sidecar
too: larger covers are skipped, and `0` (or any value `<= 0`) skips all cover
writes safely without crashing. The sidecar is controlled solely by
`tagging.write_cover_sidecar` and does not require `tagging.enabled` (tags
can be off while the sidecar is on). Cover fetching, format detection and
writing are best-effort: any error is logged (`cover_sidecar_write_failed` or
`cover_fetch_failed`) and never fails the download or promotion.

With `embed_lyrics`, the plain-text lyrics from the same LRCLIB result used for
the `.lrc` sidecar are written to the file format's lyrics field: ID3v2.4
`USLT` (lang `eng`) for `.mp3`, Vorbis `LYRICS` for `.ogg`/`.opus`/`.flac`, and
MP4 `©lyr` for `.m4a`/`.m4b`/`.mp4` (see [docs/tag-mapping.md](tag-mapping.md)).
Embedding requires `tagging.enabled`; writing is idempotent and replaces an
existing lyrics value while leaving other tags untouched. A lyrics fetch or
embed error is logged and never fails the download.

```yaml
tagging:
  enabled: true
  embed_cover: true
  embed_lyrics: false
  cover_max_size: 1048576
  write_cover_sidecar: false
```

---
## Metadata enrichment (`enrichment`)

Runtime metadata enrichment is performed by `EnricherProvider` implementations. Core includes the built-in `musicbrainz` provider (`subshim.enrichers.musicbrainz.MusicBrainzEnricher`, registered internally as `subshim#musicbrainz`), and external plugins are discovered from the `subshim.enrichers` entry-point group. See [docs/plugin-api/enricher.md](plugin-api/enricher.md) for the authoring guide, capabilities, and where enriched data is stored (`Track.extra["enrichment"]`).

The catalog of built-in and external enrichers is in [docs/enrichers.md](enrichers.md).

The built-in `musicbrainz` provider is enabled by default when `enrichment.enabled` is true. It is metadata-only (`requires_audio: false`), declares `ISRC`, `ARTIST_GENRES`, `YEAR` and `MUSICBRAINZ` capabilities at priority `100`, throttles MusicBrainz requests to one per second, raises HTTP 429 as a rate-limit error for runner backoff, and negative-caches misses and upstream failures for 300 seconds. Opt out with `enrichment.enrichers.musicbrainz.enabled: false`; override its priority under the same mapping.

The feature is off by default (`enrichment.enabled: false`). When disabled, no enricher is instantiated and no enrichment calls are made.

Per-enricher overrides live under `enrichment.enrichers`, a mapping keyed by
enricher `id`. Each entry supports two optional keys:

|Field|Type|Default|What it does|
|---|---|---|---|
|`enrichment.enrichers.<id>.enabled`|bool|`true`|When `false`, this enricher never runs even when `enrichment.enabled` is true. Opt individual enrichers out.|
|`enrichment.enrichers.<id>.priority`|int|unset (class default)|Overrides the enricher's declared class priority; lower number wins. When absent, the enricher's own default is used.|

The config layer stores whatever enricher ids are given; it does not validate them against installed enrichers (that happens at enricher load, not config load). Invalid values (non-boolean `enabled`, non-integer `priority`) fail startup with a clear validation error.

Environment overrides use the existing nested delimiter (`__`). Example:

```shell
SUBSHIM_ENRICHMENT__ENRICHERS__ACOUSTID__ENABLED=false
SUBSHIM_ENRICHMENT__ENRICHERS__ACOUSTID__PRIORITY=50
```

Env keys are case-insensitive and the id portion is stored lower-cased; `SUBSHIM_ENRICHMENT__ENRICHERS__AcoustId__ENABLED` is equivalent to `...__acoustid__...`.

```yaml
enrichment:
  enabled: false
  enrichers:
    acoustid:
      enabled: true
      priority: 50
    ai_tagger:
      enabled: false
      priority: 100
```

`enrichment.enabled` remains the master switch (default `false`): when disabled, no enricher runs regardless of per-enricher settings.

To run one explicit enrichment pass for a track already in the library index,
use the standalone CLI trigger:

```shell
subshim enrich <track-id>
```

It accepts the stored id form `<provider>:<external_id>` and the canonical
Subsonic forms `<provider>:track:<external_id>` / `<provider>:song:<external_id>`,
honors `enrichment.enabled` and the per-enricher `enabled`/`priority` overrides
above, and awaits the run before closing enrichers. Only audio already
available on the stored track's `local_path` is passed to enrichers (no
download or stream path is added; `requires_audio` enrichers are skipped when
there is no local path). The command exits non-zero when enrichment is
disabled, no enricher is enabled, or the track id is unknown; enricher failures
are printed from the isolated result and the command still exits zero. See
[docs/plugin-api/enricher.md](plugin-api/enricher.md#manual-trigger-subshim-enrich)
for the plugin-facing details.

---
## Subsonic response identifiers (`subsonic`)

`subsonic.expose_provider_identifiers` controls additive provider-sourced
identifiers on `/rest/search3` song entries (ADR-0036). When `true` (default),
search3 emits `isrc` from `Track.isrc` and `musicBrainzId` from
`Track.musicbrainz_trackid` (trimmed) when the provider supplied them, without
enabling enrichment. Absent, `None` or whitespace-only values omit the field.
Both fields remain strings.

The switch is independent of `enrichment.enabled`. It lifts the
`has_subsonic_values` gate only for `isrc` and `musicBrainzId`; `genres` and
other enrichment-only fields stay gated as before. Provider values win over
enrichment values when both exist. Setting the switch to `false` suppresses
provider-only emission while keeping existing enrichment-sourced behavior. All
other endpoints are unchanged.

```yaml
subsonic:
  expose_provider_identifiers: true
```

|Field|Type|Default|What it does|
|---|---|---|---|
|`subsonic.expose_provider_identifiers`|bool|`true`|emit provider-sourced `isrc` and `musicBrainzId` on `search3` song entries when the provider supplied them, independent of enrichment|

Environment variable:

- `SUBSHIM_SUBSONIC__EXPOSE_PROVIDER_IDENTIFIERS`

---
## Cover cache (`storage.cover_cache_*`)

`storage.cover_cache_dir` and `storage.cover_cache_max_size` control the
on-disk cover cache used by `getCoverArt`. Covers are stored at
`<dir>/<hash[:2]>/<hash>`, recorded in the SQLite `cover_cache` table, and
evicted least-recently-used when the cache exceeds `cover_cache_max_size`
(default 512 MB). A single cover larger than the limit is served but not
cached; an empty `cover_cache_dir` disables caching.

```yaml
storage:
  cover_cache_dir: "/data/covers"
  cover_cache_max_size: 536870912
```

---
## Library policies (0.3.0)

Two library policies are set for milestone 0.3.0: the quality threshold and the
trash retention. Both are read today.

`library.min_quality` is a quality threshold for library tracks, and it is off
until you set it: while the key is absent, no track is an upgrade candidate,
not even one far below `MP3_320`. The recommended value is `MP3_320`, the same
form as the Yandex provider's `quality` setting. The accepted names are
`MP3_128`, `MP3_192`, `MP3_256`, `MP3_320`, `AAC_64`, `AAC_192`, `AAC_256`,
`FLAC` and `LOSSLESS`; they are matched case-insensitively, and any other value
fails startup with a `ValueError` that names `library.min_quality`.

Setting the key produces candidates, not actions: a track that ranks below the
threshold becomes a candidate for upgrade, and nothing is replaced or
downloaded because of it. A track at or above the threshold, or one whose
quality the provider does not report, is never a candidate.

```yaml
library:
  min_quality: "MP3_320"
  trash_retention_days: 30
```

The quality upgrade moves the replaced file to `<library>/.trash/` (one
`.trash/` per library root, `downloads` and `persisted`) instead of deleting
it. Applying an upgrade fetches the new bytes from a provider that declares
`STREAM` into a sibling `<destination>.part-<suffix>` file and hands the
verified temp file to `replace_track`. `library.trash_retention_days` sets how
many days a trash entry is kept: the default is `30`, and `0` keeps the trash
forever (nothing is ever auto-deleted). Negative values fail startup with a
`ValueError` that names `library.trash_retention_days`. Automatic purging is
**not** built in: it is a documentation recipe (a cron job), and the manual
command is `subshim library trash purge`.

### Automatic quality upgrade on playback (`library.quality_upgrade`)

ADR-0038 adds an opt-in automatic quality upgrade. It is disabled by default
(`enabled: false`), so deployments that do not configure it see no new provider
traffic or behavior.

```yaml
library:
  min_quality: "MP3_320"
  trash_retention_days: 30
  quality_upgrade:
    enabled: false
    on_playback: true
    match_mode: "exact"
    ttl_days: 30
    min_quality: null
    keep_original_days: 30
```

|Field|Type|Default|What it does|
|---|---|---|---|
|`library.quality_upgrade.enabled`|bool|`false`|master switch; when off there are no checks, provider queries or state writes, including from `subshim library upgrade`|
|`library.quality_upgrade.on_playback`|bool|`true`|when enabled, schedule background checks after `/stream` and `/download`; when false only an explicit/batch check can run|
|`library.quality_upgrade.match_mode`|`exact` or `exact+fallback`|`exact`|exact ISRC/MBID matching only, or exact first plus the guarded normalized title/artist and duration ±2s fallback|
|`library.quality_upgrade.ttl_days`|int >= 1|`30`|days a completed check is reused by playback-triggered and batch checks before the track is queried again|
|`library.quality_upgrade.min_quality`|named quality or `null`|`null`|upgrade threshold override; when unset, inherits `library.min_quality`|
|`library.quality_upgrade.keep_original_days`|int >= 0|`30`|retention for originals moved to `.trash/` by an upgrade; `0` keeps them forever|

Environment variables:

- `SUBSHIM_LIBRARY__QUALITY_UPGRADE__ENABLED`
- `SUBSHIM_LIBRARY__QUALITY_UPGRADE__ON_PLAYBACK`
- `SUBSHIM_LIBRARY__QUALITY_UPGRADE__MATCH_MODE`
- `SUBSHIM_LIBRARY__QUALITY_UPGRADE__TTL_DAYS`
- `SUBSHIM_LIBRARY__QUALITY_UPGRADE__MIN_QUALITY`
- `SUBSHIM_LIBRARY__QUALITY_UPGRADE__KEEP_ORIGINAL_DAYS`

The effective upgrade threshold is `library.quality_upgrade.min_quality` when
set, otherwise `library.min_quality`. If neither is set, automatic checks are a
no-op. A candidate must rank strictly above the local file's stored audio facts
(or recognized named quality) and at or above the effective threshold; equal,
lower or unknown quality never triggers a download or replacement. The check
runs in the background and never blocks or breaks playback. The matched
provider's stream is requested with `quality=Quality.LOSSLESS` as a hint and
the downloaded bytes are verified again by the local audio probe before the
swap.

The same settings drive the batch CLI (`subshim library upgrade`, item 370):
when `enabled` is true it selects tracks from the main state database
(`storage.sqlite_path`) whose local file exists and whose current quality is
below the effective threshold, whose `quality_checked_at` is `NULL` or older
than `ttl_days`, oldest-checked first, bounded by `--max-candidates` (default
`20`) and using the configured `match_mode`. Dry runs (without `--apply`) may
query providers for availability but make no claims, open no streams and write
no state; `--apply` uses the same conditional SQLite claim and verified
replacement path as playback, sequentially and under the existing provider
timeout/circuit breaker. Overlapping cron runs, playback checks and manual runs
skip claimed or fresh tracks. There is no in-process scheduler or daemon loop:
schedule `subshim library upgrade --config /etc/subshim/config.yaml --apply`
externally with cron or a systemd timer (see [docs/library.md](library.md)).

The replaced original is moved through the normal non-clobbering `.trash/`
mechanism (`<stem>-copy<N><suffix>` on name collision), with its mtime stamped
at replacement time. When `library.quality_upgrade.keep_original_days` is
explicitly configured in YAML or environment, it overrides
`library.trash_retention_days` as the effective retention for
`subshim library trash purge`; otherwise `library.trash_retention_days`
applies. Both settings keep `0` meaning "keep forever" and share the same
single purge command.

---
## Playlist sync (`playlist_sync`)

Playlist sync is pull-only: a sync job reads a provider playlist, resolves its
tracks against the local library, and writes a local `.m3u8` file (provider
playlist -> local library -> .m3u8, per ADR-0021). `auto_update` is off by
default.

```yaml
playlist_sync:
  auto_update: false
  interval_seconds: 3600
  playlists:
    - name: "favorites"
      provider: "yandex"
      playlist_id: "1001"
      output: "/music/favorites.m3u8"
    - name: "running"
      provider: "yandex"
      playlist_id: "1002"
      output: "/music/running.m3u8"
```

|Field|Type|Default|What it does|
|---|---|---|---|
|`playlist_sync.auto_update`|bool|`false`|enables automatic updates (off by default)|
|`playlist_sync.interval_seconds`|int|`3600`|interval in seconds; must be greater than zero|
|`playlist_sync.playlists`|list|`[]`|playlist entries to sync|

Each entry in `playlist_sync.playlists` has these fields:

|Field|Type|Default|What it does|
|---|---|---|---|
|`name`|str|required|unique name identifying the playlist entry (non-empty)|
|`provider`|str|required|name of an upstream provider (non-empty)|
|`playlist_id`|str|required|provider-side playlist id (non-empty)|
|`output`|str|required|path of the `.m3u8` file or its directory (kept as a string, not validated on disk)|

Environment variables:

- `SUBSHIM_PLAYLIST_SYNC__AUTO_UPDATE`
- `SUBSHIM_PLAYLIST_SYNC__INTERVAL_SECONDS`
- `SUBSHIM_PLAYLIST_SYNC__PLAYLISTS` (JSON array of playlist entry objects)

---
## Validation rules

1. **Required fields**: at least one `upstream`, and at least one `client`
    unless `auth.guest_mode` is `true`. They can be supplied via flat
    environment variables.
2. **Secrets**: only via environment variables.
3. **Unknown fields**: ignored (forward compatibility), never a crash.
4. **Validation error**: the process crashes with a clear `ValidationError`.
5. **`storage_mode`**: only `cache` or `persist`.
6. **`cache_ttl`**: not less than zero.
7. **`server.mode`**: only `standalone` or `gateway`. `gateway` requires at
   least one subsonic upstream configured; otherwise the process crashes with a
   clear `ValidationError`.
8. **`library.trash_retention_days`**: not less than zero; `0` keeps trash
   forever.
9. **`playlist_sync.interval_seconds`**: greater than zero; playlist entry
   `name`, `provider`, `playlist_id` and `output` must be non-empty, and entry
   `name` values must be unique across the list.
10. **`upstreams[].verify`**: boolean (default `true`); `verify: false` is
    accepted and disables TLS certificate verification for that upstream.
11. **`upstreams[].ca_bundle`**: if non-empty, must name an existing file and
    cannot be combined with `verify: false`.
12. **`download.min_free_bytes`**: integer not less than zero; negative values
    fail startup with a `ValidationError` naming `download.min_free_bytes`.
    `0` disables the free-space guard.
13. **`download.max_total_bytes`**: integer not less than zero; negative,
    float and boolean values fail startup with a `ValidationError` naming
    `download.max_total_bytes`. `0` disables the size quota.
14. **`library.quality_upgrade.enabled`** and **`on_playback`**: booleans;
    boolean-like strings other than canonical `true`/`false`/`1`/`0` and
    non-boolean values fail startup with a `ValidationError` naming the key.
15. **`library.quality_upgrade.match_mode`**: `exact` or `exact+fallback`;
    any other value fails startup naming the key.
16. **`library.quality_upgrade.ttl_days`**: integer >= 1; negative, zero,
    float, boolean and non-integer values fail startup naming the key.
17. **`library.quality_upgrade.min_quality`**: `null` or a known named quality
    (`QUALITY_NAMES`), matched case-insensitively and normalized to uppercase;
    unknown names fail startup naming the key.
18. **`library.quality_upgrade.keep_original_days`**: integer >= 0; `0` keeps
    originals forever; negative, float, boolean and non-integer values fail
    startup naming the key.

---

## Examples

### Flat environment variables only

`.env`:

```bash
SUBSHIM_UPSTREAM_URL=http://navidrome:4533
SUBSHIM_UPSTREAM_USER=me
SUBSHIM_UPSTREAM_PASS=secret
SUBSHIM_CLIENT_USER=player
SUBSHIM_CLIENT_PASS=secret
```

### Multiple upstreams via YAML

Flat variables update only the first entry in the list, so multiple  
sources must be described in YAML.

```yaml
upstreams:
  - name: navidrome
    type: subsonic_upstream
    url: "http://navidrome:4533"
    username: "me"
    password: "secret"
    default: true
    priority: 10
clients:
  - username: "player"
    password: "secret"
```

### Cross-provider aggregation across upstreams (ADR-0034)

`getArtists`, `getAlbumArtists`, `getIndexes`, `search`/`search2`/`search3`
and `getAlbumList`/`getAlbumList2` call every enabled, successfully loaded
provider with `search_target: true` in configuration order, and always include
the `default` provider in its configuration-order position even when it has
`search_target: false`. When no provider sets `search_target: true`, these
endpoints fall back to the default provider only; with no loaded provider the
existing no-provider behavior is kept. Disabled or load-failed providers are
never called. Per-upstream `timeout` bounds each provider's call; calls are
concurrent through the existing metadata path (singleflight, negative cache
and circuit breaker unchanged). A provider raising
`NotImplementedError`/`UnsupportedOperation` counts as an empty result; a
timed-out, erroring or circuit-open provider is skipped with a warning while
healthy providers still contribute. When all participants fail, the endpoints
return the existing provider-unavailable Subsonic error envelope (code 0, HTTP
200); `getIndexes` keeps its existing skip-and-empty behavior instead.

- Album lists (`getAlbumList`/`getAlbumList2`): the same `size`/`offset` (and
  resolved `byYear` bounds for participants declaring
  `ALBUM_LIST_BY_YEAR`) are forwarded to every participant; results dedupe by
  exact canonical album ID (first occurrence in participant order wins),
  interleave round-robin across participants in participant order, and
  truncate to `size` after interleaving. `type=random` merges each
  participant's random slice; pagination is exact for one participant (whose
  own order is preserved) and approximate for several. Search
  (`search`/`search2`/`search3`) uses the same round-robin interleave per
  type (songs, artists, albums) before truncating to the requested counts;
  track dedupe is unchanged.
- `getMusicDirectory` remains strictly single-provider: provider-prefixed IDs
  route to that provider, unprefixed IDs to the default provider, and provider
  roots/virtual folders are provider-scoped. There is no global root or
  cross-provider directory merge.
- Only one primary `coverArt` per entity is supported; disc and non-primary
  covers are out of scope pending an owner-approved additive provider/cover
  contract.

### Docker
`docker-compose.yml` passes variables from `.env` into the container and  
mounts `./config` to `/config:ro`, `./data` to `/data`, `./cache/downloads` to
`/cache/downloads`, `./cache/persisted` to `/cache/persisted`, and `./plugins`
to `/plugins:ro`. The mounts match the baked default config
(`docker/config.default.yaml`: `downloads_dir: /cache/downloads`,
`persisted_dir: /cache/persisted`), so explicit `SUBSHIM_DOWNLOAD__*` values
(or matching YAML values) are needed only to override them. Back up `/data`;
`/cache` is safe to delete.
