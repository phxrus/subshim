"""Тесты реестра кандидатов и изоляции загрузки провайдеров (эпик 2.1.2)."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import importlib.metadata
import pytest

from subshim.core.provider_registry import (
    ProviderCandidate,
    ProviderCandidateRegistry,
    ProviderCandidateStatus,
)


def _make_entry_point(
    name: str,
    *,
    dist_name: str | None = "subshim",
    provides_extra: list[str] | None = None,
    load_side_effect: BaseException | None = None,
    load_return: Any = None,
) -> MagicMock:
    """Фейковый entry point группы subshim.providers."""
    dist = MagicMock()
    metadata = MagicMock()

    def get(key: str, default: Any = None) -> Any:
        if key == "Name":
            return dist_name
        return default

    def get_all(key: str, default: Any = None) -> list[Any]:
        if key == "Provides-Extra":
            return provides_extra or []
        return default or []

    metadata.get = get
    metadata.get_all = get_all
    dist.metadata = metadata

    ep = MagicMock(spec=importlib.metadata.EntryPoint)
    ep.name = name
    ep.group = "subshim.providers"
    ep.dist = dist
    if load_side_effect is not None:
        ep.load = MagicMock(side_effect=load_side_effect)
    else:
        ep.load = MagicMock(
            return_value=load_return if load_return is not None else MagicMock()
        )
    return ep


def _make_settings(upstreams: list[Any] | None = None) -> MagicMock:
    settings = MagicMock()
    settings.upstreams = upstreams or []
    return settings


class TestProviderCandidate:
    """Поля ProviderCandidate."""

    def test_fields_defaults(self) -> None:
        c = ProviderCandidate(name="yandex", source="yandex-pkg#yandex")
        assert c.name == "yandex"
        assert c.id is None
        assert c.source == "yandex-pkg#yandex"
        assert c.declared_plugin_api is None
        assert c.status == ProviderCandidateStatus.PENDING
        assert c.reason is None
        assert c.error is None

    def test_status_enum_values(self) -> None:
        assert ProviderCandidateStatus.PENDING.value == "pending"
        assert ProviderCandidateStatus.LOADED.value == "loaded"
        assert ProviderCandidateStatus.FAILED.value == "failed"
        assert ProviderCandidateStatus.SKIPPED.value == "skipped"


class TestProviderCandidateRegistry:
    """ProviderCandidateRegistry: регистрация, получение, загрузка."""

    def test_register_and_get(self) -> None:
        registry = ProviderCandidateRegistry()
        c = ProviderCandidate(name="local", source="subshim#local")
        registry.register_candidate(c)
        assert registry.get("local") is c
        assert registry.candidates() == [c]
        assert registry.get("unknown") is None

    def test_register_overwrites_by_name(self) -> None:
        registry = ProviderCandidateRegistry()
        c1 = ProviderCandidate(name="x", source="a#x")
        c2 = ProviderCandidate(name="x", source="b#x")
        registry.register_candidate(c1)
        registry.register_candidate(c2)
        assert registry.get("x") is c2
        assert len(registry.candidates()) == 1

    async def test_load_discovered_builtin_loaded(self, mocker: Any) -> None:
        """Built-in провайдер проходит и инстанцируется."""
        provider = MagicMock()
        provider.id = "local"
        provider_class = MagicMock(return_value=provider)
        ep = _make_entry_point("local", dist_name="subshim", load_return=provider_class)
        mocker.patch(
            "subshim.core.provider_registry.importlib.metadata.entry_points",
            return_value=[ep],
        )
        settings = _make_settings(
            upstreams=[
                MagicMock(
                    type="local",
                    default=True,
                    search_target=True,
                    timeout=None,
                    model_dump=MagicMock(return_value={}),
                )
            ]
        )
        core_registry = MagicMock()

        registry = ProviderCandidateRegistry()
        await registry.load_discovered(core_registry, settings)

        c = registry.get("local")
        assert c is not None
        assert c.status == ProviderCandidateStatus.LOADED
        assert c.id == "local"
        assert c.error is None
        provider_class.assert_called_once_with({})
        core_registry.register.assert_called_once()

    async def test_load_discovered_community_matching_loaded(self, mocker: Any) -> None:
        """Community-провайдер с совпадающей версией проходит."""
        provider = MagicMock()
        provider.id = "yandex"
        provider_class = MagicMock(return_value=provider)
        ep = _make_entry_point(
            "yandex",
            dist_name="subshim-provider-yandex",
            provides_extra=["subshim-plugin-api-1"],
            load_return=provider_class,
        )
        mocker.patch(
            "subshim.core.provider_registry.importlib.metadata.entry_points",
            return_value=[ep],
        )
        settings = _make_settings(
            upstreams=[
                MagicMock(
                    type="yandex",
                    default=False,
                    search_target=True,
                    timeout=None,
                    model_dump=MagicMock(return_value={}),
                )
            ]
        )
        core_registry = MagicMock()

        registry = ProviderCandidateRegistry()
        await registry.load_discovered(core_registry, settings)

        c = registry.get("yandex")
        assert c is not None
        assert c.status == ProviderCandidateStatus.LOADED
        assert c.declared_plugin_api == "1"
        assert c.source == "subshim-provider-yandex#yandex"

    async def test_load_discovered_version_mismatch_skipped(self, mocker: Any) -> None:
        """Несовпадение версии → SKIPPED, код не загружается."""
        ep = _make_entry_point(
            "yandex",
            dist_name="subshim-provider-yandex",
            provides_extra=["subshim-plugin-api-2"],
        )
        mocker.patch(
            "subshim.core.provider_registry.importlib.metadata.entry_points",
            return_value=[ep],
        )
        settings = _make_settings()
        core_registry = MagicMock()

        registry = ProviderCandidateRegistry()
        await registry.load_discovered(core_registry, settings)

        c = registry.get("yandex")
        assert c is not None
        assert c.status == ProviderCandidateStatus.SKIPPED
        assert c.reason == "version_mismatch"
        assert c.declared_plugin_api == "2"
        ep.load.assert_not_called()
        core_registry.register.assert_not_called()

    async def test_load_discovered_no_plugin_api_extra_skipped(
        self, mocker: Any
    ) -> None:
        """Нет extra subshim-plugin-api-* → SKIPPED с no_plugin_api_extra."""
        ep = _make_entry_point(
            "yandex",
            dist_name="subshim-provider-yandex",
            provides_extra=["some-other-extra"],
        )
        mocker.patch(
            "subshim.core.provider_registry.importlib.metadata.entry_points",
            return_value=[ep],
        )
        settings = _make_settings()
        core_registry = MagicMock()

        registry = ProviderCandidateRegistry()
        await registry.load_discovered(core_registry, settings)

        c = registry.get("yandex")
        assert c is not None
        assert c.status == ProviderCandidateStatus.SKIPPED
        assert c.reason == "no_plugin_api_extra"
        ep.load.assert_not_called()

    async def test_load_discovered_multiple_plugin_api_extras_skipped(
        self, mocker: Any
    ) -> None:
        """Более одного extra → SKIPPED с multiple_plugin_api_extra."""
        ep = _make_entry_point(
            "yandex",
            dist_name="subshim-provider-yandex",
            provides_extra=["subshim-plugin-api-1", "subshim-plugin-api-2"],
        )
        mocker.patch(
            "subshim.core.provider_registry.importlib.metadata.entry_points",
            return_value=[ep],
        )
        settings = _make_settings()
        core_registry = MagicMock()

        registry = ProviderCandidateRegistry()
        await registry.load_discovered(core_registry, settings)

        c = registry.get("yandex")
        assert c is not None
        assert c.status == ProviderCandidateStatus.SKIPPED
        assert c.reason == "multiple_plugin_api_extra"
        ep.load.assert_not_called()

    async def test_load_discovered_import_failure_isolated(self, mocker: Any) -> None:
        """Падение при импорте → FAILED с текстом ошибки, старт не роняется."""
        ep = _make_entry_point(
            "yandex",
            dist_name="subshim-provider-yandex",
            provides_extra=["subshim-plugin-api-1"],
            load_side_effect=ImportError("No module named 'httpx'"),
        )
        mocker.patch(
            "subshim.core.provider_registry.importlib.metadata.entry_points",
            return_value=[ep],
        )
        settings = _make_settings()
        core_registry = MagicMock()

        registry = ProviderCandidateRegistry()
        await registry.load_discovered(core_registry, settings)  # не падает

        c = registry.get("yandex")
        assert c is not None
        assert c.status == ProviderCandidateStatus.FAILED
        assert c.reason == "load_failed"
        assert c.error is not None
        assert "No module named 'httpx'" in c.error
        core_registry.register.assert_not_called()

    async def test_load_discovered_init_failure_isolated(self, mocker: Any) -> None:
        """Падение при инициализации провайдера → FAILED, старт не роняется."""
        provider_class = MagicMock(side_effect=RuntimeError("bad token"))
        ep = _make_entry_point(
            "yandex",
            dist_name="subshim-provider-yandex",
            provides_extra=["subshim-plugin-api-1"],
            load_return=provider_class,
        )
        mocker.patch(
            "subshim.core.provider_registry.importlib.metadata.entry_points",
            return_value=[ep],
        )
        settings = _make_settings(
            upstreams=[
                MagicMock(
                    type="yandex",
                    default=False,
                    search_target=True,
                    timeout=None,
                    model_dump=MagicMock(return_value={}),
                )
            ]
        )
        core_registry = MagicMock()

        registry = ProviderCandidateRegistry()
        await registry.load_discovered(core_registry, settings)  # не падает

        c = registry.get("yandex")
        assert c is not None
        assert c.status == ProviderCandidateStatus.FAILED
        assert c.reason == "load_failed"
        assert c.error is not None
        assert "bad token" in c.error
        core_registry.register.assert_not_called()

    async def test_load_discovered_no_config_skipped(self, mocker: Any) -> None:
        """Нет конфига upstream'а → SKIPPED с no_config."""
        provider_class = MagicMock()
        ep = _make_entry_point(
            "yandex",
            dist_name="subshim-provider-yandex",
            provides_extra=["subshim-plugin-api-1"],
            load_return=provider_class,
        )
        mocker.patch(
            "subshim.core.provider_registry.importlib.metadata.entry_points",
            return_value=[ep],
        )
        settings = _make_settings(upstreams=[])  # нет конфига для yandex
        core_registry = MagicMock()

        registry = ProviderCandidateRegistry()
        await registry.load_discovered(core_registry, settings)

        c = registry.get("yandex")
        assert c is not None
        assert c.status == ProviderCandidateStatus.SKIPPED
        assert c.reason == "no_config"
        core_registry.register.assert_not_called()

    async def test_load_discovered_mixed(self, mocker: Any) -> None:
        """Смешанный набор: built-in загружается, community с несовпадением — skipped."""
        local_provider = MagicMock()
        local_provider.id = "local"
        local_class = MagicMock(return_value=local_provider)
        ep_local = _make_entry_point(
            "local", dist_name="subshim", load_return=local_class
        )
        ep_yandex = _make_entry_point(
            "yandex",
            dist_name="subshim-provider-yandex",
            provides_extra=["subshim-plugin-api-9"],
        )
        mocker.patch(
            "subshim.core.provider_registry.importlib.metadata.entry_points",
            return_value=[ep_local, ep_yandex],
        )
        settings = _make_settings(
            upstreams=[
                MagicMock(
                    type="local",
                    default=True,
                    search_target=True,
                    timeout=None,
                    model_dump=MagicMock(return_value={}),
                )
            ]
        )
        core_registry = MagicMock()

        registry = ProviderCandidateRegistry()
        await registry.load_discovered(core_registry, settings)

        c_local = registry.get("local")
        c_yandex = registry.get("yandex")
        assert c_local is not None
        assert c_yandex is not None
        assert c_local.status == ProviderCandidateStatus.LOADED
        assert c_local.id == "local"
        assert c_yandex.status == ProviderCandidateStatus.SKIPPED
        assert c_yandex.reason == "version_mismatch"
        core_registry.register.assert_called_once()
