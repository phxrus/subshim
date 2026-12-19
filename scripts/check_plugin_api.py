#!/usr/bin/env python3
"""Deterministic guard: an ABC change to ``MusicProvider`` requires an ADR
+ version bump.

Surface definition (documented here, in the PR body, and in CI):

The compared surface of ``MusicProvider`` (in
``src/subshim/core/provider.py``) is:

* the set of *abstract methods* (methods decorated with ``@abstractmethod``),
* for each abstract method, its signature: parameter list (including
  parameter kinds, defaults and annotations) and return annotation, and
* the plugin API contract version ``PLUGIN_API_VERSION``.

Class variables (``id``, ``name``, ``transport``), non-abstract methods and
their default bodies are intentionally *not* part of the surface: only the
abstract contract that providers must implement is governed here.

The surface is extracted from the base commit and from the head commit with
the :mod:`ast` module (standard library only, no project imports, no network).

Rule:

* ABC surface unchanged  -> PASS.
* ABC surface changed    -> FAIL unless *both* of the following are true in the
  PR diff (base..head):
    1. an ADR file under ``docs/adr/`` was added or modified, and
    2. ``PLUGIN_API_VERSION`` changed vs the base (a version bump).

The failure message names exactly which of the ADR / version bump is missing.

Usage (CI, pull_request, base sha from the event):

    python scripts/check_plugin_api.py --base ${{ github.event.pull_request.base.sha }}

Usage (local, default base = origin/main, head = HEAD):

    python scripts/check_plugin_api.py

Options:

    --base REF   base commit/branch to compare against (default: origin/main)
    --head REF   head commit/branch (default: HEAD)

Exit status: 0 on pass, 1 on failure.
"""

from __future__ import annotations

import argparse
import ast
import subprocess
import sys
from dataclasses import dataclass

PROVIDER_PATH = "src/subshim/core/provider.py"
ADR_DIR = "docs/adr"
DEFAULT_BASE = "origin/main"


@dataclass(frozen=True)
class MethodSignature:
    """Deterministic description of one abstract method's signature."""

    name: str
    args: str  # ast.unparse of the arguments node (kinds, defaults, annotations)
    returns: str | None


@dataclass(frozen=True)
class AbcSurface:
    """The compared surface of ``MusicProvider`` at one commit."""

    methods: frozenset[MethodSignature]
    plugin_api_version: str | None


def _annotation(node: ast.AST | None) -> str | None:
    if node is None:
        return None
    return ast.unparse(node)


def _signature(func: ast.FunctionDef | ast.AsyncFunctionDef) -> MethodSignature:
    return MethodSignature(
        name=func.name,
        args=ast.unparse(func.args),
        returns=_annotation(func.returns),
    )


def _is_abstractmethod(decorator: ast.expr) -> bool:
    if isinstance(decorator, ast.Name):
        return decorator.id == "abstractmethod"
    if isinstance(decorator, ast.Attribute):
        return decorator.attr == "abstractmethod"
    return False


def extract_surface(source: str) -> AbcSurface:
    """Parse ``provider.py`` source and return its ``MusicProvider`` ABC surface."""

    tree = ast.parse(source)

    methods: set[MethodSignature] = set()
    plugin_api_version: str | None = None

    # PLUGIN_API_VERSION is a module-level constant (frozen plugin API contract
    # version), not a class attribute.
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if (
                isinstance(target, ast.Name)
                and target.id == "PLUGIN_API_VERSION"
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            ):
                plugin_api_version = node.value.value

    # MusicProvider class body: abstract methods + signatures.
    for node in tree.body:
        if not isinstance(node, ast.ClassDef) or node.name != "MusicProvider":
            continue
        for item in node.body:
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if any(_is_abstractmethod(d) for d in item.decorator_list):
                    methods.add(_signature(item))
        break

    return AbcSurface(
        methods=frozenset[MethodSignature](methods),
        plugin_api_version=plugin_api_version,
    )


def decide(
    abc_changed: bool,
    adr_changed: bool,
    version_bumped: bool,
) -> tuple[bool, str]:
    """Pure decision logic.

    Returns ``(passed, message)``. Independent of git and the filesystem so it
    can be unit-tested directly.
    """
    if not abc_changed:
        return True, "PASS: MusicProvider ABC surface unchanged vs base."

    missing: list[str] = []
    if not adr_changed:
        missing.append("an ADR file added or modified under docs/adr/")
    if not version_bumped:
        missing.append("PLUGIN_API_VERSION bumped in src/subshim/core/provider.py")

    if missing:
        lines = [
            "FAIL: MusicProvider ABC surface changed; required governance",
            "is missing:",
        ]
        lines.extend(f"  - {m}" for m in missing)
        lines.append(
            "Add an ADR under docs/adr/ and bump PLUGIN_API_VERSION per ADR-0016."
        )
        return False, "\n".join(lines)

    return True, "PASS: MusicProvider ABC surface changed with ADR + version bump."


def _run(args: list[str]) -> str:
    result = subprocess.run(args, check=True, capture_output=True, text=True)  # noqa: S603
    return result.stdout


def _file_at_ref(ref: str, path: str) -> str:
    return _run(["git", "show", f"{ref}:{path}"])


def _changed_files(base: str, head: str, subdir: str) -> list[tuple[str, str]]:
    """Return [(status, path)] for files changed under subdir between base and head."""
    output = _run(["git", "diff", base, head, "--name-status", "--", subdir])
    changes: list[tuple[str, str]] = []
    for line in output.splitlines():
        if not line:
            continue
        parts = line.split("\t")
        changes.append((parts[0], parts[-1]))
    return changes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Guard: MusicProvider ABC changes require ADR + version bump.",
    )
    parser.add_argument(
        "--base",
        default=DEFAULT_BASE,
        help="base commit/branch (default: origin/main)",
    )
    parser.add_argument("--head", default="HEAD", help="head commit/branch")
    args = parser.parse_args(argv)

    base_source = _file_at_ref(args.base, PROVIDER_PATH)
    head_source = _file_at_ref(args.head, PROVIDER_PATH)

    base_surface = extract_surface(base_source)
    head_surface = extract_surface(head_source)

    abc_changed = base_surface.methods != head_surface.methods

    changed = _changed_files(args.base, args.head, ADR_DIR)
    adr_added_or_modified = any(status in ("A", "M") for status, _ in changed)

    version_bumped = base_surface.plugin_api_version != head_surface.plugin_api_version

    passed, message = decide(
        abc_changed=abc_changed,
        adr_changed=adr_added_or_modified,
        version_bumped=version_bumped,
    )
    print(message)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
