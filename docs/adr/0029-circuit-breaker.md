# ADR-0029: Per-upstream circuit breaker

Status: Accepted

Date: 2026-12-25

## Context

Subshim fans metadata/search requests out to configured providers (ADR-0007)
and relays unknown endpoints to a Subsonic upstream (ADR-0013). When one
provider or upstream host is down, slow, or returning 5xx, every client request
keeps paying the timeout and error handling instead of failing fast. A circuit
breaker stops hammering a failing upstream, fails fast while it is known bad,
and probes for recovery without waiting indefinitely.

The breaker must fit existing provider selection and relay semantics:

- ADR-0007: IDs carry the provider prefix; streams/downloads/cover art route by
  ID prefix with no cross-provider failover; search fans out in configured
  order and partial failure is not an error when at least one provider
  succeeds.
- ADR-0013: relay passthrough preserves method, query, body, status and headers
  when the upstream is reachable.
- ADR-0025: enrichers have their own failure isolation (backoff, rate-limit
  queue); they are outside the breaker.

## Decision

1. **Scope** — wrap all MusicProvider and relay upstream calls that can incur
   upstream transport failures: metadata, stream, download, cover art, other
   provider-ID calls, relay calls, and gateway-mode upstream ping (ADR-0013
   §2). Exclude enricher calls (ADR-0025). A local-only provider (no upstream
   host) keeps the empty-host breaker, never raises counted failures and never
   opens. Positive and negative metadata-cache hits and singleflight followers
   bypass breaker admission (see §6).
2. **Granularity and host normalization** — one in-memory breaker per
   `(provider_id, upstream_host)`. `upstream_host` is derived only from the
   configured provider base URL / relay upstream field (never redirect targets
   or per-request hosts): lowercase hostname, strip trailing dot, IPv6 bracketed,
   omit the scheme's default port and include a non-default port as `:port`.
   Same host under two provider ids = two independent breakers. When relay
   targets the configured Subsonic upstream, it uses that upstream provider's
   `(provider_id, upstream_host)` key and shares its breaker.
3. **States** — each breaker is `closed`, `open` or `half_open`.
   - `closed`: calls pass through; counted failures increment the consecutive
     counter (§4); counted success resets it to zero; neutral outcomes do not
     change it.
   - `open`: calls affected by this breaker fail fast without network I/O
     until `cooldown_seconds` has elapsed on the monotonic clock
     (`elapsed >= cooldown_seconds`), then the breaker becomes `half_open`.
   - `half_open`: exactly one probe call is admitted in flight (fixed maximum
     1, no config key). Concurrent calls while the probe is in flight fail
     fast as if open. A counted failure reopens the breaker for a full
     cooldown; a counted success closes it and resets the counter.
4. **Three-way outcome taxonomy** — every wrapped call is classified once:
   - **Counted failure**: connect/transport errors, upstream timeouts up to
     response headers (connect/read-before-headers including the provider-level
     request timeout), and HTTP 5xx responses (500–599).
   - **Counted success**: a completed upstream response with status < 500
     (including 4xx, 429 and 206 Partial Content) arriving at headers.
   - **Neutral**: no increment and no reset. Includes client disconnect /
     cancellation / deadline, local validation or configuration errors, local
     disk errors (including min_free_bytes), content-validation failures,
     negative- and positive-cache hits, singleflight followers, and anything
     that happens after upstream response headers (client abort mid-body, body
     read error while streaming, Range/206 body transfer cancellation).
   The outcome is recorded exactly once at the counting point: when upstream
   response status/headers arrive, or when connect/read-before-headers fails
   with transport error/timeout. After headers, a stream is already counted as
   counted success (status < 500) and all later events are neutral. A 206
   response counts as success.
5. **Threshold and transitions** — `failure_threshold` consecutive counted
   failures in `closed` opens the breaker and resets the in-memory consecutive
   counter. Concurrent failures crossing the threshold perform exactly one
   transition and emit exactly one open log/transition event. A late in-flight
   completion admitted while closed that arrives after the breaker opened is
   neutral for state (it must not reset/close the open breaker); only the
   half-open probe outcome changes `half_open` state. If the probe is
   cancelled, disconnected or its waiter disappears before any outcome, release
   the probe slot and remain `half_open` (neutral). A probe timeout is a
   counted failure and reopens the breaker.
6. **Behavior when open** — fail-fast responses use the existing Subsonic
   error envelope (`status="failed"`, HTTP 200) and the existing generic
   upstream-failure code `0`; no new error code is introduced.
   - Direct provider-addressed calls (track/album/artist/stream/download/cover
     and other provider-ID calls) fail fast with `SubsonicError(code=0,
     message="Upstream temporarily unavailable")` (HTTP 200). For cover art,
     code 0 stays HTTP 200 (the existing code-70 HTTP 404 special case is not
     used); for stream/download, the existing media error handler preserves
     the recognized Subsonic error verbatim at HTTP 200. No cross-provider
     failover (ADR-0007 §6), no HTTP 500.
   - Search/fan-out calls skip open breakers as failed providers preserving
     configuration priority; if at least one other provider succeeds, the
     existing partial-failure response (`status="ok"` with available results)
     is returned; if every candidate fails or is open, preserve the existing
     `ProviderUnavailableError` mapping: code 0, message
     `"No search provider available"`, HTTP 200.
   - Relay calls (ADR-0013) fail fast with code 0, message
     `"Upstream service unavailable"`, HTTP 200 while the relay breaker is
     open; when closed/half-open, relay passthrough bytes and headers remain
     unchanged. A relayed 4xx response is passed through unchanged and counted
     as success. The relay special cases `getArtistInfo2` and `getTopSongs`
     keep their existing degraded empty `status="ok"` response while open
     (no upstream call), matching their unreachable/5xx handling.
   - Ordering with caching/coalescing: positive and negative cache hits return
     before breaker admission and never touch the breaker; B4 singleflight
     coalesces in-flight calls around breaker admission, so one coalesced call
     performs at most one breaker admission/probe and its outcome (counted
     success/failure or neutral) is delivered to all waiters. Followers are
     neutral for breaker state.
