"""Pytest hooks for the conformance test suite.

Registered as a ``pytest11`` entry point so that ``subshim.testkit.plugin`` is
not imported before coverage starts (which would leave import-time lines
unmeasured by pytest-cov).

The suite ships inside the package, at :mod:`subshim.testkit.conformance`, so a
consumer that installed the wheel runs it with ``--conformance`` and no
checkout on disk: this plugin contributes the shipped file to collection. The
repository keeps ``tests/test_conformance.py`` as a thin shim over the same
module; under ``--conformance`` that shim is ignored, so the suite is collected
once and the count stays honest.
"""

from __future__ import annotations

import importlib
import pathlib

import pytest

# The suite as shipped in the wheel. When it cannot be imported, --conformance
# fails loudly instead of passing green with no tests.
CONFORMANCE_MODULE = "subshim.testkit.conformance"


def _suite_file() -> pathlib.Path:
    """Path of the conformance suite, which must ship inside this installation."""
    try:
        module = importlib.import_module(CONFORMANCE_MODULE)
    except ImportError as exc:
        raise pytest.UsageError(
            f"--conformance needs the suite as {CONFORMANCE_MODULE!r}, but the "
            f"installed subshim package does not provide it: {exc}"
        ) from exc
    file_path = getattr(module, "__file__", None)
    if not file_path:
        raise pytest.UsageError(
            f"{CONFORMANCE_MODULE!r} is not a source file; --conformance cannot run it"
        )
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
    given = {pathlib.Path(argument).resolve() for argument in config.args}
    names = {pathlib.Path(argument).name for argument in config.args}
    if suite.parent in given or f"test_{suite.stem}.py" in names:
        return
    config.args.append(str(suite.parent))


def pytest_collect_file(
    file_path: pathlib.Path, parent: pytest.Collector
) -> pytest.Module | None:
    """Collect the shipped suite file as a test module."""
    if not parent.config.getoption("--conformance"):
        return None
    suite = _suite_file()
    if file_path.resolve() != suite:
        return None
    return pytest.Module.from_parent(parent, path=file_path)


def pytest_ignore_collect(
    collection_path: pathlib.Path, config: pytest.Config
) -> bool | None:
    """Under --conformance the checkout shim is ignored: the shipped suite runs."""
    if not config.getoption("--conformance"):
        return None
    return collection_path.name == f"test_{_suite_file().stem}.py"


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--conformance",
        action="store_true",
        default=False,
        help="Run conformance tests for providers and enrichers (skipped otherwise)",
    )
    parser.addoption(
        "--provider",
        action="append",
        default=None,
        help="Run conformance tests only for the named provider entry point "
        "(repeatable; implies --conformance)",
    )
    parser.addoption(
        "--enricher",
        action="append",
        default=None,
        help="Run conformance tests only for the named enricher entry point "
        "(repeatable; implies --conformance)",
    )


def _markexpr_selects_conformance(config: pytest.Config) -> bool:
    """True when ``-m``/``--markexpr`` explicitly selects conformance tests."""
    markexpr = getattr(config.option, "markexpr", "") or ""
    return isinstance(markexpr, str) and "conformance" in markexpr


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    # --conformance, --provider, --enricher, and -m conformance turn the gate
    # on; without any of them, conformance tests are skipped so a plugin's
    # normal unit-test run stays fast.
    conformance_requested = config.getoption("--conformance")
    providers = config.getoption("--provider") or []
    enrichers = config.getoption("--enricher") or []
    run_conformance = (
        conformance_requested
        or bool(providers)
        or bool(enrichers)
        or _markexpr_selects_conformance(config)
    )
    if run_conformance:
        if providers or enrichers:
            keep = []
            for item in items:
                if "conformance" not in item.keywords:
                    continue
                name = str(getattr(item, "name", ""))
                if "enricher" in name:
                    if enrichers and any(
                        f"[{selector}]" in item.nodeid for selector in enrichers
                    ):
                        keep.append(item)
                elif providers and any(
                    f"[{selector}]" in item.nodeid for selector in providers
                ):
                    keep.append(item)
            items[:] = keep
            if not items:
                selected: list[str] = []
                if providers:
                    selected.append(f"--provider {', '.join(providers)}")
                if enrichers:
                    selected.append(f"--enricher {', '.join(enrichers)}")
                pytest.exit(
                    f"{'; '.join(selected)} selected no conformance test: "
                    "no installed provider or enricher matches the selector(s). "
                    "Check the entry point name and that the plugin wheel is "
                    "installed.",
                    returncode=pytest.ExitCode.NO_TESTS_COLLECTED,
                )
        elif conformance_requested and not any(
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
