"""Tests for provider discovery via Provides-Extra (epic 2.1.1)."""

from __future__ import annotations

import importlib.metadata
import logging
import sys
from typing import Any
from unittest.mock import MagicMock

import pytest

from subshim.core.plugin_discovery import discover_entry_points


def _make_dist(name: str | None, provides_extra: list[str] | None) -> MagicMock:
    """Fake package distribution with the given METADATA metadata."""
    dist = MagicMock()
    metadata = MagicMock()

    def get(key: str, default: Any = None) -> Any:
        if key == "Name":
            return name
        return default

    def get_all(key: str, default: Any = None) -> list[Any]:
        if key == "Provides-Extra":
            return provides_extra or []
        return default or []

    metadata.get = get
    metadata.get_all = get_all
    dist.metadata = metadata
    return dist


def _make_entry_point(
    name: str,
    *,
    dist_name: str | None = "subshim",
    provides_extra: list[str] | None = None,
) -> MagicMock:
    """Fake entry point of the subshim.providers group."""
    ep = MagicMock(spec=importlib.metadata.EntryPoint)
    ep.name = name
    ep.group = "subshim.providers"
    ep.dist = _make_dist(dist_name, provides_extra) if dist_name is not None else None
    ep.load = MagicMock(return_value=MagicMock())
    return ep


def _assert_skipped(
    ep: MagicMock,
    records: list[logging.LogRecord],
    before_modules: set[str],
    *,
    reason: str,
    declared: str | None,
    expected: str,
) -> None:
    """Check that the provider was skipped: no code loaded, event emitted."""
    messages = [record.getMessage() for record in records]
    skipped = [m for m in messages if m.startswith("plugin_api_skipped ")]
    assert skipped, "expected a plugin_api_skipped event"
    assert skipped == [
        f"plugin_api_skipped provider={ep.name} reason={reason} "
        f"declared={declared} expected={expected}"
    ]
    ep.load.assert_not_called()
    # Our code must not import the provider module (isolation).
    new_modules = set(sys.modules) - before_modules
    provider_module = f"subshim.providers.{ep.name}"
    assert provider_module not in new_modules, (
        f"module {provider_module} was imported by discovery, "
        "although it should have been skipped"
    )


class TestBuiltinProviders:
    """Built-in providers pass without a version check."""

    def test_builtin_passes_without_provides_extra(self, mocker: Any) -> None:
        """local / subsonic_upstream (dist == subshim) pass without an extra."""
        ep_local = _make_entry_point("local", dist_name="subshim")
        ep_subsonic = _make_entry_point("subsonic_upstream", dist_name="subshim")
        mocker.patch(
            "subshim.core.plugin_discovery.importlib.metadata.entry_points",
            return_value=[ep_local, ep_subsonic],
        )
        result = discover_entry_points()
        assert [ep.name for ep in result] == ["local", "subsonic_upstream"]


class TestCommunityProviderMatchingVersion:
    """Community provider with a matching version passes."""

    def test_matching_version_passes(self, mocker: Any) -> None:
        """Provides-Extra: subshim-plugin-api-1 matches PLUGIN_API_VERSION."""
        ep = _make_entry_point(
            "yandex",
            dist_name="subshim-provider-yandex",
            provides_extra=["subshim-plugin-api-1"],
        )
        mocker.patch(
            "subshim.core.plugin_discovery.importlib.metadata.entry_points",
            return_value=[ep],
        )
        result = discover_entry_points()
        assert [ep.name for ep in result] == ["yandex"]


class TestCommunityProviderSkipped:
    """Community providers are skipped when there is a version problem.

    Every skip is checked for:
    - an empty result;
    - no provider code loaded (ep.load never called,
      module not added to sys.modules);
    - a recorded plugin_api_skipped event with the specific reason and versions.
    """

    def test_mismatched_version_skipped(
        self, mocker: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Provides-Extra: subshim-plugin-api-2 != PLUGIN_API_VERSION → skip."""
        before_modules = set(sys.modules)
        ep = _make_entry_point(
            "yandex",
            dist_name="subshim-provider-yandex",
            provides_extra=["subshim-plugin-api-2"],
        )
        mocker.patch(
            "subshim.core.plugin_discovery.importlib.metadata.entry_points",
            return_value=[ep],
        )
        result = discover_entry_points()
        assert result == []
        _assert_skipped(
            ep,
            caplog.records,
            before_modules,
            reason="version_mismatch",
            declared="2",
            expected="1",
        )

    def test_no_version_extra_skipped(
        self, mocker: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        """No subshim-plugin-api-* extra → skip."""
        before_modules = set(sys.modules)
        ep = _make_entry_point(
            "yandex",
            dist_name="subshim-provider-yandex",
            provides_extra=["some-other-extra"],
        )
        mocker.patch(
            "subshim.core.plugin_discovery.importlib.metadata.entry_points",
            return_value=[ep],
        )
        result = discover_entry_points()
        assert result == []
        _assert_skipped(
            ep,
            caplog.records,
            before_modules,
            reason="no_plugin_api_extra",
            declared=None,
            expected="1",
        )

    def test_multiple_version_extras_skipped(
        self, mocker: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        """More than one subshim-plugin-api-* → skip."""
        before_modules = set(sys.modules)
        ep = _make_entry_point(
            "yandex",
            dist_name="subshim-provider-yandex",
            provides_extra=["subshim-plugin-api-1", "subshim-plugin-api-2"],
        )
        mocker.patch(
            "subshim.core.plugin_discovery.importlib.metadata.entry_points",
            return_value=[ep],
        )
        result = discover_entry_points()
        assert result == []
        _assert_skipped(
            ep,
            caplog.records,
            before_modules,
            reason="multiple_plugin_api_extra",
            declared=None,
            expected="1",
        )

    def test_dist_is_none_skipped(
        self, mocker: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        """dist is None (unknown origin) - no version metadata → skip."""
        before_modules = set(sys.modules)
        ep = _make_entry_point("yandex", dist_name=None)
        mocker.patch(
            "subshim.core.plugin_discovery.importlib.metadata.entry_points",
            return_value=[ep],
        )
        result = discover_entry_points()
        assert result == []
        _assert_skipped(
            ep,
            caplog.records,
            before_modules,
            reason="no_plugin_api_extra",
            declared=None,
            expected="1",
        )


class TestMixedProviders:
    """Mixed set of built-in and community providers."""

    def test_builtin_pass_community_skipped(
        self, mocker: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Built-ins pass, the community one with a mismatch does not."""
        before_modules = set(sys.modules)
        ep_builtin = _make_entry_point("local", dist_name="subshim")
        ep_community = _make_entry_point(
            "yandex",
            dist_name="subshim-provider-yandex",
            provides_extra=["subshim-plugin-api-9"],
        )
        mocker.patch(
            "subshim.core.plugin_discovery.importlib.metadata.entry_points",
            return_value=[ep_builtin, ep_community],
        )
        result = discover_entry_points()
        assert [ep.name for ep in result] == ["local"]
        _assert_skipped(
            ep_community,
            caplog.records,
            before_modules,
            reason="version_mismatch",
            declared="9",
            expected="1",
        )
