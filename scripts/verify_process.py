#!/usr/bin/env python3
"""Meta-check that every process gate is still wired into the repository.

The gates are only real while something checks that they are still wired.
This script asserts the wiring itself, using standard library only, no
network and no project imports, so it can run before dependencies exist.

Each check prints exactly one OK line on success. A failed check prints a
single FAIL line, and the script exits with status 1.
"""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"

_TOP_LEVEL_KEY = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*)\s*:(?:\s+(.*))?$")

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


def _strip_comment(value: str) -> str:
    """Drop a YAML comment from a value, ignoring '#' inside quotes."""
    quote = ""
    for index, char in enumerate(value):
        if quote:
            if char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
        elif char == "#" and (index == 0 or value[index - 1].isspace()):
            return value[:index].rstrip()
    return value.strip()


def _on_block(text: str) -> tuple[str, list[str]] | None:
    """Locate the top-level ``on:`` key and return its inline value and block.

    The block is the run of indented lines that follows the key; it ends at
    the next top-level key. Blank lines and comment lines do not end it.
    ``None`` means the document has no top-level ``on:`` key.
    """
    lines = text.splitlines()
    for index, raw in enumerate(lines):
        line = raw.rstrip()
        if not line or line[0] in " \t#":
            continue
        match = _TOP_LEVEL_KEY.match(line)
        if match is None or match.group(1) != "on":
            continue
        inline = _strip_comment(match.group(2) or "")
        block: list[str] = []
        for following in lines[index + 1 :]:
            stripped = following.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if following[0] in " \t":
                block.append(following)
                continue
            break
        return inline, block
    return None


def _flow_triggers(value: str) -> list[str]:
    """Split an inline ``on:`` value (scalar or flow sequence) into names."""
    if value.startswith("[") and value.endswith("]"):
        return [
            item.strip().strip("'\"") for item in value[1:-1].split(",") if item.strip()
        ]
    return [value] if value else []


def _block_triggers(block: list[str]) -> list[str]:
    """Return the keys declared directly under a block-style ``on:``."""
    if not block:
        return []
    base_indent = len(block[0]) - len(block[0].lstrip())
    triggers: list[str] = []
    for line in block:
        if len(line) - len(line.lstrip()) != base_indent:
            continue
        match = _TOP_LEVEL_KEY.match(line.strip())
        if match is not None:
            triggers.append(match.group(1))
    return triggers


def workflow_triggers(text: str) -> frozenset[str]:
    """Return the trigger names declared in a workflow's top-level ``on:``.

    Only the ``on:`` block is inspected, so a ``workflow_dispatch`` that
    survives in a comment, in ``name:``, under ``jobs:`` or anywhere else
    outside that block does not count.
    """
    located = _on_block(text)
    if located is None:
        return frozenset()
    inline, block = located
    names = _flow_triggers(inline) if inline else _block_triggers(block)
    return frozenset(names)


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


_CYRILLIC = re.compile(r"[\u0400-\u04FF]")

_VALID_DEVELOPMENT_STATUS = (
    "1 - Planning",
    "2 - Pre-Alpha",
    "3 - Alpha",
    "4 - Beta",
    "5 - Production/Stable",
)


def check_development_status_classifiers(
    project: dict[str, object] | None = None,
) -> None:
    """Check that every Development Status classifier in pyproject.toml is a
    valid Trove value. A typo like "2 - PreAlpha" must fail here instead of
    reaching PyPI and rejecting the upload."""
    if project is None:
        project = tomllib.loads(_read(ROOT / "pyproject.toml")).get("project", {})
    classifiers = project.get("classifiers")
    if not isinstance(classifiers, list):
        fail("pyproject.toml has no [project] classifiers list")
        return
    invalid = [
        classifier
        for classifier in classifiers
        if classifier.startswith("Development Status :: ")
        and classifier[len("Development Status :: ") :] not in _VALID_DEVELOPMENT_STATUS
    ]
    if invalid:
        fail(
            "pyproject.toml has invalid Development Status classifier(s): "
            + "; ".join(invalid)
            + "; valid values are "
            + ", ".join(_VALID_DEVELOPMENT_STATUS)
        )
        return
    ok("pyproject.toml Development Status classifiers are valid Trove values")


def check_release_environment(text: str | None = None) -> None:
    """Check that release.yml declares the PyPI environment at job level and
    does not use ``with.environment`` (which is not a job environment and
    breaks the PyPI trusted publisher)."""
    if text is None:
        text = _read(WORKFLOWS / "release.yml")
    lines = text.splitlines()
    job_level_pypi = False
    with_environment = False
    with_indent: int | None = None
    for raw in lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip())
        if with_indent is not None and indent <= with_indent:
            with_indent = None
        if stripped == "with:":
            with_indent = indent
            continue
        if with_indent is not None and indent > with_indent:
            if stripped.startswith("environment:"):
                with_environment = True
            continue
        if stripped.startswith("environment:"):
            value = stripped.split(":", 1)[1].strip().strip('"')
            if value == "pypi":
                job_level_pypi = True
    if with_environment:
        fail(
            ".github/workflows/release.yml uses with.environment; "
            "the PyPI trusted publisher needs a job-level environment: pypi"
        )
        return
    if not job_level_pypi:
        fail(
            ".github/workflows/release.yml has no job-level environment: pypi; "
            "expected jobs.<job>.environment: pypi"
        )
        return
    ok(".github/workflows/release.yml declares job-level environment: pypi")


def check_project_metadata(
    project: dict[str, object] | None = None,
) -> None:
    """Check that pyproject.toml [project] description and authors contain no
    Cyrillic characters and no example.com address, so published metadata is
    clean."""
    if project is None:
        project = tomllib.loads(_read(ROOT / "pyproject.toml")).get("project", {})
    if not isinstance(project, dict):
        fail("pyproject.toml has no [project] table")
        return
    problems: list[str] = []
    description = project.get("description")
    if isinstance(description, str):
        if _CYRILLIC.search(description):
            problems.append("description contains Cyrillic characters")
        if "example.com" in description:
            problems.append("description contains example.com")
    authors = project.get("authors")
    if isinstance(authors, list):
        for index, author in enumerate(authors):
            if not isinstance(author, dict):
                continue
            for field in ("name", "email"):
                value = author.get(field)
                if isinstance(value, str):
                    if _CYRILLIC.search(value):
                        problems.append(
                            f"authors[{index}].{field} contains Cyrillic characters"
                        )
                    if "example.com" in value:
                        problems.append(
                            f"authors[{index}].{field} contains example.com"
                        )
    if problems:
        fail(
            "pyproject.toml [project] metadata is not clean: "
            + "; ".join(problems)
            + "; expected no Cyrillic and no example.com address"
        )
        return
    ok(
        "pyproject.toml [project] description and authors contain no Cyrillic"
        " and no example.com"
    )


def check_workflow_dispatch() -> None:
    """Check that every workflow declares workflow_dispatch under top-level on:."""
    workflows = sorted(path for path in WORKFLOWS.iterdir() if path.is_file())
    if not workflows:
        fail(".github/workflows/ contains no workflow files")
        return
    missing = [
        path.name
        for path in workflows
        if "workflow_dispatch" not in workflow_triggers(_read(path))
    ]
    if missing:
        fail("workflows without workflow_dispatch: " + ", ".join(missing))
        return
    ok("every workflow in .github/workflows/ declares workflow_dispatch under on:")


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
    check_development_status_classifiers()
    check_release_environment()
    check_project_metadata()
    check_workflow_dispatch()
    check_progress_baseline()
    if _failures:
        print(f"{len(_failures)} process gate check(s) failed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
