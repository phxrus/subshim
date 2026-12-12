"""Unit tests for the workflow parsing in ``scripts/verify_process.py``.

The meta-gate must read the top-level ``on:`` block structurally, not grep
the whole file: a ``workflow_dispatch`` left behind in a comment, in
``name:`` or under ``jobs:`` must not satisfy the check.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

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
