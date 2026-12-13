"""Pytest hooks for the conformance test suite.

Registered as a ``pytest11`` entry point so that ``subshim.testkit.plugin`` is
not imported before coverage starts (which would leave import-time lines
unmeasured by pytest-cov).
"""

from __future__ import annotations

import pytest


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "conformance: provider contract tests "
        "(run with --conformance or -m conformance)",
    )


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--conformance",
        action="store_true",
        default=False,
        help="Run conformance tests for providers (skipped otherwise)",
    )


def _markexpr_selects_conformance(config: pytest.Config) -> bool:
    """True when ``-m``/``--markexpr`` explicitly selects conformance tests."""
    markexpr = getattr(config.option, "markexpr", "") or ""
    return isinstance(markexpr, str) and "conformance" in markexpr


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    # --conformance and -m conformance are the two truthful ways to turn the
    # gate on; without either, conformance tests are skipped so a provider's
    # normal unit-test run stays fast.
    conformance_requested = config.getoption("--conformance")
    run_conformance = conformance_requested or _markexpr_selects_conformance(config)
    if not run_conformance:
        skip_conformance = pytest.mark.skip(
            reason="need --conformance option to run conformance tests"
        )
        for item in items:
            if "conformance" in item.keywords:
                item.add_marker(skip_conformance)
