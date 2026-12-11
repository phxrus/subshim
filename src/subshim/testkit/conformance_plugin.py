"""Pytest hooks for the conformance test suite.

Registered as a ``pytest11`` entry point so that ``subshim.testkit.plugin`` is
not imported before coverage starts (which would leave import-time lines
unmeasured by pytest-cov).
"""

from __future__ import annotations

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--conformance",
        action="store_true",
        default=False,
        help="Run conformance tests for providers (skipped otherwise)",
    )


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    if config.getoption("--conformance"):
        return
    skip_conformance = pytest.mark.skip(
        reason="need --conformance option to run conformance tests"
    )
    for item in items:
        if "conformance" in item.keywords:
            item.add_marker(skip_conformance)
