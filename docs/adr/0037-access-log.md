# ADR-0037: Access log JSONL configuration and schema

Status: Proposed
Date: 2026-12-31
Deciders: owner (item 367)
Related: docs/adr/0030-application-metrics.md;
docs/adr/0032-state-cache-split.md; docs/configuration.md;
docs/security.md; docs/roadmap.md (milestone 1.14.0).

## Context

Subshim currently emits one INFO `access` line per HTTP request to stdout
through `_RequestLoggingMiddleware`, gated by `logging.access` (default
`true`). That line carries `method`, masked `path`, `status` and `dur` only;
it is controlled by the console/JSON logging configuration and is not a
durable operator audit trail. Milestone 1.14.0 adds an optional persistent
access log (item 367) with one JSONL record per HTTP request and daily files.

The owner spec (item 367, 2026-12-31) requires:

- config keys `logging.access_log.enabled`, `logging.access_log.dir` and
  `logging.access_log.retention_days`;
- JSONL records with client, method, path, sanitized params, status,
  `duration_ms`, `response_size` and user agent;
- daily file rotation to `requests-YYYY-MM-DD.jsonl`;
- sanitization of query params `p`, `t`, `s`, `password` and `token` to
  `***`;
- deletion of files older than `retention_days`.

Adding config keys changes the documented configuration contract under
`AGENTS.md` section 2, so this ADR records the keys, schema, rotation,
retention and privacy rules before implementation. Existing stdout logging
and the Subsonic response contract must not change. No new runtime
dependency is needed.

## Decision

### 1. Configuration: `logging.access_log`

Add an optional nested section under `logging`:

```yaml
logging:
  access_log:
    enabled: false
    dir: ""              # empty = {effective data dir}/logs/access
    retention_days: 14
```

| Key | Type | Default | Meaning |
|---|---|---|---|
| `logging.access_log.enabled` | bool | `false` | Opt-in switch for the JSONL file sink. Off by default so no files are created or written unless the operator enables it. |
| `logging.access_log.dir` | str | `""` | Output directory. Empty means `{effective data directory}/logs/access`; an explicit value wins. |
| `logging.access_log.retention_days` | int | `14` | Number of UTC calendar days of files to retain, including the current day. Must be an integer `>= 1`. |

`dir` resolution follows the existing state-directory convention
(ADR-0032): the effective data directory is `SUBSHIM_DATA_DIR` /
`data_dir` when set, otherwise `/data` on Linux and
`%LOCALAPPDATA%/Subshim` on Windows. Thus the default is
`/data/logs/access` on a default Linux deployment, or
`<data_dir>/logs/access` when `data_dir` is customized. `dir` is created
only when `enabled` is true (including parents). A non-empty relative path
is resolved against the process working directory; an absolute path is
used as-is.

Environment overrides follow the existing nested `SUBSHIM_` convention:

- `SUBSHIM_LOGGING__ACCESS_LOG__ENABLED`
- `SUBSHIM_LOGGING__ACCESS_LOG__DIR`
- `SUBSHIM_LOGGING__ACCESS_LOG__RETENTION_DAYS`

The existing short aliases (`LOG_LEVEL`, `LOG_FORMAT`, `LOG_ACCESS`,
`LOG_LEVEL_<COMPONENT>`) cover only the existing `logging` keys; no short
aliases are added for the new `access_log` keys. Environment values
override YAML field by field as for every other nested config section.

Validation follows existing config rules: a non-integer or negative
`retention_days`, or `retention_days: 0`, fails startup/config validation
with a clear `ValidationError` naming
`logging.access_log.retention_days`. `0` is not a "keep forever" or
"disable" sentinel: disable the sink with `enabled: false`.

At implementation time, adding these keys also requires regenerating
`docs/config.schema.json` with `scripts/generate_config_schema.py`,
updating `docs/configuration.md` and updating `config.yaml.example` (the
example remains commented/opt-in so the default behavior is unchanged).

`logging.access_log.enabled` is independent of `logging.access` and
`logging.level`:

- `logging.access` continues to control the existing stdout access line and
  keeps its current default (`true`) and fields.
- A true `logging.access_log.enabled` writes the JSONL file even when
  `logging.access` is false or the console/JSON level is above INFO; the
  file sink is not routed through the stdout handler.
- No existing `logging.*` key or output format changes.

### 2. JSONL line schema

The access log is UTF-8 JSON Lines: one JSON object per HTTP request,
terminated by `\n`, with no BOM and no header line. Each object contains
exactly these fields (no `level`, `event`, `logger` or ad-hoc extras):

