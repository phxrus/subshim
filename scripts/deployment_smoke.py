#!/usr/bin/env python3
"""Deployment-mode smoke for ADR-0013: real server, real config, local stub."""

from __future__ import annotations

import http.client
import json
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, NoReturn, cast

USER = "smoke-user"
PASS = "smoke-pass"  # noqa: S105 - test fixture, never a real secret
SS = 418  # stub status for relayed requests
SB = b'{"subsonic-response": {"status": "ok", "stub": "relayed"}}'
OK = b'{"subsonic-response": {"status": "ok"}}'
FAILED = b'{"subsonic-response": {"status": "failed", "error": {"code": 40}}}'


def fail(m: str, msg: str) -> NoReturn:
    print(f"SMOKE FAIL [{m}]: {msg}", file=sys.stderr)
    raise SystemExit(1)


def ck(m: str, condition: bool, msg: str) -> None:
    if not condition:
        fail(m, msg)
    print(f"[{m}] OK {msg}")


def get(p: int, path: str, t: float = 10.0) -> tuple[int, bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", p, timeout=t)
    try:
        conn.request("GET", path)
        r = conn.getresponse()
        return r.status, r.read()
    finally:
        conn.close()


def env(m: str, status: int, body: bytes) -> dict[str, Any]:
    ck(m, status == 200, f"HTTP 200 (got {status})")
    try:
        payload: Any = json.loads(body)
    except ValueError:
        fail(m, f"response is not JSON: {body!r}")
    ck(m, isinstance(payload, dict) and "subsonic-response" in payload, "envelope")
    return cast(dict[str, Any], payload["subsonic-response"])


class Stub(BaseHTTPRequestHandler):
    seen: list[tuple[str, dict[str, list[str]], bool]] = []
    lock = threading.Lock()

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        u = urllib.parse.urlsplit(self.path)
        q = urllib.parse.parse_qs(u.query)
        ok = q.get("u") == [USER] and q.get("p") == [PASS]
        with self.lock:
            self.seen.append((u.path, q, ok))
        status, body = 200, OK if ok else FAILED
        if u.path not in ("/ping", "/rest/ping"):
            status, body = SS, SB
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def pinged(pw: str) -> bool:
    with Stub.lock:
        return any(
            p == "/rest/ping" and q.get("u") == [USER] and q.get("p") == [pw]
            for p, q, _ in Stub.seen
        )


def start(config: Path, m: str, p: int) -> subprocess.Popen[str]:
    proc = subprocess.Popen(  # noqa: S603 - fixed interpreter and arguments
        [sys.executable, "-m", "subshim.cli.main", "serve", "-c", str(config)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    for _ in range(150):
        if proc.poll() is not None:
            out = proc.stdout.read() if proc.stdout else ""
            fail(m, f"server exited before /health:\n{out}")
        try:
            if get(p, "/health", 1.0)[0] == 200:
                return proc
        except OSError:
            pass
        time.sleep(0.2)
    proc.terminate()
    fail(m, "server did not become healthy in 30s")


def run_mode(m: str, up: dict[str, Any], p: int) -> None:
    with tempfile.TemporaryDirectory(
        prefix=f"subshim-{m}-", ignore_cleanup_errors=True
    ) as tmp:
        config = Path(tmp) / "config.yaml"
        data = {
            "server": {"host": "127.0.0.1", "port": p, "mode": m},
            "upstreams": [up],
            "clients": [{"username": USER, "password": PASS}],
            "data_dir": tmp,
        }
        config.write_text(json.dumps(data), encoding="utf-8")
        proc = start(config, m, p)
        try:
            (standalone if m == "standalone" else gateway)(m, p)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


def standalone(m: str, p: int) -> None:
    ping = env(m, *get(p, f"/rest/ping?u={USER}&p={PASS}"))
    ck(m, ping.get("status") == "ok", "ping ok")
    anonymous = env(m, *get(p, "/rest/ping"))
    ck(
        m,
        anonymous.get("status") == "failed"
        and (anonymous.get("error") or {}).get("code") == 40,
        "ping requires authentication",
    )
    native = env(m, *get(p, f"/rest/getMusicFolders?u={USER}&p={PASS}"))
    ck(m, native.get("status") == "ok" and "musicFolders" in native, "native ok")
    unknown = env(m, *get(p, f"/rest/unknown?u={USER}&p={PASS}"))
    error = unknown.get("error") or {}
    ck(
        m,
        unknown.get("status") == "failed" and error.get("code") == 0,
        "unknown /rest/*: failed, code 0, not 404",
    )
    ck(
        m,
        error.get("message") == "Endpoint not supported by this server",
        "unknown endpoint carries the ADR message",
    )


def gateway(m: str, p: int) -> None:
    ping = env(m, *get(p, f"/rest/ping?u={USER}&p={PASS}"))
    ck(m, ping.get("status") == "ok", "ping ok")
    native = env(m, *get(p, f"/rest/getMusicFolders?u={USER}&p={PASS}"))
    ok = native.get("status") == "ok" and pinged(PASS)
    ck(m, ok, "valid credentials accepted via the stub upstream")
    unknown = env(m, *get(p, f"/rest/unknown?u={USER}&p={PASS}"))
    ck(
        m,
        unknown.get("status") == "failed"
        and (unknown.get("error") or {}).get("code") in (0, 70),
        "relayed upstream error status becomes a Subsonic envelope",
    )
    rejected = env(m, *get(p, f"/rest/getMusicFolders?u={USER}&p=wrong"))
    ck(
        m,
        rejected.get("status") == "failed"
        and (rejected.get("error") or {}).get("code") == 40
        and pinged("wrong"),
        "invalid credentials rejected with Subsonic code 40",
    )


def main() -> int:
    stub = HTTPServer(("127.0.0.1", 0), Stub)
    threading.Thread(target=stub.serve_forever, daemon=True).start()
    sp = int(stub.server_address[1])
    up = dict(name="stub", type="subsonic", default=True, url=f"http://127.0.0.1:{sp}")
    try:
        with tempfile.TemporaryDirectory(prefix="subshim-music-") as music:
            local = {"name": "local", "type": "local", "url": music}
            run_mode("standalone", local, 18080)
        run_mode("gateway", up, 18081)
    finally:
        stub.shutdown()
        stub.server_close()
    print("SMOKE OK: standalone and gateway deployment modes passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
