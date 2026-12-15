"""Unit tests for the workflow parsing in ``scripts/verify_process.py``.

The meta-gate must read the top-level ``on:`` block structurally, not grep
the whole file: a ``workflow_dispatch`` left behind in a comment, in
``name:`` or under ``jobs:`` must not satisfy the check.
"""

from __future__ import annotations

import importlib.util
import tomllib
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "verify_process.py"


def _load_verify_process() -> ModuleType:
    """Load the script as a module so its pure functions can be tested."""
    spec = importlib.util.spec_from_file_location("verify_process", _SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {_SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


VERIFY = _load_verify_process()


@pytest.fixture(autouse=True)
def _reset_failures() -> Iterator[None]:
    """Reset the module-level failure accumulator around each test.

    ``verify_process._failures`` is shared, mutable module state that is
    never cleared between tests. Without this, a failing check in one test
    permanently grows the list and makes order-dependent assertions flaky.
    """
    VERIFY._failures.clear()
    yield
    VERIFY._failures.clear()


def test_commented_out_trigger_is_not_counted() -> None:
    """A workflow_dispatch that only survives in a comment does not count."""
    text = """\
name: CI

on:
  push:
    branches: [main]
  # workflow_dispatch:

jobs:
  check:
    runs-on: ubuntu-latest
"""
    assert "workflow_dispatch" not in VERIFY.workflow_triggers(text)


def test_trigger_only_under_jobs_is_not_counted() -> None:
    """workflow_dispatch nested under jobs: is not a trigger."""
    text = """\
name: CI

on: push

jobs:
  workflow_dispatch:
    runs-on: ubuntu-latest
"""
    assert VERIFY.workflow_triggers(text) == frozenset({"push"})


def test_inline_scalar_trigger_is_counted() -> None:
    """The scalar spelling ``on: workflow_dispatch`` counts."""
    text = "name: Release\n\non: workflow_dispatch\n\njobs:\n  release:\n"
    assert "workflow_dispatch" in VERIFY.workflow_triggers(text)


def test_inline_list_trigger_is_counted() -> None:
    """The inline list spelling counts every member, including the trigger."""
    text = "name: CI\n\non: [push, workflow_dispatch]\n\njobs:\n  check:\n"
    triggers = VERIFY.workflow_triggers(text)
    assert triggers == frozenset({"push", "workflow_dispatch"})


def test_block_form_with_two_triggers_is_counted() -> None:
    """The block spelling counts top-level members, not their nested keys."""
    text = """\
name: CI

on:
  push:
    branches: [main]
  workflow_dispatch:

jobs:
  check:
    runs-on: ubuntu-latest
"""
    triggers = VERIFY.workflow_triggers(text)
    assert triggers == frozenset({"push", "workflow_dispatch"})


def test_missing_on_key_is_not_counted() -> None:
    """A workflow without an ``on:`` key has no triggers at all."""
    text = """\
name: workflow_dispatch

jobs:
  check:
    runs-on: ubuntu-latest
    steps:
      - run: echo workflow_dispatch
"""
    assert VERIFY.workflow_triggers(text) == frozenset()


def test_inline_comment_does_not_add_trigger() -> None:
    """``on: push  # workflow_dispatch`` declares push only."""
    text = "name: CI\n\non: push  # workflow_dispatch: manual runs\n"
    assert VERIFY.workflow_triggers(text) == frozenset({"push"})


def _release_yaml(
    *,
    job_level: bool = True,
    with_environment: bool = False,
) -> str:
    """Build a minimal release.yml body for the environment check."""
    lines = [
        "name: Release",
        "",
        "on:",
        "  push:",
        "    tags: [v*]",
        "  workflow_dispatch:",
        "",
        "jobs:",
        "  release:",
        "    runs-on: ubuntu-latest",
    ]
    if job_level:
        lines.append("    environment: pypi")
    lines.append("    steps:")
    lines.append("      - uses: actions/checkout@v4")
    if with_environment:
        lines.append("        with:")
        lines.append("          environment: pypi")
    return "\n".join(lines) + "\n"


def test_release_environment_passes_on_main() -> None:
    """Job-level environment: pypi and no with.environment passes."""
    failures_before = len(VERIFY._failures)
    VERIFY.check_release_environment(
        _release_yaml(job_level=True, with_environment=False)
    )
    assert len(VERIFY._failures) == failures_before


def test_release_environment_fails_with_environment() -> None:
    """with.environment fails even if job-level environment: pypi is present."""
    failures_before = len(VERIFY._failures)
    VERIFY.check_release_environment(
        _release_yaml(job_level=True, with_environment=True)
    )
    assert len(VERIFY._failures) == failures_before + 1
    message = VERIFY._failures[-1]
    assert "release.yml" in message
    assert "with.environment" in message
    assert "job-level environment: pypi" in message


def test_release_environment_fails_missing_job_level() -> None:
    """Missing job-level environment: pypi fails."""
    failures_before = len(VERIFY._failures)
    VERIFY.check_release_environment(
        _release_yaml(job_level=False, with_environment=False)
    )
    assert len(VERIFY._failures) == failures_before + 1
    message = VERIFY._failures[-1]
    assert "release.yml" in message
    assert "job-level environment: pypi" in message


def test_project_metadata_passes_on_main() -> None:
    """Clean description and authors pass."""
    project = {
        "description": "Subsonic-compatible music server with a provider plugin system",
        "authors": [
            {"name": "Subshim Team", "email": "phxrus@users.noreply.github.com"}
        ],
    }
    failures_before = len(VERIFY._failures)
    VERIFY.check_project_metadata(project)
    assert len(VERIFY._failures) == failures_before


def test_project_metadata_fails_cyrillic_description() -> None:
    """Cyrillic in the description fails."""
    project = {
        "description": "Описание на русском",
        "authors": [
            {"name": "Subshim Team", "email": "phxrus@users.noreply.github.com"}
        ],
    }
    failures_before = len(VERIFY._failures)
    VERIFY.check_project_metadata(project)
    assert len(VERIFY._failures) == failures_before + 1
    message = VERIFY._failures[-1]
    assert "pyproject.toml" in message
    assert "description" in message
    assert "Cyrillic" in message


def test_project_metadata_fails_example_com_email() -> None:
    """example.com in an author email fails."""
    project = {
        "description": "Subsonic-compatible music server",
        "authors": [{"name": "Subshim Team", "email": "maintainer@example.com"}],
    }
    failures_before = len(VERIFY._failures)
    VERIFY.check_project_metadata(project)
    assert len(VERIFY._failures) == failures_before + 1
    message = VERIFY._failures[-1]
    assert "pyproject.toml" in message
    assert "example.com" in message


def test_project_metadata_fails_cyrillic_author_name() -> None:
    """Cyrillic in an author name fails."""
    project = {
        "description": "Subsonic-compatible music server",
        "authors": [
            {"name": "Разработчик", "email": "phxrus@users.noreply.github.com"}
        ],
    }
    failures_before = len(VERIFY._failures)
    VERIFY.check_project_metadata(project)
    assert len(VERIFY._failures) == failures_before + 1
    message = VERIFY._failures[-1]
    assert "pyproject.toml" in message
    assert "Cyrillic" in message


def _pyproject_text(classifiers: list[str]) -> str:
    """Build a minimal pyproject.toml [project] section with given classifiers."""
    lines = [
        "[project]",
        'name = "subshim"',
        'version = "0.2.0"',
        "classifiers = [",
    ]
    for classifier in classifiers:
        lines.append(f'    "{classifier}",')
    lines.append("]")
    return "\n".join(lines) + "\n"


def _pyproject(classifiers: list[str]) -> dict[str, object]:
    data = tomllib.loads(_pyproject_text(classifiers))
    project = data.get("project", {})
    if not isinstance(project, dict):
        raise TypeError("pyproject.toml [project] is not a table")
    return project


def test_development_status_passes_on_real_pyproject() -> None:
    """The real pyproject.toml Pre-Alpha classifier passes."""
    failures_before = len(VERIFY._failures)
    VERIFY.check_development_status_classifiers()
    assert len(VERIFY._failures) == failures_before


def test_development_status_fails_prealpha_without_hyphen() -> None:
    """The misspelled '2 - PreAlpha' status fails and names pyproject.toml."""
    failures_before = len(VERIFY._failures)
    project = _pyproject(
        [
            "Development Status :: 2 - PreAlpha",
            "Intended Audience :: Developers",
        ]
    )
    VERIFY.check_development_status_classifiers(project)
    assert len(VERIFY._failures) == failures_before + 1
    message = VERIFY._failures[-1]
    assert "pyproject.toml" in message
    assert "Development Status :: 2 - PreAlpha" in message
    assert "2 - Pre-Alpha" in message
    assert "valid values" in message


def test_development_status_fails_spaced_status() -> None:
    """A spaced Development Status value such as '2 -  Pre-Alpha' fails."""
    failures_before = len(VERIFY._failures)
    project = _pyproject(["Development Status :: 2 -  Pre-Alpha"])
    VERIFY.check_development_status_classifiers(project)
    assert len(VERIFY._failures) == failures_before + 1
    message = VERIFY._failures[-1]
    assert "pyproject.toml" in message
    assert "Development Status :: 2 -  Pre-Alpha" in message


def test_development_status_passes_all_valid_values() -> None:
    """All five valid Trove values pass."""
    failures_before = len(VERIFY._failures)
    project = _pyproject(
        [
            "Development Status :: 1 - Planning",
            "Development Status :: 2 - Pre-Alpha",
            "Development Status :: 3 - Alpha",
            "Development Status :: 4 - Beta",
            "Development Status :: 5 - Production/Stable",
        ]
    )
    VERIFY.check_development_status_classifiers(project)
    assert len(VERIFY._failures) == failures_before
