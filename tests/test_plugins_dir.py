"""Tests for the SUBSHIM_PLUGINS_DIR sys.path loader (B6a)."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from subshim.core.enricher_registry import (
    EnricherCandidateRegistry,
    EnricherCandidateStatus,
)
from subshim.core.plugin_discovery import (
    discover_enricher_entry_points,
    discover_entry_points,
    ensure_plugins_dir_on_sys_path,
)
from subshim.core.provider_registry import (
    ProviderCandidateRegistry,
    ProviderCandidateStatus,
)


@pytest.fixture(autouse=True)
def _restore_sys_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """Restore sys.path after every test that mutates it."""
    monkeypatch.setattr(sys, "path", list(sys.path))


def _write_distribution(
    plugins_dir: Path,
    dist_name: str,
    *,
    group: str,
    entry_name: str,
    module: str,
    attr: str,
) -> None:
    """Create a minimal installed distribution with one entry point."""
    dist_info = plugins_dir / f"{dist_name.replace('-', '_')}-1.0.0.dist-info"
    dist_info.mkdir(parents=True)
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\n"
        f"Name: {dist_name}\n"
        "Version: 1.0.0\n"
        "Provides-Extra: subshim-plugin-api-1\n",
        encoding="utf-8",
    )
    (dist_info / "entry_points.txt").write_text(
        f"[{group}]\n{entry_name} = {module}:{attr}\n",
        encoding="utf-8",
    )


class TestEnsurePluginsDirOnSysPath:
    def test_unset_env_is_noop(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("SUBSHIM_PLUGINS_DIR", raising=False)
        before = list(sys.path)
        ensure_plugins_dir_on_sys_path()
        assert sys.path == before

    @pytest.mark.parametrize("value", ["", "   ", "\t\n"])
    def test_empty_or_whitespace_env_is_noop(
        self, monkeypatch: pytest.MonkeyPatch, value: str
    ) -> None:
        monkeypatch.setenv("SUBSHIM_PLUGINS_DIR", value)
        before = list(sys.path)
        ensure_plugins_dir_on_sys_path()
        assert sys.path == before

    def test_set_env_appends_at_end_once(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        plugins_dir = str(tmp_path / "plugins")
        monkeypatch.setenv("SUBSHIM_PLUGINS_DIR", plugins_dir)

        ensure_plugins_dir_on_sys_path()
        assert sys.path[-1] == plugins_dir
        assert sys.path.count(plugins_dir) == 1

        ensure_plugins_dir_on_sys_path()
        assert sys.path[-1] == plugins_dir
        assert sys.path.count(plugins_dir) == 1

    def test_path_already_present_is_not_duplicated(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        plugins_dir = str(tmp_path / "plugins")
        sys.path.insert(0, plugins_dir)
        monkeypatch.setenv("SUBSHIM_PLUGINS_DIR", plugins_dir)

        ensure_plugins_dir_on_sys_path()
        assert sys.path.count(plugins_dir) == 1
        assert sys.path[0] == plugins_dir

    def test_missing_dir_is_tolerated(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        plugins_dir = str(tmp_path / "does-not-exist")
        monkeypatch.setenv("SUBSHIM_PLUGINS_DIR", plugins_dir)

        ensure_plugins_dir_on_sys_path()
        assert sys.path[-1] == plugins_dir
        # Discovery must not crash because the directory does not exist.
        discover_entry_points()
        discover_enricher_entry_points()


class TestPluginsDirDiscovery:
    def test_discovery_sees_provider_and_enricher_distributions(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        plugins_dir = tmp_path / "plugins"
        plugins_dir.mkdir()
        _write_distribution(
            plugins_dir,
            "subshim-provider-fake",
            group="subshim.providers",
            entry_name="fake_provider",
            module="fake_provider_plugin",
            attr="FakeProvider",
        )
        _write_distribution(
            plugins_dir,
            "subshim-enricher-fake",
            group="subshim.enrichers",
            entry_name="fake_enricher",
            module="fake_enricher_plugin",
            attr="FakeEnricher",
        )
        monkeypatch.setenv("SUBSHIM_PLUGINS_DIR", str(plugins_dir))

        provider_names = [ep.name for ep in discover_entry_points()]
        enricher_names = [ep.name for ep in discover_enricher_entry_points()]

        assert "fake_provider" in provider_names
        assert "fake_enricher" in enricher_names
        assert sys.path[-1] == str(plugins_dir)

    async def test_provider_and_enricher_registries_discover_plugins_dir(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        plugins_dir = tmp_path / "plugins"
        plugins_dir.mkdir()
        (plugins_dir / "fake_provider_plugin.py").write_text(
            "class FakeProvider:\n"
            "    capabilities = frozenset()\n"
            "    def __init__(self, config):\n"
            "        self.id = 'fake_provider'\n",
            encoding="utf-8",
        )
        (plugins_dir / "fake_enricher_plugin.py").write_text(
            "from subshim.core.provider import ProviderFeature\n"
            "class FakeEnricher:\n"
            "    id = 'fake_enricher'\n"
            "    name = 'Fake Enricher'\n"
            "    capabilities = frozenset({ProviderFeature.BPM})\n"
            "    async def enrich(self, track, *, audio=None):\n"
            "        return None\n",
            encoding="utf-8",
        )
        _write_distribution(
            plugins_dir,
            "subshim-provider-fake",
            group="subshim.providers",
            entry_name="fake_provider",
            module="fake_provider_plugin",
            attr="FakeProvider",
        )
        _write_distribution(
            plugins_dir,
            "subshim-enricher-fake",
            group="subshim.enrichers",
            entry_name="fake_enricher",
            module="fake_enricher_plugin",
            attr="FakeEnricher",
        )
        monkeypatch.setenv("SUBSHIM_PLUGINS_DIR", str(plugins_dir))

        settings = MagicMock()
        settings.upstreams = []
        provider_registry = ProviderCandidateRegistry()
        try:
            await provider_registry.load_discovered(MagicMock(), settings)
            provider = provider_registry.get("fake_provider")
            assert provider is not None
            assert provider.status == ProviderCandidateStatus.SKIPPED
            assert provider.reason == "no_config"

            enricher_registry = EnricherCandidateRegistry()
            await enricher_registry.load_discovered(None)
            enricher = enricher_registry.get("fake_enricher")
            assert enricher is not None
            assert enricher.status == EnricherCandidateStatus.LOADED
            assert enricher.id == "fake_enricher"
        finally:
            sys.modules.pop("fake_provider_plugin", None)
            sys.modules.pop("fake_enricher_plugin", None)

    def test_env_with_surrounding_whitespace_uses_trimmed_path(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        plugins_dir = tmp_path / "plugins"
        plugins_dir.mkdir()
        _write_distribution(
            plugins_dir,
            "subshim-provider-fake",
            group="subshim.providers",
            entry_name="fake_provider",
            module="fake_provider_plugin",
            attr="FakeProvider",
        )
        monkeypatch.setenv("SUBSHIM_PLUGINS_DIR", f"  {plugins_dir}  ")

        names = [ep.name for ep in discover_entry_points()]

        assert "fake_provider" in names
        assert sys.path[-1] == str(plugins_dir)
