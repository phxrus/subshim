#!/usr/bin/env python3
"""Performance benchmarks for subshim against the LocalProvider (no network).

Measures, in a single Python process, against ``subshim.providers.local.LocalProvider``:

* search latency (p50 / p95 / p99)  — target p95 < 200 ms
* throughput (requests/sec) for search / get_album / get_track
* idle RSS of this process (target < 200 MB) — the provider runs in-process,
  so this is the benchmark process RSS, not a detached ``subshim serve`` process;
  see the note below for measuring a real server process
* load test: 10 concurrent ``open_stream`` calls — success rate + latency

All numbers are environment-dependent (CPU, disk, Python version, library load
time). This script prints them and exits non-zero only when a target is missed.

Usage::

    uv run python scripts/benchmark.py

The command prints a human-readable summary and a machine-readable JSON block
prefixed with ``JSON:`` on the last line.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import pathlib
import sys
import tempfile
import time
from typing import Any

from subshim.providers.local.provider import LocalProvider

# Targets (from the 1.0.0 performance spec).
SEARCH_P95_TARGET_MS = 200.0
IDLE_RSS_TARGET_MB = 200.0
LOAD_CONCURRENCY = 10
LOAD_SUCCESS_TARGET = 1.0  # 100 % of concurrent streams must succeed

TRACK_COUNT = 200  # tracks synthesized in the temp music folder
SEARCH_RUNS = 200  # search calls for the latency sample
THROUGHPUT_RUNS = 200  # calls per timed throughput measurement


def percentile(sorted_values: list[float], q: float) -> float:
    """Linear-interpolation percentile (0..100) of a sorted list."""
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    k = (len(sorted_values) - 1) * (q / 100.0)
    f = int(k)
    c = min(f + 1, len(sorted_values) - 1)
    if f == c:
        return sorted_values[f]
    d0 = sorted_values[f] * (c - k)
    d1 = sorted_values[c] * (k - f)
    return d0 + d1


def idle_rss_mb() -> float | None:
    """Resident set size of this process in MiB, or None when unavailable."""
    try:
        with pathlib.Path("/proc/self/status").open("r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    # "VmRSS:   12345 kB"
                    parts = line.split()
                    return int(parts[1]) / 1024.0
    except (OSError, ValueError, IndexError):
        pass
    return None


def make_music_folder(root: pathlib.Path, count: int) -> list[str]:
    """Write ``count`` audio files and return their relative paths.

    Files are small, untagged MP3s so the provider falls back to filename tags
    quickly (no mutagen tag parse of real metadata). Each file lives in its own
    artist/album dir so every track maps to a distinct album.
    """
    rel_paths: list[str] = []
    for i in range(count):
        artist = f"Artist{i // 50}"
        album = f"Album{i // 10}"
        rel = pathlib.PurePosixPath(artist, album, f"{i:04d} track.mp3")
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"\x00" * 1024)
        rel_paths.append(rel.as_posix())
    return rel_paths


async def bench_search(
    provider: LocalProvider, tracks: list[str], runs: int
) -> dict[str, Any]:
    """Search latency sample (p50 / p95 / p99 in ms)."""
    latencies: list[float] = []
    query = tracks[len(tracks) // 2].split("/")[-1].replace(" track", "")
    for _ in range(runs):
        start = time.perf_counter()
        await provider.search(query, limit=20)
        latencies.append((time.perf_counter() - start) * 1000.0)
    ordered = sorted(latencies)
    return {
        "query": query,
        "runs": runs,
        "p50_ms": round(percentile(ordered, 50), 3),
        "p95_ms": round(percentile(ordered, 95), 3),
        "p99_ms": round(percentile(ordered, 99), 3),
        "max_ms": round(ordered[-1], 3),
    }


async def bench_throughput(
    provider: LocalProvider, track_ids: list[str], album_ids: list[str], runs: int
) -> dict[str, Any]:
    """Requests/sec for search / get_album / get_track."""
    results: dict[str, Any] = {}

    async def timed(name: str, coro_factory: Any) -> None:
        start = time.perf_counter()
        for _ in range(runs):
            await coro_factory()
        elapsed = time.perf_counter() - start
        results[name] = {
            "runs": runs,
            "elapsed_s": round(elapsed, 4),
            "req_per_sec": round(runs / elapsed, 2) if elapsed > 0 else 0.0,
        }

    await timed("search", lambda: provider.search("track", limit=20))
    await timed(
        "get_track",
        lambda: provider.get_track(track_ids[len(track_ids) // 2]),
    )
    await timed(
        "get_album",
        lambda: provider.get_album(album_ids[len(album_ids) // 2]),
    )
    return results


async def bench_load(
    provider: LocalProvider, track_ids: list[str], concurrency: int
) -> dict[str, Any]:
    """``concurrency`` concurrent open_stream calls; success rate + latency."""
    track_id = track_ids[len(track_ids) // 2]

    async def one() -> tuple[bool, float]:
        start = time.perf_counter()
        ok = False
        try:
            handle = await provider.open_stream(track_id)
            async for _ in handle:
                pass
            ok = True
        except Exception:  # noqa: BLE001 - a load test records failures, not crashes
            ok = False
        return ok, (time.perf_counter() - start) * 1000.0

    results = await asyncio.gather(*(one() for _ in range(concurrency)))
    latencies = sorted(ms for _ok, ms in results)
    successes = sum(1 for ok, _ in results if ok)
    return {
        "concurrency": concurrency,
        "successes": successes,
        "success_rate": round(successes / concurrency, 4),
        "p50_ms": round(percentile(latencies, 50), 3),
        "p95_ms": round(percentile(latencies, 95), 3),
        "p99_ms": round(percentile(latencies, 99), 3),
    }


async def run(args: argparse.Namespace) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="subshim-bench-") as tmp:
        root = pathlib.Path(tmp) / "music"
        rel_paths = make_music_folder(root, args.tracks)

        provider = LocalProvider({"url": str(root)})
        await provider.search("track", limit=1)  # force index build

        track_ids = [f"local:{rel}" for rel in rel_paths]
        # album id = "local:<artist>/<album>" (directory of the track)
        album_ids = sorted(
            {
                f"local:{pathlib.PurePosixPath(rel).parent.as_posix()}"
                for rel in rel_paths
            }
        )

        search = await bench_search(provider, rel_paths, args.search_runs)
        throughput = await bench_throughput(
            provider, track_ids, list(album_ids), args.throughput_runs
        )
        load = await bench_load(provider, track_ids, args.concurrency)

        rss = idle_rss_mb()
        await provider.close()

    summary: dict[str, Any] = {
        "search": search,
        "throughput": throughput,
        "load": load,
        "idle_rss_mb": round(rss, 2) if rss is not None else None,
        "idle_rss_target_mb": IDLE_RSS_TARGET_MB,
        "track_count": args.tracks,
        "platform": sys.platform,
    }

    # Pass/fail vs targets (all environment-dependent).
    checks: list[dict[str, Any]] = []
    p95 = search["p95_ms"]
    checks.append(
        {
            "name": "search p95 < 200 ms",
            "value_ms": p95,
            "target_ms": SEARCH_P95_TARGET_MS,
            "pass": p95 < SEARCH_P95_TARGET_MS,
        }
    )
    if rss is not None:
        checks.append(
            {
                "name": "idle RSS < 200 MB",
                "value_mb": rss,
                "target_mb": IDLE_RSS_TARGET_MB,
                "pass": rss < IDLE_RSS_TARGET_MB,
            }
        )
        checks.append(
            {
                "name": "idle RSS measurable",
                "value_mb": rss,
                "pass": True,
            }
        )
    else:
        checks.append(
            {
                "name": "idle RSS measurable",
                "pass": False,
                "note": "/proc/self/status unavailable (non-Linux)",
            }
        )
    checks.append(
        {
            "name": "load success 100 %",
            "value": load["success_rate"],
            "target": LOAD_SUCCESS_TARGET,
            "pass": load["success_rate"] >= LOAD_SUCCESS_TARGET,
        }
    )
    summary["checks"] = checks
    summary["all_pass"] = all(c.get("pass", False) for c in checks)
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="subshim performance benchmarks")
    parser.add_argument("--tracks", type=int, default=TRACK_COUNT)
    parser.add_argument("--search-runs", type=int, default=SEARCH_RUNS)
    parser.add_argument("--throughput-runs", type=int, default=THROUGHPUT_RUNS)
    parser.add_argument("--concurrency", type=int, default=LOAD_CONCURRENCY)
    args = parser.parse_args()

    summary = asyncio.run(run(args))

    print("=== subshim performance benchmarks (LocalProvider, no network) ===")
    print(f"track_count={summary['track_count']} platform={summary['platform']}")
    s = summary["search"]
    print(
        f"search latency: p50={s['p50_ms']} ms p95={s['p95_ms']} ms "
        f"p99={s['p99_ms']} ms max={s['max_ms']} ms (runs={s['runs']})"
    )
    t = summary["throughput"]
    for name in ("search", "get_track", "get_album"):
        row = t[name]
        print(
            f"throughput {name}: {row['req_per_sec']} req/s "
            f"({row['runs']} runs in {row['elapsed_s']} s)"
        )
    rss = summary["idle_rss_mb"]
    print(
        f"idle RSS: {rss} MB (target < {IDLE_RSS_TARGET_MB} MB)"
        if rss is not None
        else "idle RSS: not measurable on this platform"
    )
    load_result = summary["load"]
    print(
        f"load ({load_result['concurrency']} concurrent open_stream): "
        f"success={load_result['successes']}/{load_result['concurrency']} "
        f"({load_result['success_rate'] * 100:.1f}%) p50={load_result['p50_ms']} ms "
        f"p95={load_result['p95_ms']} ms p99={load_result['p99_ms']} ms"
    )
    print("=== checks ===")
    for c in summary["checks"]:
        status = "PASS" if c.get("pass") else "FAIL"
        print(f"  [{status}] {c['name']}")
    print(f"JSON: {json.dumps(summary)}")
    return 0 if summary["all_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