7. **State storage and lifecycle** — state is in-memory per process, created
   lazily per configured `(provider_id, upstream_host)`, bounded by configured
   providers/hosts, not persisted and not shared across workers (each process
   has its own breaker and cooldown/threshold). Process restart, provider
   removal or config reload drops old entries back to `closed`.
   `circuit_breaker.enabled: false` creates no state, counts nothing, emits no
   transition/log, and preserves pre-1.5.0 behavior.
8. **Configuration (frozen keys, env `SUBSHIM_CIRCUIT_BREAKER__*`)**:
   - `circuit_breaker.enabled` bool, default `true`; `false` disables counting
     and fail-fast entirely.
   - `circuit_breaker.failure_threshold` int, default `5`; validation >= 1.
   - `circuit_breaker.cooldown_seconds` float, default `30.0`; validation > 0.
   - No additional key for half-open probe count (fixed at 1).
   - Document the changed default (breaker enabled) and how to disable it.
9. **Logs and B9 hook (frozen vocabulary)** —
   - Log event `circuit_open` once on each transition to `open` and
     `circuit_recovered` once on each transition to `closed`; fields:
     `provider`, `host`, `failure_count`, `cooldown_seconds`,
     `retry_after_seconds`. No credentials or secret-bearing URLs. Half-open
     transitions need no separate log event.
   - A transition hook is called once per actual transition with
     `from`, `to`, `provider`, `host` (covering `closed->open`,
     `open->half_open`, `half_open->open`, `half_open->closed`), plus a
     fast-fail counter/hook for B9 metrics mapping. No Prometheus code in B5.
10. **Contracts** — no `MusicProvider` ABC change, no `plugin_api` version
    bump, no `/rest/*` response-shape change, no new runtime dependency.
    Monotonic clock is injectable for deterministic mock-clock tests.
    Timeout classification: only upstream connect/read-before-headers timeouts
    and provider-level request timeouts count; client-side deadline/cancel is
    neutral. Rate limiting (429 / Retry-After) is out of scope for B5 and must
    not open the breaker.

## Tests / verification

- Mock-clock unit tests: closed -> open at threshold, reset on counted success,
  neutral outcomes leave the counter unchanged, fail-fast with no network call
  while open, cooldown expiry to half-open, exactly one half-open probe
  (concurrent calls fail fast), probe failure reopens for another cooldown,
  probe success closes and resets, recovered event once, cancelled probe
  releases the slot and stays half-open, probe timeout reopens.
- Failure classification tests: transport/timeout/5xx count; 4xx/429/206 and
  any post-headers outcome do not; mid-stream body error/client abort is
  neutral; local validation/config/disk/content-validation errors are neutral.
- Race tests: concurrent failures at threshold produce one transition/log;
  late success after open does not close the open breaker; enabled=false is a
  no-op; same host under two provider ids is independent; config reload drops
  old host state; gateway-mode upstream ping is wrapped; enricher calls are not
  wrapped; positive/negative cache hits and singleflight followers bypass or
  remain neutral.
- Integration tests: search skips open provider (partial results if another
  succeeds, Subsonic error if all open/fail), direct-ID calls fail fast with
  Subsonic envelope (no 500), relay passthrough unchanged when closed and
  fail-fast when open, B4 singleflight ordering, B9 transition-hook calls once
  per transition.
- Config validation key paths for threshold/cooldown; docs
  (`docs/configuration.md`, `docs/architecture.md`) and CHANGELOG migration
  note.

## Alternatives considered

- A single global breaker: too coarse; one failing provider must not open
  circuit for healthy providers or search fan-out.
- Time-window failure rate: more parameters and tuning; consecutive failures
  with a fixed threshold matches the scope and is deterministic.
- Multiple half-open probes or waiting on one probe: adds concurrency and
  head-of-line blocking; singleflight already coalesces identical metadata
  requests, and one probe avoids a thundering herd.
- Counting 4xx as failures: client/auth/not-found/rate-limit responses are
  normal upstream behavior and must not disable a provider; 429 handling is out
  of scope.
- Wrapping enrichers: they already have their own failure isolation (ADR-0025).

## Consequences

- A failing provider stops consuming per-request timeouts after the threshold
  and recovers with one probe after cooldown.
- While open, calls to that provider fail fast with standard Subsonic errors;
  search stays available through other providers per ADR-0007. While a
  higher-priority provider is open, its duplicate may be served from a
  lower-priority provider's ID; this is acceptable under ADR-0007 §6 (no
  failover) and must not be "fixed" later.
- State is per process, so multi-worker deployments have independent breakers;
  restarts reset open breakers to closed.
- Operators can disable the breaker (`circuit_breaker.enabled: false`) to keep
  old behavior; default behavior changes in 1.5.0 and is documented.
- B5 implementation must land after this ADR is Accepted.
