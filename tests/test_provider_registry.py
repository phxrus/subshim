"""Tests for the candidate registry and provider load isolation (epic 2.1.2)."""

from __future__ import annotations

import importlib.metadata
from typing import Any
from unittest.mock import MagicMock

import pytest

from subshim.core.provider import ProviderFeature
from subshim.core.provider_registry import (
    ProviderCandidate,
    ProviderCandidateRegistry,
    ProviderCandidateStatus,
    ProviderConfigError,
)


def _make_entry_point(
    name: str,
    *,
    dist_name: str | None = "subshim",
    provides_extra: list[str] | None = None,
    load_side_effect: BaseException | None = None,
    load_return: Any = None,
) -> MagicMock:
    """Fake entry point of the subshim.providers group."""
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


def _make_upstream(provider: str, quality: str = "LOW") -> MagicMock:
    upstream = MagicMock()
    upstream.name = provider
    upstream.type = provider
    upstream.default = False
    upstream.search_target = True
    upstream.timeout = None
    upstream.model_dump.return_value = {"extra": {"quality": quality}}
    return upstream


class TestProviderCandidate:
    """Fields of ProviderCandidate."""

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
    """ProviderCandidateRegistry: registration, lookup, loading."""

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
        """A built-in provider passes and gets instantiated."""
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
        """A community provider with a matching version passes."""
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
                    model_dump=MagicMock(
                        return_value={"extra": {"quality": "MP3_320"}}
                    ),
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
        provider_class.assert_called_once_with({"extra": {"quality": "MP3_320"}})

    async def test_load_discovered_version_mismatch_skipped(self, mocker: Any) -> None:
        """Version mismatch → SKIPPED, code is not loaded."""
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
        """No subshim-plugin-api-* extra → SKIPPED with no_plugin_api_extra."""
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
        """More than one extra → SKIPPED with multiple_plugin_api_extra."""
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
        """Import failure → FAILED with the error text, startup does not crash."""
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
        await registry.load_discovered(core_registry, settings)  # does not crash

        c = registry.get("yandex")
        assert c is not None
        assert c.status == ProviderCandidateStatus.FAILED
        assert c.reason == "load_failed"
        assert c.error is not None
        assert "No module named 'httpx'" in c.error
        core_registry.register.assert_not_called()

    async def test_load_discovered_init_failure_isolated(self, mocker: Any) -> None:
        """Provider init failure → FAILED, startup does not crash."""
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
        await registry.load_discovered(core_registry, settings)  # does not crash

        c = registry.get("yandex")
        assert c is not None
        assert c.status == ProviderCandidateStatus.FAILED
        assert c.reason == "load_failed"
        assert c.error is not None
        assert "bad token" in c.error
        core_registry.register.assert_not_called()

    @pytest.mark.parametrize(
        ("provider", "error"),
        [
            ("yandex", "Unknown Yandex quality: 'LOW'"),
            ("kion", "Unknown KION quality: 'LOW'"),
            ("zvuk", "Zvuk quality must be one of: high, mid, lossless (flac)"),
        ],
    )
    async def test_load_discovered_invalid_quality_fails_fast(
        self,
        mocker: Any,
        provider: str,
        error: str,
    ) -> None:
        """Invalid provider quality raises instead of disabling the provider."""
        provider_class = MagicMock(side_effect=ValueError(error))
        ep = _make_entry_point(
            provider,
            dist_name=f"subshim-provider-{provider}",
            provides_extra=["subshim-plugin-api-1"],
            load_return=provider_class,
        )
        mocker.patch(
            "subshim.core.provider_registry.importlib.metadata.entry_points",
            return_value=[ep],
        )
        settings = _make_settings(upstreams=[_make_upstream(provider)])
        core_registry = MagicMock()
        registry = ProviderCandidateRegistry()

        with pytest.raises(ProviderConfigError) as exc_info:
            await registry.load_discovered(core_registry, settings)

        message = str(exc_info.value)
        assert f"Provider '{provider}'" in message
        assert f"upstream '{provider}'" in message
        assert error in message
        assert f"SUBSHIM_{provider.upper()}_QUALITY" in message
        assert "extra.quality" in message
        assert "MP3_320" in message
        candidate = registry.get(provider)
        assert candidate is not None
        assert candidate.status == ProviderCandidateStatus.FAILED
        assert candidate.reason == "config_error"
        assert candidate.error == message
        core_registry.register.assert_not_called()

    async def test_load_providers_propagates_config_error(self, mocker: Any) -> None:
        """The startup loader does not swallow a provider config error."""
        from subshim.api import main as api_main

        provider_class = MagicMock(
            side_effect=ValueError("Unknown Yandex quality: 'LOW'")
        )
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
        settings = _make_settings(upstreams=[_make_upstream("yandex")])
        core_registry = MagicMock()
        mocker.patch.object(
            api_main, "get_provider_registry", return_value=core_registry
        )
        mocker.patch.object(api_main, "get_settings", return_value=settings)
        mocker.patch.object(api_main, "_provider_candidate_registry", None)

        with pytest.raises(ProviderConfigError, match="SUBSHIM_YANDEX_QUALITY"):
            await api_main._load_providers()

        assert api_main._provider_candidate_registry is None
        core_registry.register.assert_not_called()

    async def test_load_discovered_no_config_skipped(self, mocker: Any) -> None:
        """No upstream config → SKIPPED with no_config."""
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
        settings = _make_settings(upstreams=[])  # no config for yandex
        core_registry = MagicMock()

        registry = ProviderCandidateRegistry()
        await registry.load_discovered(core_registry, settings)

        c = registry.get("yandex")
        assert c is not None
        assert c.status == ProviderCandidateStatus.SKIPPED
        assert c.reason == "no_config"
        core_registry.register.assert_not_called()

    async def test_load_discovered_mixed(self, mocker: Any) -> None:
        """Mixed set: the built-in loads, the community one with a mismatch —
        skipped."""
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
    """Enumeration of ProviderFeature."""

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
        assert ProviderFeature.LYRICS.value == "lyrics"
        assert ProviderFeature.SEARCH_OFFSETS.value == "search_offsets"
        assert ProviderFeature.ALBUM_LIST_BY_YEAR.value == "album_list_by_year"
        assert ProviderFeature.ACOUSTID.value == "acoustid"
        assert ProviderFeature.BPM.value == "bpm"
        assert ProviderFeature.MOOD.value == "mood"
        assert ProviderFeature.GENRE.value == "genre"

    def test_capability_method_map_entries(self) -> None:
        from subshim.core.provider import CAPABILITY_METHOD_MAP, ProviderFeature

        assert CAPABILITY_METHOD_MAP[ProviderFeature.SEARCH_OFFSETS] == ["search_page"]
        assert CAPABILITY_METHOD_MAP[ProviderFeature.ALBUM_LIST_BY_YEAR] == [
            "get_album_list_by_year"
        ]


