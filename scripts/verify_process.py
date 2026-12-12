#!/usr/bin/env python3
"""Meta-check that every process gate is still wired into the repository.

The gates are only real while something checks that they are still wired.
This script asserts the wiring itself, using standard library only, no
network and no project imports, so it can run before dependencies exist.

Each check prints exactly one OK line on success. A failed check prints a
single FAIL line, and the script exits with status 1.
"""

from __future__ import annotations

import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"

_failures: list[str] = []


def ok(message: str) -> None:
    """Print a passing check as one OK line."""
    print(f"OK {message}")


def fail(message: str) -> None:
    """Print a failing check as one FAIL line and remember it."""
    print(f"FAIL {message}")
    _failures.append(message)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _make_targets(text: str) -> dict[str, tuple[list[str], list[str]]]:
    """Return {target: (prerequisites, recipe_lines)} parsed from a Makefile."""
    targets: dict[str, tuple[list[str], list[str]]] = {}
    current: str | None = None
    for raw in text.splitlines():
        if raw.startswith("\t"):
            if current is not None:
                targets[current][1].append(raw.strip())
            continue
        line = raw.split("#", 1)[0].rstrip()
        if not line or line.startswith(" ") or ":" not in line:
            current = None
            continue
        name, _, rest = line.partition(":")
        if not name or "=" in name:
            current = None
            continue
        current = name.strip()
        targets[current] = (rest.split(), [])
    return targets


def _reaches_pytest(
    targets: dict[str, tuple[list[str], list[str]]],
    target: str,
    seen: set[str] | None = None,
) -> bool:
    """Follow Makefile prerequisites and recipes looking for a pytest call."""
    if seen is None:
        seen = set()
    if target in seen or target not in targets:
        return False
    seen.add(target)
    prerequisites, recipe = targets[target]
    if any("pytest" in line for line in recipe):
        return True
    return any(_reaches_pytest(targets, item, seen) for item in prerequisites)


def check_ruff_select() -> None:
    """Check that the ruff lint select keeps the E and F rule families."""
    data = tomllib.loads(_read(ROOT / "pyproject.toml"))
    select = data.get("tool", {}).get("ruff", {}).get("lint", {}).get("select")
    if not isinstance(select, list):
        fail("pyproject.toml has no [tool.ruff.lint] select list")
        return
    codes = {str(code) for code in select}
    missing = [
        required
        for required in ("E", "F")
        if not any(code == required or code.startswith(required) for code in codes)
    ]
    if missing:
        fail(
            "pyproject.toml [tool.ruff.lint] select is missing "
            + ", ".join(missing)
            + f" (got {sorted(codes)})"
        )
        return
    ok("pyproject.toml ruff lint select contains E and F")


def check_make_check_runs_pytest() -> None:
    """Check that `make check` runs pytest directly or via prerequisites."""
    targets = _make_targets(_read(ROOT / "Makefile"))
    if "check" not in targets:
        fail("Makefile has no check target")
        return
    if not _reaches_pytest(targets, "check"):
        fail("Makefile check target does not invoke pytest")
        return
    ok("Makefile check target invokes pytest")


def check_ci_arch_step() -> None:
    """Check that CI still has an arch-check step (string check only)."""
    ci = _read(WORKFLOWS / "ci.yml")
    if "arch-check" not in ci:
        fail(".github/workflows/ci.yml has no arch-check step")
        return
    ok(".github/workflows/ci.yml contains an arch-check step")


def check_workflow_dispatch() -> None:
    """Check that every workflow can be started manually."""
    workflows = sorted(path for path in WORKFLOWS.iterdir() if path.is_file())
    if not workflows:
        fail(".github/workflows/ contains no workflow files")
        return
    missing = [
        path.name for path in workflows if "workflow_dispatch" not in _read(path)
    ]
    if missing:
        fail("workflows without workflow_dispatch: " + ", ".join(missing))
        return
    ok("every workflow in .github/workflows/ contains workflow_dispatch")


def check_progress_baseline() -> None:
    """Check that PROGRESS.md records the baseline the session started from."""
    lines = _read(ROOT / "PROGRESS.md").splitlines()
    if not any(line.startswith("Baseline:") for line in lines):
        fail("PROGRESS.md has no line starting with Baseline:")
        return
    ok("PROGRESS.md has a Baseline: line")


def main() -> int:
    """Run every gate-wiring check and return the process exit code."""
    check_ruff_select()
    check_make_check_runs_pytest()
    check_ci_arch_step()
    check_workflow_dispatch()
    check_progress_baseline()
    if _failures:
        print(f"{len(_failures)} process gate check(s) failed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
