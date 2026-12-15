"""Pytest hooks for the conformance test suite.

Registered as a ``pytest11`` entry point so that ``subshim.testkit.plugin`` is
not imported before coverage starts (which would leave import-time lines
unmeasured by pytest-cov).

The suite ships inside the package, at :mod:`subshim.testkit.conformance`, so a
consumer that installed the wheel runs it with ``--conformance`` and no
checkout on disk: this plugin contributes the shipped file to collection. The
repository keeps ``tests/test_conformance.py`` as a thin shim over the same
module, which is why one run can reach the same test function through both
modules; the duplicate is dropped instead of executed twice.
"""

from __future__ import annotations

import importlib
import pathlib

import pytest

# The suite as shipped in the wheel. Point this at a module that does not exist
# to prove the zero-collection guard: the plugin then contributes nothing, and
# --conformance must fail loudly instead of passing green with no tests.
CONFORMANCE_MODULE = "subshim.testkit.conformance"


def _suite_file() -> pathlib.Path | None:
    """Return the shipped suite file, or ``None`` when it cannot be located."""
    try:
        module = importlib.import_module(CONFORMANCE_MODULE)
    except ImportError:
        return None
    file_path = getattr(module, "__file__", None)
    if not file_path:
        return None
    return pathlib.Path(file_path).resolve()


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "conformance: provider contract tests "
        "(run with --conformance or -m conformance)",
    )
    if config.getoption("--conformance"):
        _contribute_suite(config)


def _contribute_suite(config: pytest.Config) -> None:
    """Add the shipped suite to this run's collection, once.

    The suite's directory is passed as a collection argument, so pytest walks
    it; :func:`pytest_collect_file` then turns the suite file into a module even
    though its name does not match ``python_files``.
    """
    suite = _suite_file()
    if suite is None:
        return
    given = {pathlib.Path(argument).resolve() for argument in config.args}
    if suite.parent in given:
        return
    config.args.append(str(suite.parent))


def pytest_collect_file(
    file_path: pathlib.Path, parent: pytest.Collector
) -> pytest.Module | None:
    """Collect the shipped suite file as a test module."""
    suite = _suite_file()
    if suite is None or file_path.resolve() != suite:
        return None
    return pytest.Module.from_parent(parent, path=file_path)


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


def _drop_duplicate_conformance_items(items: list[pytest.Item]) -> None:
    """Keep one copy of each conformance test.

    The suite exists twice on purpose: the wheel ships it and the checkout keeps
    a shim over it. When a run collects both, the same function object is
    reached through both modules, so the later copy is dropped and the
    conformance count stays honest.
    """
    seen: set[tuple[object, str]] = set()
    unique: list[pytest.Item] = []
    for item in items:
        function = getattr(item, "obj", None)
        if "conformance" not in item.keywords or function is None:
            unique.append(item)
            continue
        key = (function, item.name)
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    items[:] = unique


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    _drop_duplicate_conformance_items(items)
    # --conformance and -m conformance are the two truthful ways to turn the
    # gate on; without either, conformance tests are skipped so a provider's
    # normal unit-test run stays fast.
    conformance_requested = config.getoption("--conformance")
    run_conformance = conformance_requested or _markexpr_selects_conformance(config)
    if run_conformance:
        if conformance_requested and not any(
            "conformance" in item.keywords for item in items
        ):
            pytest.exit(
                "--conformance selected no conformance test: the suite ships as "
                f"{CONFORMANCE_MODULE} and the run would prove nothing. Check that "
                "the installed subshim wheel carries that module.",
                returncode=pytest.ExitCode.NO_TESTS_COLLECTED,
            )
        return
    skip_conformance = pytest.mark.skip(
        reason="need --conformance option to run conformance tests"
    )
    for item in items:
        if "conformance" in item.keywords:
            item.add_marker(skip_conformance)
