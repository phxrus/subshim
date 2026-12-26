# ADR-0030: Prometheus application metrics (1.5.0 B9)

Status: Accepted
Date: 2026-12-26
Deciders: owner
Related: milestone 1.5.0 plan B9; docs/adr/0029-circuit-breaker.md (B9 hook);
docs/adr/0004-sqlite-storage.md; docs/adr/0030 implementation split B9a/B9b.

## Context

Milestone 1.5.0 adds reliability and operations features (download validation/sweep,
circuit breaker, singleflight, generic negative cache, plugin sync/container image).
Today `GET <observability.metrics_path>` (default `/metrics`) is enabled by
`observability.metrics_enabled` (default `true`) and serves only the
`prometheus_client` default Python/process/GC collectors. There are no
Subshim-specific application metrics; operators rely on structured JSON logs,
`/health` and SQLite inspection. `docs/configuration.md` documents this as a
metrics gap and requires an ADR before adding application metrics.

Constraints:
- No new runtime dependencies: `prometheus_client` is already a core dependency.
- `GET /health` and `/metrics` stay unauthenticated read-only endpoints.
- Defaults preserve current behavior: metrics enabled and path `/metrics` by default;
  no new configuration keys are introduced.
- Metrics must not expose secrets, file paths, track/user IDs, raw request URLs or
  other high-cardinality values.
- Instrumentation must never change behavior or break a request if metric collection
  or exposition fails; core service/provider contracts and plugin_api v1.0 are
  unchanged.

## Decision

### 1. Registry and endpoint

- Introduce a small application metrics registry module in core (proposed
  `src/subshim/core/metrics.py`) using an explicit `CollectorRegistry` owned by the
  application, not the global default registry. Preserve the existing
  `prometheus_client` default collectors (Python runtime, process, GC) in the
  exposition output, and combine them with the Subshim collectors in one registry
  (or an equivalent explicit custom registry) to avoid duplicate/global-state
  surprises in tests and multiple app instances.
- Use a single metrics facade with a no-op implementation/short-circuit when
  `observability.metrics_enabled` is false. Registration and hooks must be cheap and
  exception-safe (metrics failure is logged at debug/warning and never fails the
  request or startup).
- Reuse existing `observability.metrics_enabled` (default `true`) and
  `observability.metrics_path` (default `/metrics`). No new keys. When
  `observability.metrics_enabled` is `false`, the configured metrics endpoint returns
  HTTP 404 (`/metrics` must not expose collectors), while service behavior is
  otherwise unchanged. Default collectors remain visible when enabled; existing
  process/platform metric names and content type stay compatible.
- Tests must create fresh registries/reset collectors so metrics state does not leak
  between tests or app instances.

### 2. Metric families (initial contract)

All families use the `subshim_` prefix, Prometheus text exposition, base units
(seconds, bytes), counters with `_total`, gauges without suffix, histograms with
`_seconds`/`_bytes`. Names and labels below are the frozen contract for B9;
additional families require an ADR amendment. B9a implements the registry/endpoint
plus HTTP, provider and download families; B9b adds breaker, singleflight, cache,
plugin and upstream-state families after the B9a registry lands.

| Family | Type | Labels | Meaning |
|---|---|---|---|
| `subshim_http_requests_total` | counter | `method`, `route`, `status` | HTTP responses by method, matched route template, status code. |
| `subshim_http_request_duration_seconds` | histogram | `method`, `route` | HTTP request duration (excluding metrics endpoint itself to avoid self-observation noise? no — instrument all routes except the metrics endpoint itself). |
| `subshim_provider_requests_total` | counter | `provider`, `operation`, `outcome` | Upstream provider calls by provider ID, allowlisted operation, outcome (`success`, `error`, `timeout`, `circuit_open`, `cancelled`). |
| `subshim_provider_request_duration_seconds` | histogram | `provider`, `operation` | Upstream provider call duration. |
| `subshim_downloads_total` | counter | `result` | Download terminal outcomes (`promoted`, `failed`, `refused_space`, `validation_failed`, `cancelled`). |
| `subshim_download_failures_total` | counter | `reason` | Download failures by bounded reason enum. |
| `subshim_downloaded_bytes_total` | counter | `result` | Bytes downloaded (promoted/failed as bounded result). |
| `subshim_downloads_active` | gauge | — | Active downloads currently in progress. |
| `subshim_downloads_swept_total` | counter | `kind` | Orphan temp files swept by kind (`.part`, `.tagging`). |
| `subshim_circuit_breaker_transitions_total` | counter | `provider`, `upstream_host`, `from`, `to` | Breaker state transitions (`closed`, `open`, `half_open`). |
| `subshim_circuit_breaker_state` | gauge | `provider`, `upstream_host` | Current state (0 closed, 1 open, 2 half_open). |
| `subshim_singleflight_coalesced_total` | counter | `operation` | Concurrent identical metadata calls coalesced by singleflight. |
| `subshim_cache_hits_total` | counter | `cache`, `operation` | Cache hits by cache (`negative`, `metadata`, `cover`, ...) and operation/key class. |
| `subshim_cache_misses_total` | counter | `cache`, `operation` | Cache misses by cache and operation/key class. |
| `subshim_negative_cache_entries` | gauge | — | Current negative-cache entry count (bounded by max_entries). |
| `subshim_plugins_loaded` | gauge | `group`, `state` | Number of discovered plugins by group (`provider`, `enricher`) and load state (`loaded`, `failed`, `skipped`). |
| `subshim_plugin_load_total` | counter | `group`, `state` | Plugin load outcomes (loaded/failed/skipped). |
| `subshim_upstream_state` | gauge | `provider`, `upstream_host` | Upstream availability state derived from breaker state (1 available/closed/half_open, 0 open). |

