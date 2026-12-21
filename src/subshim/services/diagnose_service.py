"""Read-only diagnose service for ``subshim diagnose``.

Business logic for two diagnose modes:

* Self-check (no argument): imports, config, entry points, testkit
  importability, conformance command name.
* Per-track check (``subshim diagnose <track_id>``): ordered checks against a
  fixture DB plus a local file; each check is pass/fail/skip + reason. Skip
  never fails; a non-zero exit code is only returned on a hard fail.

Nothing here mutates anything.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal


@dataclass(frozen=True)
class SelfCheckResult:
    """Result of one self-check item."""

    name: str
    status: Literal["pass", "skip", "fail"]
    detail: str


@dataclass(frozen=True)
class DiagnoseResult:
    """Full ``subshim diagnose`` payload (self-check mode)."""

    checks: list[SelfCheckResult]
    all_pass: bool


@dataclass(frozen=True)
class TrackCheck:
    """One ordered per-track check."""

    name: str
    status: Literal["pass", "skip", "fail"]
    reason: str | None = None


@dataclass(frozen=True)
class DiagnoseTrackResult:
    """Full ``subshim diagnose <track_id>`` payload."""

    track_id: str
    checks: list[TrackCheck]
    all_pass: bool


def self_check(config_path: Path | None = None) -> DiagnoseResult:
    """Run the CLI self-check (read-only).

    ``config_path`` lets another adapter (for example the MCP server) point the
    config check at the same file it serves from; None keeps the CLI default
    discovery.
    """
    checks: list[SelfCheckResult] = []

    # 1. config
    try:
        from subshim.core.config import get_settings, load_config

        load_config(config_path)
        get_settings()
        checks.append(SelfCheckResult("config", "pass", "config loaded"))
    except Exception as exc:  # noqa: BLE001 - surface any config failure
        checks.append(SelfCheckResult("config", "fail", f"config not loadable: {exc}"))

    # 2. testkit importability
    try:
        import subshim.testkit  # noqa: F401

        checks.append(SelfCheckResult("testkit", "pass", "imports ok"))
    except ImportError as exc:
        checks.append(SelfCheckResult("testkit", "fail", f"import failed: {exc}"))

    # 3. conformance command name (the testkit ships conformance via pytest11)
    try:
        from subshim.testkit.conformance_plugin import CONFORMANCE_MODULE

        checks.append(
            SelfCheckResult(
                "conformance-command",
                "pass",
                f"conformance module {CONFORMANCE_MODULE}",
            )
        )
    except ImportError as exc:
        checks.append(
            SelfCheckResult(
                "conformance-command",
                "fail",
                f"subshim.testkit.conformance: {exc}",
            )
        )

    # 4. entry points
    try:
        import importlib.metadata

        eps = list(importlib.metadata.entry_points(group="subshim.providers"))
        checks.append(
            SelfCheckResult(
                "entry-points",
                "pass",
                f"{len(eps)} provider entry point(s) discovered",
            )
        )
    except Exception as exc:  # noqa: BLE001 - never crash the self-check
        checks.append(
            SelfCheckResult("entry-points", "fail", f"entry point scan failed: {exc}")
        )

    all_pass = all(check.status == "pass" for check in checks)
    return DiagnoseResult(checks=checks, all_pass=all_pass)


def track_checks(
    track_id: str,
    *,
    db_path: Path | None = None,
    local_path: Path | None = None,
) -> DiagnoseTrackResult:
    """Run ordered per-track checks against fixture DB + local file.

    Skip never fails: a check that cannot be performed is reported as ``skip``
    with a reason, not as a failure. A non-zero exit code is only returned when
    any check is ``fail``.
    """
    checks: list[TrackCheck] = []

    # 1. fixture DB present
    db_ok = False
    if db_path is not None and Path(db_path).is_file():
        try:
            import sqlite3

            conn = sqlite3.connect(str(db_path))
            try:
                conn.execute("SELECT 1 FROM sqlite_master LIMIT 1")
            finally:
                conn.close()
            db_ok = True
            checks.append(TrackCheck("fixture-db", "pass", None))
        except sqlite3.Error as exc:
            checks.append(
                TrackCheck(
                    "fixture-db",
                    "fail",
                    f"cannot open fixture DB: {exc}",
                )
            )
    else:
        checks.append(
            TrackCheck(
                "fixture-db",
                "skip",
                "fixture DB path missing or not a file",
            )
        )

    # 2. local file present
    local_ok = False
    if local_path is not None and Path(local_path).is_file():
        local_ok = True
        checks.append(TrackCheck("local-file", "pass", None))
    else:
        checks.append(
            TrackCheck(
                "local-file",
                "skip",
                "local file path missing or not a file",
            )
        )

    # 3. DB lookup for the track (only if fixture DB present)
    if db_ok:
        try:
            import sqlite3

            conn = sqlite3.connect(str(db_path))
            try:
                row = conn.execute(
                    "SELECT 1 FROM tracks WHERE external_id = ? LIMIT 1",
                    (track_id,),
                ).fetchone()
            finally:
                conn.close()
            if row is not None:
                checks.append(TrackCheck("db-track", "pass", None))
            else:
                checks.append(
                    TrackCheck(
                        "db-track",
                        "skip",
                        f"track {track_id} not present in fixture DB",
                    )
                )
        except sqlite3.Error as exc:
            checks.append(
                TrackCheck("db-track", "fail", f"fixture DB query failed: {exc}")
            )
    else:
        checks.append(TrackCheck("db-track", "skip", "fixture DB unavailable"))

    # 4. local file content (only if local file present)
    if local_ok and local_path is not None:
        try:
            data = local_path.read_bytes()
            checks.append(
                TrackCheck(
                    "local-file-content",
                    "pass",
                    f"{len(data)} bytes",
                )
            )
        except OSError as exc:
            checks.append(
                TrackCheck(
                    "local-file-content",
                    "fail",
                    f"cannot read local file: {exc}",
                )
            )
    else:
        checks.append(
            TrackCheck(
                "local-file-content",
                "skip",
                "local file unavailable",
            )
        )

    all_pass = all(check.status != "fail" for check in checks)
    return DiagnoseTrackResult(track_id=track_id, checks=checks, all_pass=all_pass)