class TestCapabilityValidation:
    """Validation of declared capabilities at load time."""

    def _make_provider_class(
        self,
        *,
        capabilities: set[ProviderFeature] | None = None,
        has_methods: bool = True,
    ) -> type:
        """Create a provider class with the given capabilities and methods."""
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

                async def search_page(self, query: str) -> Any:
                    return None

                async def get_album_list_by_year(self) -> list[Any]:
                    return []

        return _Provider

    async def test_capability_with_method_loads(self, mocker: Any) -> None:
        """A declared capability with a matching method — the provider loads."""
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
        """A declared capability without the method — the load fails."""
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

    async def test_ratings_capability_without_methods_fails(self, mocker: Any) -> None:
        """RATINGS maps to set_rating/scrobble, so a provider without them fails."""
        from subshim.core.provider import ProviderFeature

        provider_class = self._make_provider_class(
            capabilities={ProviderFeature.RATINGS},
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
        assert c.reason == "missing_method:ratings"
        assert c.declared_capabilities is None

    async def test_search_offsets_and_year_capabilities_with_methods_load(
        self, mocker: Any
    ) -> None:
        """Declaring SEARCH_OFFSETS and ALBUM_LIST_BY_YEAR with methods loads."""
        from subshim.core.provider import ProviderFeature

        provider_class = self._make_provider_class(
            capabilities={
                ProviderFeature.SEARCH_OFFSETS,
                ProviderFeature.ALBUM_LIST_BY_YEAR,
            }
        )

        ep = _make_entry_point("test_provider", load_return=provider_class)
        mocker.patch("importlib.metadata.entry_points", return_value=[ep])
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
            ProviderFeature.SEARCH_OFFSETS,
            ProviderFeature.ALBUM_LIST_BY_YEAR,
        }

    async def test_search_offsets_capability_without_method_fails(
        self, mocker: Any
    ) -> None:
        """SEARCH_OFFSETS without search_page fails the load check."""
        from subshim.core.provider import ProviderFeature

        provider_class = self._make_provider_class(
            capabilities={ProviderFeature.SEARCH_OFFSETS},
            has_methods=False,
        )

        ep = _make_entry_point("test_provider", load_return=provider_class)
        mocker.patch("importlib.metadata.entry_points", return_value=[ep])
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
        assert c.reason == "missing_method:search_offsets"
        assert c.declared_capabilities is None

    async def test_album_list_by_year_capability_without_method_fails(
        self, mocker: Any
    ) -> None:
        """ALBUM_LIST_BY_YEAR without get_album_list_by_year fails the load check."""
        from subshim.core.provider import ProviderFeature

        provider_class = self._make_provider_class(
            capabilities={ProviderFeature.ALBUM_LIST_BY_YEAR},
            has_methods=False,
        )

        ep = _make_entry_point("test_provider", load_return=provider_class)
        mocker.patch("importlib.metadata.entry_points", return_value=[ep])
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
        assert c.reason == "missing_method:album_list_by_year"
        assert c.declared_capabilities is None

    async def test_unknown_capability_fails(self, mocker: Any) -> None:
        """An unknown capability — the load fails, it is not a skip."""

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

    async def test_enricher_feature_without_mapped_method_fails(
        self, mocker: Any
    ) -> None:
        """A MusicProvider declaring an enricher-only feature fails ('no mapped
        method'): each of the four new members is not in
        CAPABILITY_METHOD_MAP and fails the load check on its own."""
        from subshim.core.provider import CAPABILITY_METHOD_MAP, ProviderFeature

        for feature in (
            ProviderFeature.ACOUSTID,
            ProviderFeature.BPM,
            ProviderFeature.MOOD,
            ProviderFeature.GENRE,
        ):
            assert feature not in CAPABILITY_METHOD_MAP
            provider_class = self._make_provider_class(
                capabilities={feature}, has_methods=False
            )

            ep = _make_entry_point("test_provider", load_return=provider_class)

            mocker.patch(
                "importlib.metadata.entry_points",
                return_value=[ep],
            )

            settings = _make_settings(
                [
                    MagicMock(
                        type="test_provider",
                        default=True,
                        search_target=None,
                        timeout=30,
                    )
                ]
            )

            registry = ProviderCandidateRegistry()
            core_registry = MagicMock()
            await registry.load_discovered(core_registry, settings)

            c = registry.get("test_provider")
            assert c is not None
            assert c.status == ProviderCandidateStatus.FAILED
            assert c.reason == f"no_mapped_method:{feature.value}"
            assert c.declared_capabilities is None

    async def test_no_capabilities_declared_loads(self, mocker: Any) -> None:
        """A provider with no declared capabilities loads without any."""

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
