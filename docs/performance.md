# Performance benchmarks

Subshim performance targets for the 1.0.0 release, how to run the benchmark,
and the numbers measured on this dev host.

## Targets

| Metric | Target | Environment-dependent? |
|---|---|---|
| Search latency p95 | < 200 ms | Yes |
| Search latency p50 / p99 | reported, no fixed target | Yes |
| Throughput (search / get_album / get_track) | reported, no fixed target | Yes |
| Idle RSS | < 200 MB | Yes |
| Load: 10 concurrent `open_stream` | 100 % success rate | Yes |

All numbers below are **environment-dependent** (CPU, disk, Python version,
library load time, container load). They are a snapshot, not a contract.

## Measured on this host

Measured 2026-12-20, dev host: 16 vCPU, 30 GiB, Linux container,
Python 3.12.14 (venv), `scripts/benchmark.py` defaults
(200 tracks, 200 search runs, 200 throughput runs, 10 concurrent streams).

| Metric | Measured | Target | Status |
|---|---|---|---|
| Search p50 | 0.029 ms | — | — |
| Search p95 | 0.045 ms | < 200 ms | PASS |
| Search p99 | 0.052 ms | — | — |
| Throughput search | 544,791 req/s | — | — |
| Throughput get_track | 2,066,333 req/s | — | — |
| Throughput get_album | 1,758,070 req/s | — | — |
| Idle RSS | 37.3 MB | < 200 MB | PASS |
| Load success (10 concurrent) | 10/10 (100 %) | 100 % | PASS |
| Load p50 / p95 / p99 | 0.841 / 1.479 / 1.502 ms | — | — |

All four checks pass (`all_pass: true`).

## How to run

The benchmark runs against `LocalProvider` (a temp music folder, no network)
and prints a human-readable summary plus a machine-readable JSON block on the
last line, prefixed with `JSON:`.

```bash
uv run python scripts/benchmark.py
```

Options:

| Option | Default | Meaning |
|---|---|---|
| `--tracks` | 200 | Tracks synthesized in the temp music folder |
| `--search-runs` | 200 | Search calls for the latency sample |
| `--throughput-runs` | 200 | Calls per timed throughput measurement |
| `--concurrency` | 10 | Concurrent `open_stream` calls in the load test |

Example with a larger library:

```bash
uv run python scripts/benchmark.py --tracks 1000 --search-runs 500
```

### What is measured

The script instantiates `LocalProvider` directly (in-process, no `subshim
serve`, no network), builds its index once, then times:

* **Search latency** — repeated `provider.search(...)` calls; p50/p95/p99 in ms.
* **Throughput** — timed runs of `search` / `get_track` / `get_album`,
  reported as requests/sec.
* **Idle RSS** — `VmRSS` from `/proc/self/status` (Linux only), reported in MB.
  Because the provider runs in-process, this is the benchmark process RSS,
  not a detached `subshim serve` process. To measure a real server process
  instead, start `uv run subshim serve --config <config>` and read its
  `VmRSS` from `/proc/<pid>/status` while idle.

### What is not measured here

There is no detached server lifecycle in this benchmark (no `subshim serve`
subprocess, no HTTP round-trips). The load test measures 10 concurrent
`open_stream` calls against `LocalProvider` directly — success rate plus
latency — rather than HTTP load against a running server. To add HTTP-level
load, point an HTTP client at a running `subshim serve` and time
`/rest/search` / `/rest/stream` calls; that command is intentionally out of
scope for this script.

## CI

`.github/workflows/benchmark.yml` runs the script on every push and PR with
`continue-on-error: true`, so it is visible but non-blocking. It posts a
summary of the measured numbers; no threshold gates CI.
