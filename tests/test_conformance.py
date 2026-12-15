"""Shim: the conformance suite itself lives in the installed package.

The suite is shipped as :mod:`subshim.testkit.conformance` so the ``--conformance``
selector runs it from the wheel with no checkout on disk. A checkout run without
the selector collects this shim, so a test added to the package suite is picked
up here without a second edit; under ``--conformance`` the plugin ignores it and
collects the shipped copy instead, so the suite is never counted twice.

Run with ``uv run pytest -m conformance`` (or ``--conformance``).
"""

from __future__ import annotations

from subshim.testkit.conformance import *  # noqa: F403 - the shim is this import
