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
from subshim.core.provider import ProviderFeature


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


class TestProviderFeature:
    """Перечисление ProviderFeature."""

    def test_enum_members(self) -> None:
        from subshim.core.provider import ProviderFeature

        assert ProviderFeature.SEARCH.value == "search"
        assert ProviderFeature.GET_TRACK.value == "get_track"
        assert ProviderFeature.GET_ALBUM.value == "get_album"
        assert ProviderFeature.GET_ARTIST.value == "get_artist"
        assert ProviderFeature.STREAM.value == "stream"
        assert ProviderFeature.COVER_ART.value == "cover_art"
        assert ProviderFeature.LIBRARY_TRACKS.value == "library_tracks"
        assert ProviderFeature.PLAYLISTS.value == "playlists"
        assert ProviderFeature.STARRED.value == "starred"
        assert ProviderFeature.RATINGS.value == "ratings"


class TestCapabilityValidation:
    """Валидация декларированных возможностей при загрузке."""

    def _make_provider_class(
        self,
        *,
        capabilities: set[ProviderFeature] | None = None,
        has_methods: bool = True,
    ) -> type:
        """Создать класс провайдера с заданными возможностями и методами."""
        declared_caps = capabilities

        class _Provider:
            id = "test_provider"
            name = "Test Provider"
            capabilities = declared_caps

            def __init__(self, config: dict[str, Any]) -> None:
                self.config = config

            if has_methods:

                async def search(self, query: str, *, limit: int = 20) -> list[Any]:
                    return []

                async def get_track(self, track_id: str) -> Any:
                    return None

                async def get_album(self, album_id: str) -> Any:
                    return None

                async def get_artist(self, artist_id: str) -> Any:
                    return None

                async def open_stream(
                    self, track_id: str, *, quality: Any = None
                ) -> Any:
                    return None

                async def get_cover(self, cover_id: str) -> Any:
                    return b""

                async def get_all_artists(self) -> list[Any]:
                    return []

                async def get_playlists(self) -> list[Any]:
                    return []

        return _Provider

    async def test_capability_with_method_loads(self, mocker: Any) -> None:
        """Декларированная возможность с соответствующим методом — загружается."""
        from subshim.core.provider import ProviderFeature

        provider_class = self._make_provider_class(
            capabilities={
                ProviderFeature.SEARCH,
                ProviderFeature.GET_TRACK,
                ProviderFeature.GET_ALBUM,
                ProviderFeature.GET_ARTIST,
                ProviderFeature.STREAM,
                ProviderFeature.COVER_ART,
                ProviderFeature.LIBRARY_TRACKS,
            }
        )

        ep = _make_entry_point("test_provider", load_return=provider_class)

        mocker.patch(
            "importlib.metadata.entry_points",
            return_value=[ep],
        )

        settings = _make_settings(
            [
                MagicMock(
                    type="test_provider", default=True, search_target=None, timeout=30
                )
            ]
        )

        registry = ProviderCandidateRegistry()
        core_registry = MagicMock()
        await registry.load_discovered(core_registry, settings)

        c = registry.get("test_provider")
        assert c is not None
        assert c.status == ProviderCandidateStatus.LOADED
        assert set(c.declared_capabilities or []) == {
            ProviderFeature.SEARCH,
            ProviderFeature.GET_TRACK,
            ProviderFeature.GET_ALBUM,
            ProviderFeature.GET_ARTIST,
            ProviderFeature.STREAM,
            ProviderFeature.COVER_ART,
            ProviderFeature.LIBRARY_TRACKS,
        }

    async def test_capability_without_method_fails(self, mocker: Any) -> None:
        """Декларированная возможность без метода — загрузка не удаётся."""
        from subshim.core.provider import ProviderFeature

        provider_class = self._make_provider_class(
            capabilities={ProviderFeature.SEARCH},
            has_methods=False,
        )

        ep = _make_entry_point("test_provider", load_return=provider_class)

        mocker.patch(
            "importlib.metadata.entry_points",
            return_value=[ep],
        )

        settings = _make_settings(
            [
                MagicMock(
                    type="test_provider", default=True, search_target=None, timeout=30
                )
            ]
        )

        registry = ProviderCandidateRegistry()
        core_registry = MagicMock()
        await registry.load_discovered(core_registry, settings)

        c = registry.get("test_provider")
        assert c is not None
        assert c.status == ProviderCandidateStatus.FAILED
        assert c.reason == "missing_method:search"
        assert c.declared_capabilities is None

    async def test_unknown_capability_fails(self, mocker: Any) -> None:
        """Неизвестная возможность — загрузка не удаётся, не пропуск."""
        from subshim.core.provider import ProviderFeature

        class _BadProvider:
            id = "bad_provider"
            name = "Bad Provider"
            capabilities = {"not_a_real_feature"}

            def __init__(self, config: dict[str, Any]) -> None:
                self.config = config

        ep = _make_entry_point("bad_provider", load_return=_BadProvider)

        mocker.patch(
            "importlib.metadata.entry_points",
            return_value=[ep],
        )

        settings = _make_settings(
            [
                MagicMock(
                    type="bad_provider", default=True, search_target=None, timeout=30
                )
            ]
        )

        registry = ProviderCandidateRegistry()
        core_registry = MagicMock()
        await registry.load_discovered(core_registry, settings)

        c = registry.get("bad_provider")
        assert c is not None
        assert c.status == ProviderCandidateStatus.FAILED
        assert c.reason == "unknown_capability:not_a_real_feature"
        assert c.declared_capabilities is None

    async def test_no_capabilities_declared_loads(self, mocker: Any) -> None:
        """Провайдер без декларированных возможностей загружается без них."""
        from subshim.core.provider import ProviderFeature

        provider_class = self._make_provider_class(capabilities=None)

        ep = _make_entry_point("test_provider", load_return=provider_class)

        mocker.patch(
            "importlib.metadata.entry_points",
            return_value=[ep],
        )

        settings = _make_settings(
            [
                MagicMock(
                    type="test_provider", default=True, search_target=None, timeout=30
                )
            ]
        )

        registry = ProviderCandidateRegistry()
        core_registry = MagicMock()
        await registry.load_discovered(core_registry, settings)

        c = registry.get("test_provider")
        assert c is not None
        assert c.status == ProviderCandidateStatus.LOADED
        assert c.declared_capabilities is None
