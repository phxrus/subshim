"""Тесты обнаружения провайдеров через Provides-Extra (эпик 2.1.1)."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import importlib.metadata
import pytest

from subshim.core.plugin_discovery import discover_entry_points


def _make_dist(name: str | None, provides_extra: list[str] | None) -> MagicMock:
    """Фейковый дистрибутив пакета с переданными метаданными METADATA."""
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
    """Фейковый entry point группы subshim.providers."""
    ep = MagicMock(spec=importlib.metadata.EntryPoint)
    ep.name = name
    ep.group = "subshim.providers"
    ep.dist = _make_dist(dist_name, provides_extra) if dist_name is not None else None
    ep.load = MagicMock(return_value=MagicMock())
    return ep


class TestBuiltinProviders:
    """Встроенные провайдеры проходят без проверки версии."""

    def test_builtin_passes_without_provides_extra(self, mocker: Any) -> None:
        """local / subsonic_upstream (dist == subshim) проходят без extra."""
        ep_local = _make_entry_point("local", dist_name="subshim")
        ep_subsonic = _make_entry_point("subsonic_upstream", dist_name="subshim")
        mocker.patch(
            "subshim.core.plugin_discovery.importlib.metadata.entry_points",
            return_value=[ep_local, ep_subsonic],
        )
        result = discover_entry_points()
        assert [ep.name for ep in result] == ["local", "subsonic_upstream"]


class TestCommunityProviderMatchingVersion:
    """Community-провайдер с совпадающей версией проходит."""

    def test_matching_version_passes(self, mocker: Any) -> None:
        """Provides-Extra: subshim-plugin-api-1 совпадает с PLUGIN_API_VERSION."""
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
    """Community-провайдеры пропускаются при проблемах с версией."""

    def test_mismatched_version_skipped(self, mocker: Any) -> None:
        """Provides-Extra: subshim-plugin-api-2 != PLUGIN_API_VERSION → skip."""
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

    def test_no_version_extra_skipped(self, mocker: Any) -> None:
        """Нет extra subshim-plugin-api-* → skip."""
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

    def test_multiple_version_extras_skipped(self, mocker: Any) -> None:
        """Более одного subshim-plugin-api-* → skip."""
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

    def test_dist_is_none_skipped(self, mocker: Any) -> None:
        """dist is None (неизвестный источник) — без метаданных версии → skip."""
        ep = _make_entry_point("yandex", dist_name=None)
        mocker.patch(
            "subshim.core.plugin_discovery.importlib.metadata.entry_points",
            return_value=[ep],
        )
        result = discover_entry_points()
        assert result == []


class TestMixedProviders:
    """Смешанный набор встроенных и community-провайдеров."""

    def test_builtin_pass_community_skipped(self, mocker: Any) -> None:
        """Встроенные проходят, community с несовпадением — нет."""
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