| Field | JSON type | Value |
|---|---|---|
| `timestamp` | string | Request completion time in UTC, fixed format `YYYY-MM-DDTHH:MM:SS.mmmZ`. |
| `client` | string | Direct client IP address observed by the HTTP server (no port). Empty string when unavailable. No `X-Forwarded-For`/`Forwarded` header is trusted or parsed. This is not the Subsonic `c` parameter; `c` stays in `params`. |
| `method` | string | HTTP method as received (for example `GET`, `POST`). |
| `path` | string | Request path only, without the query string (for example `/rest/search3`), sanitized as described below. |
| `params` | object | Decoded query parameters as a JSON object. Values are sanitized strings; if a parameter name repeats, its value is an array of sanitized strings. Empty object when there is no query string. |
| `status` | integer | HTTP status code sent to the client. If an exception escapes before a response starts, use `500`; shutdown rejections record `503`. |
| `duration_ms` | number | Non-negative elapsed server-side request time in milliseconds, from request start to the last response body chunk or exception. Fractional values are allowed. |
| `response_size` | integer | Non-negative number of response body bytes actually sent (sum of `http.response.body` payload sizes, excluding headers). For streams and aborted responses, count the bytes sent before completion/abort; `0` when no body was sent. |
| `user_agent` | string | `User-Agent` request header value, or `""` when absent, sanitized as described below. |

The record is emitted once per HTTP request after the response completes (or
after an exception aborts it), as an after-response step in the HTTP
middleware, so `status`, `response_size` and `duration_ms` are final. The
`timestamp` is the completion time and is also the date used for rotation,
so a request that crosses UTC midnight belongs to the completion day.

Request bodies and response bodies are **never** logged. Only the byte
count of the response body is recorded. Of the request headers, only
`User-Agent` is recorded; `Authorization`, `Proxy-Authorization`, `Cookie`
and `Set-Cookie` headers are never logged.

Example:

```json
{"timestamp":"2026-12-31T12:34:56.789Z","client":"192.0.2.10","method":"GET","path":"/rest/search3","params":{"u":"***","t":"***","s":"***","c":"my-client","v":"1.16.1","f":"json","query":"radiohead"},"status":200,"duration_ms":42.3,"response_size":18432,"user_agent":"MyClient/1.0"}
```

### 3. Daily rotation, append behavior and retention

Files live directly in `logging.access_log.dir` and are named
`requests-YYYY-MM-DD.jsonl`, where the date is the UTC completion date from
`timestamp`. UTC is used because it matches the timestamp field, has one
unambiguous day boundary everywhere, and avoids local DST gaps/overlaps:

- Files are opened lazily on the first record for a UTC day and written in
  append mode. A restart on the same UTC day appends to the existing file;
  no header or truncation is done.
- When the UTC date changes, the writer switches to the new day's file on
  the first record with the new date. No restart or scheduled task is
  required. A missing day file is simply not created on days with no
  requests.
- Records are newline-terminated and written as complete lines. Reads must
  tolerate a partial trailing line if the process crashes mid-write.

Retention is enforced when the sink is enabled:

- at startup (after resolving/creating the directory), and
- on each UTC day rollover when the writer opens a new day's file (which
  also covers a process that starts after one or more idle days).

`retention_days = N` retains the current UTC date and the previous `N - 1`
UTC dates (at most `N` daily files). Files older than that window, i.e.
where `(today_utc - file_date).days >= N`, are deleted.

Cleanup is restricted to regular files directly in the configured directory
whose names match exactly `requests-YYYY-MM-DD.jsonl` with a valid date.
It never recurses, never follows symlinks, never deletes unrelated or
future-dated files, and ignores malformed names. Cleanup errors are logged
and do not fail requests or prevent logging.

### 4. Sanitization and security model

Sanitization is applied to every string in the record before JSON encoding:

- Query parameter names are matched case-insensitively. The required
  credential names `p`, `t`, `s`, `password` and `token` always have their
  values replaced with `***`.
- The existing logging scrubber's credential-name set is also applied
  (case-insensitive, `-`/`_` normalized): `u`, `user`, `username`, `pass`,
  `passwd`, `salt`, `secret`, `authorization`, `proxy_authorization`,
  `cookie`, `set_cookie`, `api_key`, `apikey`, `access_token`,
  `credential`, `credentials`, plus any key whose name contains a
  credential marker such as `password`, `token`, `secret`, `credential`,
  `authorization` or `api_key`.
- URL-embedded credentials are scrubbed anywhere a URL can appear: a
  `scheme://user:password@host` value becomes `scheme://***@host`.
  Configured secret values (client/upstream passwords, tokens and
  usernames from the loaded settings/environment) are also replaced with
  `***` if they appear in any logged string.
