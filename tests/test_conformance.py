"""Shim: the conformance suite itself lives in the installed package.

The suite is shipped as :mod:`subshim.testkit.conformance` so the ``--conformance``
selector runs it from the wheel with no checkout on disk. This module keeps CI
collecting it from the checkout exactly once; the star import is the whole shim,
so a test added to the package suite is picked up here without a second edit.

Run with ``uv run pytest -m conformance`` (or ``--conformance``).
"""

from __future__ import annotations

from subshim.testkit.conformance import *  # noqa: F403 - the shim is this import
