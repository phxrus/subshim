"""Tests for the enricher candidate registry and load isolation."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from subshim.core.config import EnricherConfig, EnrichmentConfig
from subshim.core.enricher import (
    ENRICHER_FEATURES,
    MetadataPatch,
)
from subshim.core.enricher_registry import (
    EnricherCandidate,
    EnricherCandidateRegistry,
    EnricherCandidateStatus,
)
from subshim.core.models import Track
from subshim.core.provider import ProviderFeature


def _make_entry_point(
    name: str,
    *,
    dist_name: str | None = "subshim",
    provides_extra: list[str] | None = None,
    load_side_effect: BaseException | None = None,
    load_return: Any = None,
) -> Any:
    """Fake entry point of the subshim.enrichers group."""
    import importlib.metadata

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
    ep.group = "subshim.enrichers"
    ep.dist = dist
    if load_side_effect is not None:
        ep.load = MagicMock(side_effect=load_side_effect)
    else:
        ep.load = MagicMock(
            return_value=load_return if load_return is not None else MagicMock()
        )
    return ep


class _GoodEnricher:
    id = "acoustid"
    name = "AcoustID Enricher"
    capabilities = frozenset({ProviderFeature.ACOUSTID})
    priority = 50

    async def enrich(self, track: Track, *, audio: object = None) -> MetadataPatch:
        return MetadataPatch()


class _BadCapabilityEnricher:
    id = "bad_caps"
    name = "Bad Caps"
    capabilities = frozenset({"not_a_real_feature"})


class _ProviderOnlyFeatureEnricher:
    id = "provider_only"
    name = "Provider Only"
    capabilities = frozenset({ProviderFeature.SEARCH})


class _MissingEnrichEnricher:
    id = "no_enrich"
    name = "No Enrich"
    capabilities = ENRICHER_FEATURES


class _DuplicateEnricher:
    id = "acoustid"
    name = "AcoustID Duplicate"
    capabilities = frozenset({ProviderFeature.BPM})

    async def enrich(self, track: Track, *, audio: object = None) -> MetadataPatch:
        return MetadataPatch()


class _BadInitEnricher:
    id = "bad_init"
    name = "Bad Init"
    capabilities = frozenset({ProviderFeature.BPM})

    def __init__(self) -> None:
        raise RuntimeError("cannot construct")

    async def enrich(self, track: Track, *, audio: object = None) -> MetadataPatch:
        return MetadataPatch()


class TestEnricherCandidate:
    """Fields of EnricherCandidate."""

    def test_fields_defaults(self) -> None:
        c = EnricherCandidate(
            name="acoustid", source="subshim-enricher-acoustid#acoustid"
        )
        assert c.name == "acoustid"
        assert c.id is None
        assert c.source == "subshim-enricher-acoustid#acoustid"
        assert c.declared_plugin_api is None
        assert c.declared_capabilities is None
        assert c.priority is None
        assert c.status == EnricherCandidateStatus.PENDING
        assert c.reason is None
        assert c.error is None

    def test_status_enum_values(self) -> None:
        assert EnricherCandidateStatus.PENDING.value == "pending"
        assert EnricherCandidateStatus.LOADED.value == "loaded"
        assert EnricherCandidateStatus.FAILED.value == "failed"
        assert EnricherCandidateStatus.SKIPPED.value == "skipped"


class TestEnricherCandidateRegistry:
    """EnricherCandidateRegistry: registration, lookup, loading."""

    def test_register_and_get(self) -> None:
        registry = EnricherCandidateRegistry()
        c = EnricherCandidate(name="acoustid", source="subshim#acoustid")
        registry.register_candidate(c)
        assert registry.get("acoustid") is c
        assert registry.candidates() == [c]
        assert registry.get("unknown") is None

    def test_register_overwrites_by_name(self) -> None:
        registry = EnricherCandidateRegistry()
        c1 = EnricherCandidate(name="x", source="a#x")
        c2 = EnricherCandidate(name="x", source="b#x")
        registry.register_candidate(c1)
        registry.register_candidate(c2)
        assert registry.get("x") is c2
        assert len(registry.candidates()) == 1

    async def test_load_discovered_ok(self, mocker: Any) -> None:
        """A valid enricher loads with its id, capabilities, priority."""
        ep = _make_entry_point(
            "acoustid",
            dist_name="subshim-enricher-acoustid",
            provides_extra=["subshim-plugin-api-1"],
            load_return=_GoodEnricher,
        )
        mocker.patch(
            "subshim.core.enricher_registry.importlib.metadata.entry_points",
            return_value=[ep],
        )

        registry = EnricherCandidateRegistry()
        await registry.load_discovered()

        c = registry.get("acoustid")
        assert c is not None
        assert c.status == EnricherCandidateStatus.LOADED
        assert c.id == "acoustid"
        assert c.declared_plugin_api == "1"
        assert c.source == "subshim-enricher-acoustid#acoustid"
        assert set(c.declared_capabilities or []) == {ProviderFeature.ACOUSTID}
        assert c.priority == 50
        assert c.error is None
        assert isinstance(registry.instance_for("acoustid"), _GoodEnricher)

    async def test_load_discovered_import_failure_isolated(self, mocker: Any) -> None:
        """Import failure -> FAILED with the error text, startup does not crash."""
        ep = _make_entry_point(
            "acoustid",
            dist_name="subshim-enricher-acoustid",
            provides_extra=["subshim-plugin-api-1"],
            load_side_effect=ImportError("No module named 'fpcalc'"),
        )
        mocker.patch(
            "subshim.core.enricher_registry.importlib.metadata.entry_points",
            return_value=[ep],
        )

        registry = EnricherCandidateRegistry()
        await registry.load_discovered()  # does not crash

        c = registry.get("acoustid")
        assert c is not None
        assert c.status == EnricherCandidateStatus.FAILED
        assert c.reason == "load_failed"
        assert c.error is not None
        assert "No module named 'fpcalc'" in c.error

    async def test_load_discovered_instantiation_failure_isolated(
        self, mocker: Any
    ) -> None:
        """Instantiation failure -> FAILED, no instance, siblings unaffected."""
        ep_bad = _make_entry_point(
            "bad_init",
            dist_name="subshim-enricher-bad-init",
            provides_extra=["subshim-plugin-api-1"],
            load_return=_BadInitEnricher,
        )
        ep_good = _make_entry_point(
            "acoustid",
            dist_name="subshim-enricher-acoustid",
            provides_extra=["subshim-plugin-api-1"],
            load_return=_GoodEnricher,
        )
        mocker.patch(
            "subshim.core.enricher_registry.importlib.metadata.entry_points",
            return_value=[ep_bad, ep_good],
        )

        registry = EnricherCandidateRegistry()
        await registry.load_discovered()  # does not crash

        c_bad = registry.get("bad_init")
        assert c_bad is not None
        assert c_bad.status == EnricherCandidateStatus.FAILED
        assert c_bad.reason == "load_failed"
        assert c_bad.error is not None
        assert "cannot construct" in c_bad.error
        assert registry.instance_for("bad_init") is None

        c_good = registry.get("acoustid")
        assert c_good is not None
        assert c_good.status == EnricherCandidateStatus.LOADED
        assert isinstance(registry.instance_for("acoustid"), _GoodEnricher)

    async def test_load_discovered_invalid_capabilities_fails(
        self, mocker: Any
    ) -> None:
        """Invalid capabilities via check_enricher_capabilities -> FAILED."""
        ep = _make_entry_point(
            "bad_caps",
            dist_name="subshim-enricher-bad",
            provides_extra=["subshim-plugin-api-1"],
            load_return=_BadCapabilityEnricher,
        )
        mocker.patch(
            "subshim.core.enricher_registry.importlib.metadata.entry_points",
            return_value=[ep],
        )

        registry = EnricherCandidateRegistry()
        await registry.load_discovered()

        c = registry.get("bad_caps")
        assert c is not None
        assert c.status == EnricherCandidateStatus.FAILED
        assert c.reason == "load_failed"
        assert c.error is not None

    async def test_load_discovered_provider_only_capability_fails(
        self, mocker: Any
    ) -> None:
        """A provider-only feature (SEARCH) fails the enricher load check."""
        ep = _make_entry_point(
            "provider_only",
            dist_name="subshim-enricher-bad",
            provides_extra=["subshim-plugin-api-1"],
            load_return=_ProviderOnlyFeatureEnricher,
        )
        mocker.patch(
            "subshim.core.enricher_registry.importlib.metadata.entry_points",
            return_value=[ep],
        )

        registry = EnricherCandidateRegistry()
        await registry.load_discovered()

        c = registry.get("provider_only")
        assert c is not None
        assert c.status == EnricherCandidateStatus.FAILED
        assert c.error is not None

    async def test_load_discovered_missing_enrich_fails(self, mocker: Any) -> None:
        """Declared enricher feature with no enrich implementation -> FAILED."""
        ep = _make_entry_point(
            "no_enrich",
            dist_name="subshim-enricher-no-enrich",
            provides_extra=["subshim-plugin-api-1"],
            load_return=_MissingEnrichEnricher,
        )
        mocker.patch(
            "subshim.core.enricher_registry.importlib.metadata.entry_points",
            return_value=[ep],
        )

        registry = EnricherCandidateRegistry()
        await registry.load_discovered()

        c = registry.get("no_enrich")
        assert c is not None
        assert c.status == EnricherCandidateStatus.FAILED
        assert c.error is not None

    async def test_load_discovered_duplicate_id_fails(self, mocker: Any) -> None:
        """Two entry points with the same enricher id -> second is FAILED."""
        ep_a = _make_entry_point(
            "acoustid",
            dist_name="subshim-enricher-a",
            provides_extra=["subshim-plugin-api-1"],
            load_return=_GoodEnricher,
        )
        ep_b = _make_entry_point(
            "acoustid_b",
            dist_name="subshim-enricher-b",
            provides_extra=["subshim-plugin-api-1"],
            load_return=_DuplicateEnricher,
        )
        mocker.patch(
            "subshim.core.enricher_registry.importlib.metadata.entry_points",
            return_value=[ep_a, ep_b],
        )

        registry = EnricherCandidateRegistry()
        await registry.load_discovered()

        c_a = registry.get("acoustid")
        c_b = registry.get("acoustid_b")
        assert c_a is not None and c_b is not None
        assert c_a.status == EnricherCandidateStatus.LOADED
        assert c_b.status == EnricherCandidateStatus.FAILED
        assert c_b.reason == "duplicate_id"

    async def test_load_discovered_skipped(self, mocker: Any) -> None:
        """Version mismatch -> SKIPPED, code is not loaded."""
        ep = _make_entry_point(
            "acoustid",
            dist_name="subshim-enricher-acoustid",
            provides_extra=["subshim-plugin-api-2"],
        )
        mocker.patch(
            "subshim.core.enricher_registry.importlib.metadata.entry_points",
            return_value=[ep],
        )

        registry = EnricherCandidateRegistry()
        await registry.load_discovered()

        c = registry.get("acoustid")
        assert c is not None
        assert c.status == EnricherCandidateStatus.SKIPPED
        assert c.reason == "version_mismatch"
        assert c.declared_plugin_api == "2"
        ep.load.assert_not_called()

    async def test_load_discovered_bad_enricher_does_not_affect_good(
        self, mocker: Any
    ) -> None:
        """A failed enricher never aborts startup or affects another enricher."""
        ep_good = _make_entry_point(
            "acoustid",
            dist_name="subshim-enricher-acoustid",
            provides_extra=["subshim-plugin-api-1"],
            load_return=_GoodEnricher,
        )
        ep_bad = _make_entry_point(
            "bad",
            dist_name="subshim-enricher-bad",
            provides_extra=["subshim-plugin-api-1"],
            load_side_effect=ImportError("boom"),
        )
        mocker.patch(
            "subshim.core.enricher_registry.importlib.metadata.entry_points",
            return_value=[ep_bad, ep_good],
        )

        registry = EnricherCandidateRegistry()
        await registry.load_discovered()  # does not crash

        c_bad = registry.get("bad")
        c_good = registry.get("acoustid")
        assert c_bad is not None and c_good is not None
        assert c_bad.status == EnricherCandidateStatus.FAILED
        assert c_good.status == EnricherCandidateStatus.LOADED

    async def test_load_discovered_ok_enabled_defaults_true(self, mocker: Any) -> None:
        """A loaded enricher defaults to enabled=True before config overrides."""
        ep = _make_entry_point(
            "acoustid",
            dist_name="subshim-enricher-acoustid",
            provides_extra=["subshim-plugin-api-1"],
            load_return=_GoodEnricher,
        )
        mocker.patch(
            "subshim.core.enricher_registry.importlib.metadata.entry_points",
            return_value=[ep],
        )

        registry = EnricherCandidateRegistry()
        await registry.load_discovered()

        c = registry.get("acoustid")
        assert c is not None
        assert c.status == EnricherCandidateStatus.LOADED
        assert c.enabled is True

    def test_apply_config_overrides_enabled_and_priority(self) -> None:
        """_apply_config_overrides sets enabled and priority from settings."""
        cfg = _make_cfg(
            enrichers={
                "acoustid": EnricherConfig(enabled=False, priority=77),
                "other": EnricherConfig(enabled=True, priority=3),
            }
        )

        c_acoustid = EnricherCandidate(
            name="acoustid",
            id="acoustid",
            source="s#acoustid",
            priority=50,
            status=EnricherCandidateStatus.LOADED,
        )
        c_other = EnricherCandidate(
            name="other",
            id="other",
            source="s#other",
            priority=10,
            status=EnricherCandidateStatus.LOADED,
        )
        registry = EnricherCandidateRegistry()
        registry.register_candidate(c_acoustid)
        registry.register_candidate(c_other)
        registry._apply_config_overrides(cfg)

        assert c_acoustid.enabled is False
        assert c_acoustid.priority == 77
        assert c_other.enabled is True
        assert c_other.priority == 3

    def test_apply_config_overrides_unknown_id_warns(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """An unknown config id logs a warning and is ignored."""
        cfg = _make_cfg(
            enrichers={"nonexistent": EnricherConfig(enabled=True, priority=3)}
        )

        registry = EnricherCandidateRegistry()
        registry._apply_config_overrides(cfg)

        assert "not_installed" in caplog.text
        assert len(registry.candidates()) == 0

    def test_apply_config_overrides_no_settings_noop(self) -> None:
        """load_discovered with no settings leaves enabled=True."""
        c = EnricherCandidate(name="acoustid", id="acoustid", source="s#acoustid")
        registry = EnricherCandidateRegistry()
        registry.register_candidate(c)
        registry._apply_config_overrides(None)
        assert c.enabled is True


class _SettingsWrapper:
    def __init__(self, enrichment: EnrichmentConfig) -> None:
        self.enrichment = enrichment


def _make_cfg(
    *,
    enrichers: dict[str, EnricherConfig] | None = None,
) -> _SettingsWrapper:
    return _SettingsWrapper(EnrichmentConfig(enabled=True, enrichers=enrichers or {}))


class TestBuiltinMusicBrainzRegistration:
    @pytest.mark.asyncio
    async def test_builtin_registered_without_entry_points(self, mocker: Any) -> None:
        from subshim.core.provider import ProviderFeature
        from subshim.enrichers.musicbrainz import MusicBrainzEnricher

        mocker.patch(
            "subshim.core.enricher_registry.importlib.metadata.entry_points",
            return_value=[],
        )
        registry = EnricherCandidateRegistry()
        await registry.load_discovered()

        candidate = registry.get("musicbrainz")
        assert candidate is not None
        assert candidate.id == "musicbrainz"
        assert candidate.source == "subshim#musicbrainz"
        assert candidate.declared_plugin_api is None
        assert candidate.status == EnricherCandidateStatus.LOADED
        assert candidate.enabled is True
        assert candidate.priority == 100
        assert set(candidate.declared_capabilities or []) == {
            ProviderFeature.ISRC,
            ProviderFeature.ARTIST_GENRES,
            ProviderFeature.YEAR,
            ProviderFeature.MUSICBRAINZ,
        }
        assert isinstance(registry.instance_for("musicbrainz"), MusicBrainzEnricher)

    @pytest.mark.asyncio
    async def test_builtin_config_disable_and_priority_override(
        self, mocker: Any
    ) -> None:
        mocker.patch(
            "subshim.core.enricher_registry.importlib.metadata.entry_points",
            return_value=[],
        )
        cfg = _make_cfg(enrichers={"musicbrainz": EnricherConfig(enabled=False)})
        registry = EnricherCandidateRegistry()
        await registry.load_discovered(cfg)

        candidate = registry.get("musicbrainz")
        assert candidate is not None
        assert candidate.status == EnricherCandidateStatus.LOADED
        assert candidate.enabled is False

        cfg_priority = _make_cfg(enrichers={"musicbrainz": EnricherConfig(priority=5)})
        registry = EnricherCandidateRegistry()
        await registry.load_discovered(cfg_priority)
        candidate = registry.get("musicbrainz")
        assert candidate is not None
        assert candidate.enabled is True
        assert candidate.priority == 5