- Non-credential Subsonic parameters remain visible, including the client
  name `c`, API version `v`, response format `f`, and resource identifiers
  or search terms such as `id`, `query`, `albumId`, `artistId`, `limit` and
  `offset`. The parameter names themselves are preserved as sent.

Consequences of this policy:

- The access log is an operator-local metadata log, **not a secret store**.
  It intentionally records the remote IP, user agent, requested paths,
  resource identifiers, search terms and non-credential parameters, which
  may be privacy-sensitive. Operators must restrict access to the log
  directory and treat log files as sensitive operational data. The log is
  not served by Subshim and must not be exposed by a reverse proxy or shared
  volume with untrusted users.
- Passwords, tokens, salts, authorization headers and URL userinfo are
  masked. Usernames are also masked by the existing scrubber's `u` rule;
  see Open questions if the owner wants usernames visible for audit.
- An unknown parameter name that happens to carry a secret is not
  guaranteed to be recognized unless its name matches the credential rules
  or its value equals a configured secret. Operators should not put secrets
  into arbitrary query parameters.
- Deletion by retention is ordinary file unlinking, not secure erasure;
  filesystem snapshots/backups may retain older records.

### 5. Write path and failure behavior

Logging must never block or break an HTTP request, in line with the
project's async rules:

- With `enabled: false` (default), no directory is created, no file is
  opened and no writer task/queue is started.
- With `enabled: true`, the request path only enqueues a completed record
  to a bounded in-process queue; a dedicated background writer performs the
  file appends. The implementation may use stdlib async primitives/thread
  offloading (no synchronous file I/O directly in the request coroutine).
- If the directory cannot be created/opened, the sink logs a warning and
  request handling continues normally; it does not fail startup or
  requests. Write errors are logged at most at a bounded rate, never
  propagate to the response, and records may be dropped when the queue is
  full. A dropped record does not affect the request's status or body.
- One process is expected to own an access-log directory. Cross-process
  locking is not part of this ADR; if multiple processes share a directory,
  each line is still a single append, but ordering across processes is not
  guaranteed and shared use is unsupported.

### 6. Scope and interaction with existing observability

- The sink records **all HTTP requests** handled by the FastAPI app
  (`/rest/*`, `/health`, `/metrics`, `/docs` when enabled, unknown paths,
  error responses and shutdown `503` responses), excluding WebSocket,
  lifespan and other non-HTTP ASGI events. This matches the existing
  `_RequestLoggingMiddleware` scope and the owner spec "one line per HTTP
  request".
- It is separate from `logging.access` (stdout line) and from
  `observability.metrics_*` (Prometheus). It adds no metrics backend, no
  `/metrics` series, no log shipping, no compression and no external log
  collector integration.
- It does not change Subsonic responses, endpoints, provider behavior,
  storage schema or plugin_api. Item 368 (per-provider `duration_ms`
  profiling and extended `--debug` output) is a separate additive change;
  this access log stays at the HTTP request boundary and does not replace
  or extend the debug/profiling output.
- No new dependency is added; implementation uses the Python standard
  library only. Rollback is `enabled: false` (or removing the additive
  config keys); no migration is required.

## Consequences

- Operators can opt into a durable, structured HTTP access trail without
  changing existing stdout logging, metrics or Subsonic responses. The
  default remains no file writes.
- Disk usage is bounded by `retention_days` in number of daily files, not
  by size per day; high-traffic instances must size the volume for the
  worst daily request volume and monitor free space. Files are uncompressed
  in this version.
- Record privacy is explicit: paths, search terms, resource IDs, peer IP
  and user agent remain visible; credentials are masked. Log files need
  operator-controlled permissions and retention (deletion is not secure
  erase).
- Because the record is emitted after the response, status, duration and
  byte count are accurate for normal, streaming, error and shutdown
  responses. Write failures and a full queue degrade by dropping log
  records, never by failing requests.
- The new config keys require schema regeneration, configuration docs and
  `config.yaml.example` updates in the implementation PR; existing config
  behavior is unchanged when the new keys are omitted.
- No new dependency, plugin API change, endpoint or storage migration.

## Alternatives considered

- **Reuse `logging.access` / stdout capture for the JSONL file.** Rejected:
  `logging.access` is a console/JSON stream with a different line format
  and level/format filters; coupling the file sink to it would either
  change existing stdout output or make file logging silently depend on
  operator log settings.
