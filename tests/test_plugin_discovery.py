"""Тесты обнаружения провайдеров через Provides-Extra (эпик 2.1.1)."""

from __future__ import annotations

import logging
import sys
from typing import Any
from unittest.mock import MagicMock

import importlib.metadata
import pytest
from _pytest.logging import LogCaptureFixture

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


def _assert_skipped(
    ep: MagicMock,
    caplog: LogCaptureFixture,
    before_modules: set[str],
    *,
    reason: str,
    declared: str | None,
    expected: str,
) -> None:
    """Проверить, что провайдер пропущен: нет загрузки кода, есть warning."""
    assert caplog.records
    skipped = [r for r in caplog.records if r.getMessage() == "plugin_api_skipped"]
    assert skipped, "ожидался warning plugin_api_skipped"
    rec = skipped[0]
    assert getattr(rec, "provider", None) == ep.name
    assert getattr(rec, "reason", None) == reason
    assert getattr(rec, "declared", None) == declared
    assert getattr(rec, "expected", None) == expected
    ep.load.assert_not_called()
    # Наш код не должен импортировать модуль провайдера (isolation).
    new_modules = set(sys.modules) - before_modules
    provider_module = f"subshim.providers.{ep.name}"
    assert provider_module not in new_modules, (
        f"модуль {provider_module} был импортирован discovery, хотя должен быть пропущен"
    )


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
    """Community-провайдеры пропускаются при проблемах с версией.

    Для каждого пропуска проверяется:
    - результат пустой;
    - код провайдера не загружался (ep.load не вызывался, модуль не добавлен в sys.modules);
    - зафиксирован warning plugin_api_skipped с причиной и версиями.
    """

    def test_mismatched_version_skipped(
        self, mocker: Any, caplog: LogCaptureFixture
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
        with caplog.at_level(logging.WARNING):
            result = discover_entry_points()
        assert result == []
        _assert_skipped(
            ep,
            caplog,
            before_modules,
            reason="version_mismatch",
            declared="2",
            expected="1",
        )

    def test_no_version_extra_skipped(
        self, mocker: Any, caplog: LogCaptureFixture
    ) -> None:
        """Нет extra subshim-plugin-api-* → skip."""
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
        with caplog.at_level(logging.WARNING):
            result = discover_entry_points()
        assert result == []
        _assert_skipped(
            ep,
            caplog,
            before_modules,
            reason="no_or_multiple_plugin_api_extra",
            declared=None,
            expected="1",
        )

    def test_multiple_version_extras_skipped(
        self, mocker: Any, caplog: LogCaptureFixture
    ) -> None:
        """Более одного subshim-plugin-api-* → skip."""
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
        with caplog.at_level(logging.WARNING):
            result = discover_entry_points()
        assert result == []
        _assert_skipped(
            ep,
            caplog,
            before_modules,
            reason="no_or_multiple_plugin_api_extra",
            declared=None,
            expected="1",
        )

    def test_dist_is_none_skipped(self, mocker: Any, caplog: LogCaptureFixture) -> None:
        """dist is None (неизвестный источник) — без метаданных версии → skip."""
        before_modules = set(sys.modules)
        ep = _make_entry_point("yandex", dist_name=None)
        mocker.patch(
            "subshim.core.plugin_discovery.importlib.metadata.entry_points",
            return_value=[ep],
        )
        with caplog.at_level(logging.WARNING):
            result = discover_entry_points()
        assert result == []
        _assert_skipped(
            ep,
            caplog,
            before_modules,
            reason="no_or_multiple_plugin_api_extra",
            declared=None,
            expected="1",
        )


class TestMixedProviders:
    """Смешанный набор встроенных и community-провайдеров."""

    def test_builtin_pass_community_skipped(
        self, mocker: Any, caplog: LogCaptureFixture
    ) -> None:
        """Встроенные проходят, community с несовпадением — нет."""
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
        with caplog.at_level(logging.WARNING):
            result = discover_entry_points()
        assert [ep.name for ep in result] == ["local"]
        _assert_skipped(
            ep_community,
            caplog,
            before_modules,
            reason="version_mismatch",
            declared="9",
            expected="1",
        )