Notes:
- `route` is the FastAPI matched route template (e.g. `/rest/{endpoint}`,
  `/api/v1/...`), never the raw path, query string or path parameters. Unmatched
  routes use a fixed `unmatched` label value.
- `provider` is the registered provider ID (bounded set); `upstream_host` is the
  normalized host from ADR-0029 and is omitted/`""` for local providers; `operation`
  is a bounded operation enum from the metadata allowlist/known provider operations,
  never a free-form name/URL.
- `outcome`, `result`, `reason`, `state`, `cache`, `kind`, `group`, `from`, `to` are
  closed enumerations. `status` is a 3-digit HTTP status code (bounded to 100-599,
  otherwise `other`).
- No metric may use raw request paths, query parameters, track/album/artist IDs,
  user/client names, file paths, exception messages, secrets or token values as
  labels. Any new label requires an ADR amendment or a bounded enum review.
- Histograms use Prometheus defaults or explicitly documented buckets suitable for
  sub-second to tens-of-seconds provider/download latencies; buckets are part of the
  contract and documented.
- HTTP duration excludes the `/metrics` scrape endpoint itself to avoid scrape-loop
  self-observation; HTTP request counters still count only instrumented app routes.
- Download active gauge is incremented/decremented with correct terminal handling;
  swept counter increments per file kind after successful orphan sweep.
- B5 circuit-breaker fast-fail increments provider outcome `circuit_open` and breaker
  transition/state metrics without populating negative cache (B3 contract).

### 3. Instrumentation points and split

- B9a (first PR): registry/facade + `/metrics` endpoint preserving default collectors
  + disabled -> 404; HTTP middleware (route template/status/duration); provider
  call instrumentation (provider/operation/outcome/duration, including B5
  `CircuitOpenError` outcome); download terminal/active/bytes/swept instrumentation.
  Update docs metrics table (remove "Metrics gap"), architecture/security wording,
  CHANGELOG; add tests for endpoint enabled/disabled 404, default collectors
  presence, labels/cardinality, no secrets/raw paths, concurrency and failure
  isolation.
- B9b (second PR, after B9a merge): breaker transitions/state, singleflight
  coalesced, cache hits/misses/negative entries, plugin load metrics/upstream state
  (reusing B9a registry/facade and ADR-0029/0030 hooks). Update docs table/tests.
- No service/provider contract changes; hooks are optional/no-op and must not change
  existing behavior, logs or error envelopes. Plugin metrics must not import or
  change plugin_api v1.0 contracts.

### 4. Compatibility and operations

- Existing `/metrics` endpoint behavior (enabled by default, path configurable,
  unauthenticated) is preserved; only additive metric families are introduced.
- Existing default process/Python/GC collectors remain; if any default collector is
  removed, that is a breaking change requiring owner approval.
- Metrics exposition must remain O(1) in label cardinality for normal operation;
  cardinality is bounded by registered routes, providers, operations, enums and
  plugins.
- Docs add a metric contract table (name, type, labels, meaning) and note that
  `/metrics` is unauthenticated; update `docs/security.md` wording that currently
  says `/metrics` exposes only default collectors.
- Rollback: set `observability.metrics_enabled: false` (endpoint 404) or revert the
  additive instrumentation PRs; no data migration is required.

## Consequences

- Operators get actionable Prometheus metrics covering HTTP, providers, downloads,
  breaker, singleflight, cache and plugins without new dependencies or config keys.
- Slight request-path overhead from instrumentation; kept bounded and exception-safe.
- Test isolation must manage custom registries; docs and security wording change to
  reflect new unauthenticated application metrics.
- B9 implementation is split into B9a and B9b to keep PR scope reviewable; both must
  follow this ADR.

## Alternatives considered

- Global default registry and ad-hoc `Counter`/`Histogram` calls in services:
  rejected (test leakage, hidden global state, hard to disable/no-op).
- New metrics configuration keys or separate metrics server/port: rejected for
  1.5.0 (reuse existing metrics_enabled/metrics_path; additive endpoint).
- Broad labels for raw paths/IDs/provider names from requests: rejected due
  unbounded cardinality and secret leakage risk.