- **Default `enabled: true`.** Rejected: writing to disk on every request
  is a surprise side effect and can fill a volume on default deployments;
  opt-in matches other disk-writing features such as downloads.
- **One monolith file or size-based rotation.** Rejected: the owner spec
  requires daily `requests-YYYY-MM-DD.jsonl` files, which are easy to find
  by UTC day and clean up deterministically without renaming active files.
- **Log raw query strings or full URLs.** Rejected: URLs carry Subsonic
  credentials (`p`/`t`/`s` and URL userinfo); structured params plus
  sanitization avoids leaking them while preserving useful fields.
- **Mask every query parameter.** Rejected: it would remove the diagnostic
  value of non-sensitive parameters (`c`, `v`, `f`, IDs, search terms);
  the security model instead documents what is and is not private.
- **Log request/response bodies or all headers.** Rejected: high volume,
  high privacy risk and not needed for an access log; only `User-Agent` is
  recorded.
- **Use a new metrics/logging dependency or async log shipper.** Rejected:
  out of scope for 1.14.0 and unnecessary; stdlib file appends plus
  retention are sufficient.

## Out of scope

Request/response body logging, header logging beyond `User-Agent`, logging
of WebSocket/lifespan events, log compression or shipping, external log
rotation (logrotate), cross-process locking, per-user/per-client quotas,
Prometheus metrics for log entries, debug/profiling breakdown (item 368),
provider-level tracing, and changing the existing stdout `logging.*`
behavior.

## Tests / verification (implementation PR)

The implementation PR must add tests and update docs/config schema:

- Config defaults (`enabled=false`, empty `dir` resolving to effective
  data dir + `/logs/access`, `retention_days=14`), `SUBSHIM_DATA_DIR` and
  Windows data-dir resolution, env overrides for all three keys,
  validation failures for `retention_days` 0/negative/non-integer, and
  unchanged existing `logging.*` behavior. Regenerate and check
  `docs/config.schema.json`, update `docs/configuration.md` and
  `config.yaml.example`.
- JSONL schema: exactly the declared fields and JSON types, UTC ISO-8601
  `timestamp` with `Z` and millisecond format, path without query, params
  object including repeated/blank values, sanitized values, numeric
  `status`/`duration_ms`/`response_size`, empty/absent user agent, one line
  per request (including errors and shutdown 503), and no duplicate line
  when both stdout logging and file logging are enabled.
- Response body size is counted from actual response chunks (including
  streaming and aborted responses); request/response bodies,
  `Authorization` and cookies never appear in the JSONL output.
- Rotation: UTC midnight rollover creates the next day's file without
  restart, same-day restart appends, file name matches the record's UTC
  date, and concurrent/queued writes remain one complete JSON object per
  line.
- Retention: startup and rollover cleanup delete only matching older
  `requests-YYYY-MM-DD.jsonl` files; boundary cases for
  `retention_days=1` and `retention_days=14`; unrelated, malformed,
  future-dated and symlinked paths are untouched; cleanup failure is
  non-fatal.
- Sanitization: case-insensitive masking of `p`, `t`, `s`, `password`,
  `token` and the additional credential keys; visible `c`, `v`, `f` and
  non-sensitive params; URL userinfo and configured-secret scrubbing;
  no Authorization header in output.
- Failure isolation and async safety: disabled mode creates no files or
  directories; an unwritable directory, write error or full queue logs a
  warning but never changes request status/body; no blocking file I/O in
  the request coroutine; Windows path/line-ending handling is covered by
  the `windows` CI job.
- Full checks before merge and 7/7 CI green including `windows` on the
  exact PR head.

## Open questions for the owner

1. **Default enabled state**: confirm `logging.access_log.enabled: false`
   (opt-in; no surprise disk writes) and that it remains independent of
   `logging.access`.
2. **Default directory**: confirm `{effective data dir}/logs/access`
   (for example `/data/logs/access`) versus a shallower `/data/logs`.
3. **Retention**: confirm default `retention_days: 14`, that `0` and
   negative values are rejected (disable with `enabled: false`), and that
   `N` retains exactly `N` UTC calendar days including today.
4. **Username visibility**: confirm masking `u` usernames like the current
   stdout scrubber does, or leave `u` visible for audit (password/token/salt
   would still be masked).
5. **`client` field meaning**: confirm the field is the direct peer IP
   address (proposed) rather than the Subsonic client-name parameter `c`
   (which remains visible in `params`).
6. **Scope**: confirm all HTTP requests (including `/health` and
   `/metrics`, proposed and consistent with the existing access middleware)
   rather than `/rest/*` only, given that `/metrics` scrapes can add lines.
