"""Tests for subshim-plugin-testkit itself.

Uses stub providers (not real ones) to verify each conformance check:
a conforming stub passes; a stub missing a declared method fails with a
message naming the capability; a stub with a manifest carrying capabilities
fails; a stub whose get_track is not idempotent fails.
"""

from __future__ import annotations

import builtins
import importlib
import importlib.metadata
import json
import pathlib
from collections.abc import AsyncIterator
from typing import Any, ClassVar, cast
from unittest.mock import MagicMock

import pytest
from _pytest.outcomes import Skipped

import subshim.testkit.conformance_plugin as conformance_plugin
import subshim.testkit.plugin as plugin
from subshim.core.enricher import (
    AudioSource,
    EnricherProvider,
    MetadataPatch,
    select_enrichers_for_audio,
)
from subshim.core.models import Album, Quality, StreamHandle, Track
from subshim.core.provider import MusicProvider, ProviderFeature, SearchResult
from subshim.testkit.plugin import (
    check_capabilities,
    check_capability_methods,
    check_cover_art,
    check_enricher_close,
    check_enricher_contract,
    check_enricher_enrich,
    check_enricher_requires_audio,
    check_get_track_idempotent,
    check_lossless_fallback,
    check_manifest,
    check_search,
    check_stream,
)


class ConformingStub(MusicProvider):
    """A stub provider that satisfies every conformance check."""

    id = "test-conforming"
    name = "Test Conforming"
    capabilities: frozenset[ProviderFeature] = frozenset(
        {ProviderFeature.SEARCH, ProviderFeature.GET_TRACK, ProviderFeature.COVER_ART}
    )

    def __init__(self, config: dict[str, Any]) -> None:
        self._config = config

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return [
            Track(
                id="test:1",
                provider="test-conforming",
                title="Track One",
                artist="Test Artist",
            )
        ]

    async def get_track(self, track_id: str) -> Track | None:
        return Track(
            id="test:" + track_id,
            provider="test-conforming",
            title="Track " + track_id,
            artist="Test Artist",
        )

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        async def _aiter() -> AsyncIterator[bytes]:
            yield b"audio-bytes"

        return StreamHandle(_aiter(), "audio/mpeg")

    async def get_cover(self, cover_id: str) -> bytes:
        return b"cover-bytes"


class MissingMethodStub(MusicProvider):
    """Declares SEARCH but does not implement search."""

    id = "test-missing-method"
    name = "Test Missing Method"
    capabilities: frozenset[ProviderFeature] = frozenset({ProviderFeature.SEARCH})

    def __init__(self, config: dict[str, Any]) -> None:
        self._config = config

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        async def _aiter() -> AsyncIterator[bytes]:
            yield b"x"

        return StreamHandle(_aiter(), "audio/mpeg")

    async def get_cover(self, cover_id: str) -> bytes:
        return b""


class NonIdempotentStub(MusicProvider):
    """get_track returns a different object on every call."""

    id = "test-nonidempotent"
    name = "Test NonIdempotent"
    capabilities: frozenset[ProviderFeature] = frozenset({ProviderFeature.GET_TRACK})

    _counter: int = 0

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        type(self)._counter += 1
        return Track(
            id="test:" + str(type(self)._counter),
            provider="test-nonidempotent",
            title="T",
            artist="A",
        )

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        async def _aiter() -> AsyncIterator[bytes]:
            yield b"x"

        return StreamHandle(_aiter(), "audio/mpeg")

    async def get_cover(self, cover_id: str) -> bytes:
        return b""


def test_conforming_stub_passes_all_checks() -> None:
    """A conforming stub passes every check without raising."""
    check_capabilities(ConformingStub)
    check_search(ConformingStub)
    check_get_track_idempotent(ConformingStub)
    check_stream(ConformingStub)
    check_cover_art(ConformingStub)
    check_manifest(ConformingStub)


def test_missing_declared_method_fails_names_capability() -> None:
    """check_capabilities fails and names the missing capability."""
    with pytest.raises(AssertionError, match="search"):
        check_capabilities(MissingMethodStub)  # type: ignore[type-abstract]


class SearchOffsetsDeclaredStub(ConformingStub):
    """Declares SEARCH_OFFSETS and defines search_page on its own class."""

    id = "test-search-offsets-declared"
    name = "Test Search Offsets Declared"
    capabilities: frozenset[ProviderFeature] = frozenset(
        {ProviderFeature.SEARCH_OFFSETS}
    )

    async def search_page(
        self,
        query: str,
        *,
        song_count: int = 20,
        song_offset: int = 0,
        artist_count: int = 10,
        artist_offset: int = 0,
        album_count: int = 10,
        album_offset: int = 0,
    ) -> SearchResult:
        return SearchResult()


class SearchOffsetsInheritedStub(ConformingStub):
    """Declares SEARCH_OFFSETS but relies on the MusicProvider default."""

    id = "test-search-offsets-inherited"
    name = "Test Search Offsets Inherited"
    capabilities: frozenset[ProviderFeature] = frozenset(
        {ProviderFeature.SEARCH_OFFSETS}
    )


class AlbumListByYearDeclaredStub(ConformingStub):
    """Declares ALBUM_LIST_BY_YEAR and defines get_album_list_by_year."""

    id = "test-album-list-by-year-declared"
    name = "Test Album List By Year Declared"
    capabilities: frozenset[ProviderFeature] = frozenset(
        {ProviderFeature.ALBUM_LIST_BY_YEAR}
    )

    async def get_album_list_by_year(
        self,
        *,
        from_year: int | None = None,
        to_year: int | None = None,
        size: int = 10,
        offset: int = 0,
    ) -> list[Album]:
        return []


class AlbumListByYearInheritedStub(ConformingStub):
    """Declares ALBUM_LIST_BY_YEAR but relies on the MusicProvider default."""

    id = "test-album-list-by-year-inherited"
    name = "Test Album List By Year Inherited"
    capabilities: frozenset[ProviderFeature] = frozenset(
        {ProviderFeature.ALBUM_LIST_BY_YEAR}
    )


def test_search_offsets_declared_and_defined_passes() -> None:
    """SEARCH_OFFSETS with search_page defined on the class passes."""
    check_capabilities(SearchOffsetsDeclaredStub)
    check_capability_methods(SearchOffsetsDeclaredStub)


def test_search_offsets_declared_without_class_method_fails() -> None:
    """SEARCH_OFFSETS with only the ABC default fails the testkit checks."""
    with pytest.raises(AssertionError, match="requires method"):
        check_capabilities(SearchOffsetsInheritedStub)
    with pytest.raises(AssertionError, match="only the MusicProvider base defines"):
        check_capability_methods(SearchOffsetsInheritedStub)


def test_album_list_by_year_declared_and_defined_passes() -> None:
    """ALBUM_LIST_BY_YEAR with the method defined on the class passes."""
    check_capabilities(AlbumListByYearDeclaredStub)
    check_capability_methods(AlbumListByYearDeclaredStub)


def test_album_list_by_year_declared_without_class_method_fails() -> None:
    """ALBUM_LIST_BY_YEAR with only the ABC default fails the testkit checks."""
    with pytest.raises(AssertionError, match="requires method"):
        check_capabilities(AlbumListByYearInheritedStub)
    with pytest.raises(AssertionError, match="only the MusicProvider base defines"):
        check_capability_methods(AlbumListByYearInheritedStub)


def test_get_track_not_idempotent_fails() -> None:
    """check_get_track_idempotent fails for a non-idempotent provider."""
    with pytest.raises(AssertionError, match="not idempotent"):
        check_get_track_idempotent(NonIdempotentStub)


def test_manifest_with_capabilities_fails(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """check_manifest fails when manifest.json carries a capabilities key."""
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "id": "test",
                "name": "Test",
                "version": "1.0",
                "capabilities": {"search": True},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("subshim.testkit.plugin._manifest_path", lambda cls: manifest)

    with pytest.raises(AssertionError, match="capabilities"):
        check_manifest(ConformingStub)


def test_manifest_without_capabilities_passes(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """check_manifest passes when manifest.json has no capabilities key."""
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {"id": "test", "name": "Test", "version": "1.0", "requirements": []}
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("subshim.testkit.plugin._manifest_path", lambda cls: manifest)

    check_manifest(ConformingStub)  # should not raise


def test_search_returns_list_of_tracks_with_required_fields() -> None:
    """check_search validates that search returns list[Track] with id and provider."""
    check_search(ConformingStub)


def test_stream_returns_async_iterator() -> None:
    """check_stream validates that open_stream returns an async iterator."""
    check_stream(ConformingStub)


def test_cover_art_returns_bytes_or_none() -> None:
    """check_cover_art validates that get_cover returns bytes | None."""
    check_cover_art(ConformingStub)


# ---------------------------------------------------------------------------
# pytest hook tests (cover pytest_addoption / pytest_collection_modifyitems)
# ---------------------------------------------------------------------------


def test_pytest_addoption_registers_conformance_option() -> None:
    """--conformance option is registered on the parser."""
    parser = MagicMock()
    plugin.pytest_addoption(parser)
    parser.addoption.assert_any_call(
        "--conformance",
        action="store_true",
        default=False,
        help="Run conformance tests for providers and enrichers (skipped otherwise)",
    )
    parser.addoption.assert_any_call(
        "--provider",
        action="append",
        default=None,
        help="Run conformance tests only for the named provider entry point "
        "(repeatable; implies --conformance)",
    )
    parser.addoption.assert_any_call(
        "--enricher",
        action="append",
        default=None,
        help="Run conformance tests only for the named enricher entry point "
        "(repeatable; implies --conformance)",
    )


def test_pytest_collection_modifyitems_skips_conformance_items_without_flag() -> None:
    """Items tagged 'conformance' get a skip marker when --conformance is absent."""
    config = MagicMock()
    config.getoption.return_value = False
    config.option = MagicMock(markexpr="")
    item = MagicMock()
    item.keywords = {"conformance": True}
    plugin.pytest_collection_modifyitems(config, [item])
    item.add_marker.assert_called_once()


def test_pytest_collection_modifyitems_keeps_conformance_items_with_flag() -> None:
    """Items tagged 'conformance' are NOT skipped when --conformance is present."""
    config = MagicMock()
    config.getoption.side_effect = lambda name: True if name == "--conformance" else []
    config.option = MagicMock(markexpr="")
    item = MagicMock()
    item.keywords = {"conformance": True}
    plugin.pytest_collection_modifyitems(config, [item])
    item.add_marker.assert_not_called()


def test_marker_expr_conformance_keeps_items() -> None:
    """Items tagged 'conformance' are NOT skipped when -m selects them explicitly."""
    config = MagicMock()
    config.getoption.return_value = False
    config.option = MagicMock(markexpr="conformance")
    item = MagicMock()
    item.keywords = {"conformance": True}
    plugin.pytest_collection_modifyitems(config, [item])
    item.add_marker.assert_not_called()


def test_pytest_collection_modifyitems_ignores_non_conformance_items() -> None:
    """Items without 'conformance' keyword are left untouched."""
    config = MagicMock()
    config.getoption.return_value = False
    config.option = MagicMock(markexpr="")
    item = MagicMock()
    item.keywords = {}
    plugin.pytest_collection_modifyitems(config, [item])
    item.add_marker.assert_not_called()


def test_conformance_plugin_reimports_under_coverage() -> None:
    """The entry point is imported before coverage starts, so reload it here."""
    assert importlib.reload(conformance_plugin) is conformance_plugin


def test_suite_file_points_at_the_shipped_suite() -> None:
    """_suite_file returns the suite module living in the installed package."""
    suite = conformance_plugin._suite_file()
    assert suite.name == "conformance.py"
    assert suite.is_file()


def test_suite_file_names_the_module_when_the_import_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing suite module is a usage error that names the module."""
    monkeypatch.setattr(
        conformance_plugin, "CONFORMANCE_MODULE", "subshim.testkit.no_such_suite"
    )
    with pytest.raises(pytest.UsageError, match="subshim.testkit.no_such_suite"):
        conformance_plugin._suite_file()


def test_suite_file_rejects_a_module_without_a_source_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A module with no __file__ cannot be collected, and the error says so."""
    monkeypatch.setattr(conformance_plugin, "CONFORMANCE_MODULE", "sys")
    with pytest.raises(pytest.UsageError, match="is not a source file"):
        conformance_plugin._suite_file()


def test_contribute_suite_adds_the_suite_directory() -> None:
    """--conformance turns the shipped suite directory into a collection arg."""
    config = MagicMock()
    config.args = []
    conformance_plugin._contribute_suite(config)
    assert config.args == [str(conformance_plugin._suite_file().parent)]


def test_contribute_suite_does_not_repeat_a_given_directory() -> None:
    """A directory already passed on the command line is not added twice."""
    config = MagicMock()
    config.args = [str(conformance_plugin._suite_file().parent)]
    conformance_plugin._contribute_suite(config)
    assert config.args == [str(conformance_plugin._suite_file().parent)]


def test_contribute_suite_leaves_an_explicit_shim_alone() -> None:
    """The checkout shim already collects the suite, so nothing is injected."""
    shim = f"tests/test_{conformance_plugin._suite_file().stem}.py"
    config = MagicMock()
    config.args = [shim]
    conformance_plugin._contribute_suite(config)
    assert config.args == [shim]


def test_configure_contributes_the_suite_when_conformance_is_requested() -> None:
    """pytest_configure wires the marker and, with --conformance, the suite."""
    config = MagicMock()
    config.args = []
    config.getoption.return_value = True
    conformance_plugin.pytest_configure(config)
    config.addinivalue_line.assert_called_once()
    assert config.args == [str(conformance_plugin._suite_file().parent)]


def test_collect_file_ignores_files_without_the_flag() -> None:
    """Without --conformance no file is collected as the suite."""
    parent = MagicMock()
    parent.config.getoption.return_value = False
    other = pathlib.Path("other.py")
    assert conformance_plugin.pytest_collect_file(other, parent) is None


def test_collect_file_collects_only_the_shipped_suite(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The suite file becomes a module; any other file is left alone."""
    parent = MagicMock()
    parent.config.getoption.return_value = True
    suite = conformance_plugin._suite_file()
    other = pathlib.Path("other.py")
    assert conformance_plugin.pytest_collect_file(other, parent) is None
    module = MagicMock(spec=pytest.Module)
    monkeypatch.setattr(
        pytest.Module,
        "from_parent",
        classmethod(lambda cls, parent, path, **kwargs: module),
    )
    assert conformance_plugin.pytest_collect_file(suite, parent) is module


def test_ignore_collect_skips_the_checkout_shim_only_with_the_flag() -> None:
    """The shim would collect the suite a second time, so it is ignored."""
    config = MagicMock()
    config.getoption.return_value = True
    shim = pathlib.Path("tests/test_conformance.py")
    assert conformance_plugin.pytest_ignore_collect(shim, config) is True
    other = pathlib.Path("tests/other.py")
    assert conformance_plugin.pytest_ignore_collect(other, config) is False
    config.getoption.return_value = False
    assert conformance_plugin.pytest_ignore_collect(shim, config) is None


def test_conformance_flag_with_no_conformance_test_fails_loudly() -> None:
    """--conformance that collects nothing exits non-zero, naming the flag."""
    config = MagicMock()
    config.getoption.side_effect = lambda name: True if name == "--conformance" else []
    config.option = MagicMock(markexpr="")
    with pytest.raises(pytest.exit.Exception) as raised:
        conformance_plugin.pytest_collection_modifyitems(config, [])
    assert raised.value.returncode == pytest.ExitCode.NO_TESTS_COLLECTED
    assert "--conformance" in str(raised.value)


def test_pytest_collection_modifyitems_provider_filters_to_named_provider() -> None:
    """--provider keeps only conformance items matching that entry point."""
    config = MagicMock()
    config.getoption.side_effect = lambda name: (
        False
        if name == "--conformance"
        else ["yandex"]
        if name == "--provider"
        else None
    )
    config.option = MagicMock(markexpr="")
    matching = MagicMock()
    matching.keywords = {"conformance": True}
    matching.nodeid = "test_conformance.py::test_foo[yandex]"
    other = MagicMock()
    other.keywords = {"conformance": True}
    other.nodeid = "test_conformance.py::test_foo[spotify]"
    items: list[Any] = [matching, other]
    conformance_plugin.pytest_collection_modifyitems(config, items)
    assert items == [matching]


def test_pytest_collection_modifyitems_provider_ignores_enricher_items() -> None:
    """--provider never selects enricher conformance tests."""
    config = MagicMock()
    config.getoption.side_effect = lambda name: (
        False
        if name == "--conformance"
        else ["yandex"]
        if name == "--provider"
        else None
    )
    config.option = MagicMock(markexpr="")
    matching = MagicMock()
    matching.keywords = {"conformance": True}
    matching.name = "test_conformance_search[yandex]"
    matching.nodeid = "test_conformance.py::test_conformance_search[yandex]"
    enricher = MagicMock()
    enricher.keywords = {"conformance": True}
    enricher.name = "test_conformance_enricher_contract[yandex]"
    enricher.nodeid = "test_conformance.py::test_conformance_enricher_contract[yandex]"
    items: list[Any] = [matching, enricher]
    conformance_plugin.pytest_collection_modifyitems(config, items)
    assert items == [matching]


def test_pytest_collection_modifyitems_provider_with_no_match_exits() -> None:
    """--provider that matches nothing exits with NO_TESTS_COLLECTED."""
    config = MagicMock()
    config.getoption.side_effect = lambda name: (
        False
        if name == "--conformance"
        else ["yandex"]
        if name == "--provider"
        else None
    )
    config.option = MagicMock(markexpr="")
    item = MagicMock()
    item.keywords = {"conformance": True}
    item.nodeid = "test_conformance.py::test_foo[spotify]"
    with pytest.raises(pytest.exit.Exception) as raised:
        conformance_plugin.pytest_collection_modifyitems(config, [item])
    assert raised.value.returncode == pytest.ExitCode.NO_TESTS_COLLECTED
    assert "--provider" in str(raised.value)


def test_pytest_collection_modifyitems_enricher_filters_to_named_enricher() -> None:
    """--enricher keeps only enricher conformance items matching that entry point."""
    config = MagicMock()
    config.getoption.side_effect = lambda name: (
        False
        if name == "--conformance"
        else ["acoustid"]
        if name == "--enricher"
        else None
    )
    config.option = MagicMock(markexpr="")
    matching = MagicMock()
    matching.keywords = {"conformance": True}
    matching.name = "test_conformance_enricher_contract[acoustid]"
    matching.nodeid = (
        "test_conformance.py::test_conformance_enricher_contract[acoustid]"
    )
    other = MagicMock()
    other.keywords = {"conformance": True}
    other.name = "test_conformance_enricher_contract[ai_tagger]"
    other.nodeid = "test_conformance.py::test_conformance_enricher_contract[ai_tagger]"
    provider = MagicMock()
    provider.keywords = {"conformance": True}
    provider.name = "test_conformance_search[acoustid]"
    provider.nodeid = "test_conformance.py::test_conformance_search[acoustid]"
    items: list[Any] = [provider, matching, other]
    conformance_plugin.pytest_collection_modifyitems(config, items)
    assert items == [matching]


def test_pytest_collection_modifyitems_provider_and_enricher_selectors_union() -> None:
    """--provider and --enricher together keep matching provider and enricher items."""
    config = MagicMock()
    config.getoption.side_effect = lambda name: (
        False
        if name == "--conformance"
        else ["yandex"]
        if name == "--provider"
        else ["acoustid"]
        if name == "--enricher"
        else None
    )
    config.option = MagicMock(markexpr="")
    provider = MagicMock()
    provider.keywords = {"conformance": True}
    provider.name = "test_conformance_search[yandex]"
    provider.nodeid = "test_conformance.py::test_conformance_search[yandex]"
    enricher = MagicMock()
    enricher.keywords = {"conformance": True}
    enricher.name = "test_conformance_enricher_contract[acoustid]"
    enricher.nodeid = (
        "test_conformance.py::test_conformance_enricher_contract[acoustid]"
    )
    other = MagicMock()
    other.keywords = {"conformance": True}
    other.name = "test_conformance_search[spotify]"
    other.nodeid = "test_conformance.py::test_conformance_search[spotify]"
    items: list[Any] = [provider, enricher, other]
    conformance_plugin.pytest_collection_modifyitems(config, items)
    assert items == [provider, enricher]


def test_pytest_collection_modifyitems_enricher_with_no_match_exits() -> None:
    """--enricher that matches nothing exits with NO_TESTS_COLLECTED."""
    config = MagicMock()
    config.getoption.side_effect = lambda name: (
        False
        if name == "--conformance"
        else ["acoustid"]
        if name == "--enricher"
        else None
    )
    config.option = MagicMock(markexpr="")
    item = MagicMock()
    item.keywords = {"conformance": True}
    item.name = "test_conformance_enricher_contract[ai_tagger]"
    item.nodeid = "test_conformance.py::test_conformance_enricher_contract[ai_tagger]"
    with pytest.raises(pytest.exit.Exception) as raised:
        conformance_plugin.pytest_collection_modifyitems(config, [item])
    assert raised.value.returncode == pytest.ExitCode.NO_TESTS_COLLECTED
    assert "--enricher" in str(raised.value)


# ---------------------------------------------------------------------------
# check_capabilities error branches
# ---------------------------------------------------------------------------


class NoCapabilitiesStub(MusicProvider):
    """Provider that does not declare 'capabilities' at all."""

    id = "test-no-caps"
    name = "Test NoCapabilities"

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        async def _aiter() -> AsyncIterator[bytes]:
            yield b"x"

        return StreamHandle(_aiter(), "audio/mpeg")


def test_check_capabilities_no_capabilities_fails() -> None:
    """Fails when provider does not declare 'capabilities' class attribute."""
    with pytest.raises(AssertionError, match="does not declare"):
        check_capabilities(NoCapabilitiesStub)


class SetCapabilitiesStub(MusicProvider):
    """Provider whose 'capabilities' is a set, not a frozenset."""

    id = "test-set-caps"
    name = "Test SetCapabilities"
    capabilities = {ProviderFeature.SEARCH}

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        async def _aiter() -> AsyncIterator[bytes]:
            yield b"x"

        return StreamHandle(_aiter(), "audio/mpeg")


def test_check_capabilities_non_frozenset_fails() -> None:
    """Fails when 'capabilities' is not a frozenset."""
    with pytest.raises(AssertionError, match="must be frozenset"):
        check_capabilities(SetCapabilitiesStub)


class UnknownCapabilityStub(MusicProvider):
    """Provider declaring RATINGS without implementing its mapped methods."""

    id = "test-unknown-cap"
    name = "Test UnknownCapability"
    capabilities: frozenset[ProviderFeature] = frozenset({ProviderFeature.RATINGS})

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        async def _aiter() -> AsyncIterator[bytes]:
            yield b"x"

        return StreamHandle(_aiter(), "audio/mpeg")


def test_check_capabilities_unknown_capability_fails() -> None:
    """Fails when a declared capability is missing its mapped methods."""
    with pytest.raises(AssertionError, match="requires method"):
        check_capabilities(UnknownCapabilityStub)


class NonFeatureCapabilityStub(MusicProvider):
    """Provider whose 'capabilities' contains a non-ProviderFeature member."""

    id = "test-non-feature"
    name = "Test NonFeature"
    capabilities = frozenset({"not-a-feature"})

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        async def _aiter() -> AsyncIterator[bytes]:
            yield b"x"

        return StreamHandle(_aiter(), "audio/mpeg")


def test_check_capabilities_non_feature_member_fails() -> None:
    """Fails when a capability is not a ProviderFeature member."""
    with pytest.raises(AssertionError, match="is not a ProviderFeature"):
        check_capabilities(NonFeatureCapabilityStub)


# ---------------------------------------------------------------------------
# check_search error branches
# ---------------------------------------------------------------------------


class SearchRaisesStub(MusicProvider):
    """search() raises an exception."""

    id = "test-search-raises"
    name = "Test SearchRaises"

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        raise RuntimeError("search boom")

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        async def _aiter() -> AsyncIterator[bytes]:
            yield b"x"

        return StreamHandle(_aiter(), "audio/mpeg")


def test_check_search_raises_fails() -> None:
    """Fails when search() raises an exception."""
    with pytest.raises(AssertionError, match="search\\(\\) raised"):
        check_search(SearchRaisesStub)


class SearchReturnsNonListStub(MusicProvider):
    """search() returns a non-list value."""

    id = "test-search-nonlist"
    name = "Test SearchNonList"

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return "not a list"  # type: ignore[return-value]

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        async def _aiter() -> AsyncIterator[bytes]:
            yield b"x"

        return StreamHandle(_aiter(), "audio/mpeg")


def test_check_search_non_list_fails() -> None:
    """Fails when search() does not return a list."""
    with pytest.raises(AssertionError, match="must return a list"):
        check_search(SearchReturnsNonListStub)


class SearchReturnsNonTrackStub(MusicProvider):
    """search() returns a list containing non-Track items."""

    id = "test-search-nontrack"
    name = "Test SearchNonTrack"

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return ["not a track"]  # type: ignore[list-item]

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        async def _aiter() -> AsyncIterator[bytes]:
            yield b"x"

        return StreamHandle(_aiter(), "audio/mpeg")


def test_check_search_non_track_fails() -> None:
    """Fails when search() result items are not Track instances."""
    with pytest.raises(AssertionError, match="is not a Track"):
        check_search(SearchReturnsNonTrackStub)


class SearchMissingFieldsStub(MusicProvider):
    """search() returns Tracks missing required id/provider fields."""

    id = "test-search-missing"
    name = "Test SearchMissing"

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return [
            Track(
                id="",
                provider="",
                title="No ID",
                artist="A",
            )
        ]

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        async def _aiter() -> AsyncIterator[bytes]:
            yield b"x"

        return StreamHandle(_aiter(), "audio/mpeg")


def test_check_search_missing_fields_fails() -> None:
    """Fails when search() Tracks lack required id/provider fields."""
    with pytest.raises(AssertionError, match="is empty or missing"):
        check_search(SearchMissingFieldsStub)


class SearchTransportlessRaisesStub(MusicProvider):
    """Transportless provider whose search raises; a bare-class call still fails."""

    id = "test-search-transportless-raises"
    name = "Test SearchTransportlessRaises"
    transport: ClassVar[str | None] = None

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        raise RuntimeError("search boom")

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        async def _aiter() -> AsyncIterator[bytes]:
            yield b"x"

        return StreamHandle(_aiter(), "audio/mpeg")


def test_check_search_transportless_skips() -> None:
    """Transportless provider with a real instance skips search offline."""
    with pytest.raises(Skipped):
        check_search(
            TransportlessStub, instance=TransportlessStub(), query="Track", limit=10
        )


def test_check_search_transportful_does_not_skip() -> None:
    """Transportful provider with a real instance is not transport-gated."""
    check_search(TransportfulStub, instance=TransportfulStub(), query="Track", limit=10)


def test_check_search_bare_class_transportless_still_fails() -> None:
    """Bare-class call on a transportless provider is not transport-gated:
    a search that raises still fails."""
    with pytest.raises(AssertionError, match="search\\(\\) raised"):
        check_search(SearchTransportlessRaisesStub)


# ---------------------------------------------------------------------------
# check_get_track_idempotent error branches
# ---------------------------------------------------------------------------


class GetTrackRaisesStub(MusicProvider):
    """get_track() raises an exception."""

    id = "test-get-track-raises"
    name = "Test GetTrackRaises"

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        raise RuntimeError("get_track boom")

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        async def _aiter() -> AsyncIterator[bytes]:
            yield b"x"

        return StreamHandle(_aiter(), "audio/mpeg")


def test_check_get_track_raises_fails() -> None:
    """Fails when get_track() raises an exception."""
    with pytest.raises(AssertionError, match="get_track\\(\\) raised"):
        check_get_track_idempotent(GetTrackRaisesStub)


# ---------------------------------------------------------------------------
# check_stream error branches
# ---------------------------------------------------------------------------


class OpenStreamRaisesStub(MusicProvider):
    """open_stream() raises an exception."""

    id = "test-stream-raises"
    name = "Test StreamRaises"

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> Any:
        raise RuntimeError("stream boom")


def test_check_stream_raises_fails() -> None:
    """Fails when open_stream() raises an exception."""
    with pytest.raises(AssertionError, match="open_stream\\(\\) raised"):
        check_stream(OpenStreamRaisesStub)


class OpenStreamNotIteratorStub(MusicProvider):
    """open_stream() returns something that is not an async iterator."""

    id = "test-stream-not-iter"
    name = "Test StreamNotIterator"

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> Any:
        return "not an iterator"


def test_check_stream_not_async_iterator_fails() -> None:
    """Fails when open_stream() does not return an async iterator."""
    with pytest.raises(AssertionError, match="async iterator"):
        check_stream(OpenStreamNotIteratorStub)


class LosslessRaisesStub(MusicProvider):
    """open_stream(quality=LOSSLESS) raises instead of falling back."""

    id = "test-lossless-raises"
    name = "Test LosslessRaises"

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> Any:
        if quality is Quality.LOSSLESS:
            raise RuntimeError("no lossless here")
        return StreamHandle(_aiter_bytes(), "audio/mpeg")


class LosslessFlacStub(MusicProvider):
    """open_stream(quality=LOSSLESS) returns a lossless content_type."""

    id = "test-lossless-flac"
    name = "Test LosslessFlac"

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        if quality is Quality.LOSSLESS:
            return StreamHandle(_aiter_bytes(), "audio/flac")
        return StreamHandle(_aiter_bytes(), "audio/mpeg")


class LosslessFallbackStub(MusicProvider):
    """open_stream(quality=LOSSLESS) falls back to a non-lossless content_type."""

    id = "test-lossless-fallback"
    name = "Test LosslessFallback"

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        if quality is Quality.LOSSLESS:
            return StreamHandle(_aiter_bytes(), "audio/mpeg")
        return StreamHandle(_aiter_bytes(), "audio/mpeg")


class LosslessEmptyContentTypeStub(MusicProvider):
    """open_stream(quality=LOSSLESS) returns an empty content_type."""

    id = "test-lossless-empty-ctype"
    name = "Test LosslessEmptyContentType"

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        return StreamHandle(_aiter_bytes(), "")


def _aiter_bytes() -> AsyncIterator[bytes]:
    async def _run() -> AsyncIterator[bytes]:
        yield b"audio-bytes"

    return _run()


def test_check_lossless_fallback_raising_fails() -> None:
    """Raising on LOSSLESS fails, naming provider and requested quality."""
    with pytest.raises(AssertionError, match=r"open_stream\(quality=LOSSLESS\) raised"):
        check_lossless_fallback(LosslessRaisesStub)


def test_check_lossless_fallback_flac_passes() -> None:
    """audio/flac content_type on LOSSLESS passes."""
    check_lossless_fallback(LosslessFlacStub)


def test_check_lossless_fallback_mpeg_fallback_passes() -> None:
    """Falling back to audio/mpeg on LOSSLESS passes."""
    check_lossless_fallback(LosslessFallbackStub)


def test_check_lossless_fallback_empty_content_type_fails() -> None:
    """Empty content_type on LOSSLESS fails."""
    with pytest.raises(AssertionError, match="content_type"):
        check_lossless_fallback(LosslessEmptyContentTypeStub)


# ---------------------------------------------------------------------------
# check_cover_art error branches
# ---------------------------------------------------------------------------


class NoGetCoverStub(MusicProvider):
    """Provider that does not override get_cover (MusicProvider defines it)."""

    id = "test-no-cover"
    name = "Test NoGetCover"

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        async def _aiter() -> AsyncIterator[bytes]:
            yield b"x"

        return StreamHandle(_aiter(), "audio/mpeg")


def test_check_cover_art_base_default_returns_none() -> None:
    """Not overriding get_cover() returns None (missing cover is valid per C2).

    MusicProvider.get_cover() now defaults to returning None instead of
    raising NotImplementedError, so a provider that does not override it
    passes check_cover_art (it simply has no cover for the id).
    """
    check_cover_art(NoGetCoverStub)


class GetCoverRaisesStub(MusicProvider):
    """get_cover() raises an exception."""

    id = "test-cover-raises"
    name = "Test CoverRaises"

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        async def _aiter() -> AsyncIterator[bytes]:
            yield b"x"

        return StreamHandle(_aiter(), "audio/mpeg")

    async def get_cover(self, cover_id: str) -> bytes:
        raise RuntimeError("cover boom")


def test_check_cover_art_raises_fails() -> None:
    """Fails when get_cover() raises an exception."""
    with pytest.raises(AssertionError, match="get_cover\\(\\) raised"):
        check_cover_art(GetCoverRaisesStub)


class GetCoverNotBytesStub(MusicProvider):
    """get_cover() returns a non-bytes value."""

    id = "test-cover-not-bytes"
    name = "Test CoverNotBytes"

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        async def _aiter() -> AsyncIterator[bytes]:
            yield b"x"

        return StreamHandle(_aiter(), "audio/mpeg")

    async def get_cover(self, cover_id: str) -> bytes:
        return "not bytes"  # type: ignore[return-value]


def test_check_cover_art_not_bytes_fails() -> None:
    """Fails when get_cover() does not return bytes | None."""
    with pytest.raises(AssertionError, match="must return bytes"):
        check_cover_art(GetCoverNotBytesStub)


class GetCoverReturnsNoneStub(MusicProvider):
    """get_cover() returns None: no cover for the id."""

    id = "test-cover-none"
    name = "Test CoverReturnsNone"

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        async def _aiter() -> AsyncIterator[bytes]:
            yield b"x"

        return StreamHandle(_aiter(), "audio/mpeg")

    async def get_cover(self, cover_id: str) -> bytes | None:
        return None


def test_check_cover_art_none_passes() -> None:
    """Passes when get_cover() returns None (missing cover is valid)."""
    check_cover_art(GetCoverReturnsNoneStub)


# ---------------------------------------------------------------------------
# check_manifest edge cases
# ---------------------------------------------------------------------------


def test_check_manifest_no_file(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """check_manifest returns early when manifest.json does not exist."""
    missing = tmp_path / "does-not-exist.json"
    monkeypatch.setattr("subshim.testkit.plugin._manifest_path", lambda cls: missing)
    check_manifest(ConformingStub)  # should not raise


def test_check_manifest_invalid_json(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """check_manifest fails on invalid JSON in manifest.json."""
    manifest = tmp_path / "manifest.json"
    manifest.write_text("{invalid json", encoding="utf-8")
    monkeypatch.setattr("subshim.testkit.plugin._manifest_path", lambda cls: manifest)
    with pytest.raises(AssertionError, match="manifest"):
        check_manifest(ConformingStub)


def test_check_manifest_not_dict(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """check_manifest fails when manifest.json is not a JSON object."""
    manifest = tmp_path / "manifest.json"
    manifest.write_text("[1, 2, 3]", encoding="utf-8")
    monkeypatch.setattr("subshim.testkit.plugin._manifest_path", lambda cls: manifest)
    with pytest.raises(AssertionError, match="manifest"):
        check_manifest(ConformingStub)


def _manifest_with_stage(stage: str, tmp_path: pathlib.Path) -> pathlib.Path:
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "id": "test",
                "name": "Test",
                "version": "1.0",
                "requirements": [],
                "stage": stage,
            }
        ),
        encoding="utf-8",
    )
    return manifest


def test_check_manifest_accepts_all_six_stage_labels(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """check_manifest accepts each of the six stage labels."""
    for stage in (
        "stable",
        "beta",
        "experimental",
        "deprecated",
        "unmaintained",
        "internal",
    ):

        def check_with_stage(cls: type[MusicProvider], stage: str = stage) -> None:
            manifest = _manifest_with_stage(stage, tmp_path)
            monkeypatch.setattr(
                "subshim.testkit.plugin._manifest_path",
                lambda cls, m=manifest: m,
            )
            check_manifest(cls)

        check_with_stage(ConformingStub)  # should not raise


def test_check_manifest_unknown_stage_fails_names_bad_value(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """check_manifest fails on an unknown stage, naming the bad value and the
    six allowed labels."""
    manifest = _manifest_with_stage("archived", tmp_path)
    monkeypatch.setattr("subshim.testkit.plugin._manifest_path", lambda cls: manifest)
    with pytest.raises(
        AssertionError,
        match=(
            "archived.*beta.*deprecated.*experimental.*internal.*stable.*unmaintained"
        ),
    ):
        check_manifest(ConformingStub)


def test_check_manifest_missing_stage_defaults_to_stable(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """check_manifest accepts a manifest without 'stage' (defaults to stable)."""
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "id": "test",
                "name": "Test",
                "version": "1.0",
                "requirements": [],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("subshim.testkit.plugin._manifest_path", lambda cls: manifest)
    check_manifest(ConformingStub)  # should not raise


# ---------------------------------------------------------------------------
# _resolve_provider_class tests
# ---------------------------------------------------------------------------


def test_resolve_provider_class_returns_class_directly() -> None:
    """_resolve_provider_class returns the class as-is when given a type."""
    result = plugin._resolve_provider_class(ConformingStub)
    assert result is ConformingStub


def test_resolve_provider_class_via_entry_point(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_resolve_provider_class loads a provider from a subshim.providers entry point."""
    mock_ep = MagicMock()
    mock_ep.name = "test-conforming"
    mock_ep.load.return_value = ConformingStub
    monkeypatch.setattr(
        importlib.metadata,
        "entry_points",
        lambda group=None: [mock_ep] if group == "subshim.providers" else [],
    )
    result = plugin._resolve_provider_class("test-conforming")
    assert result is ConformingStub
    mock_ep.load.assert_called_once()


def test_resolve_provider_class_unknown_entry_point(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_resolve_provider_class calls pytest.fail when no matching entry point."""
    monkeypatch.setattr(importlib.metadata, "entry_points", lambda group=None: [])
    with pytest.raises(pytest.fail.Exception, match="no entry point"):
        plugin._resolve_provider_class("nonexistent-provider")


# ---------------------------------------------------------------------------
# provider_class fixture tests
# ---------------------------------------------------------------------------


def test_provider_class_parametrized_with_class() -> None:
    """provider_class fixture returns the class when parametrized with a type."""
    request = MagicMock()
    request.param = ConformingStub
    result = plugin.provider_class.__wrapped__(request)  # type: ignore[attr-defined]
    assert result is ConformingStub


def test_provider_class_parametrized_with_entry_point(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """provider_class fixture resolves entry point name when parametrized with a str."""
    mock_ep = MagicMock()
    mock_ep.name = "test-conforming"
    mock_ep.load.return_value = ConformingStub
    monkeypatch.setattr(
        importlib.metadata,
        "entry_points",
        lambda group=None: [mock_ep] if group == "subshim.providers" else [],
    )
    request = MagicMock()
    request.param = "test-conforming"
    result = plugin.provider_class.__wrapped__(request)  # type: ignore[attr-defined]
    assert result is ConformingStub


def test_provider_class_no_param_single_entry_point(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """provider_class fixture uses the single installed provider
    when not parametrized."""
    mock_ep = MagicMock()
    mock_ep.name = "test-conforming"
    mock_ep.load.return_value = ConformingStub
    monkeypatch.setattr(
        importlib.metadata,
        "entry_points",
        lambda group=None: [mock_ep] if group == "subshim.providers" else [],
    )
    request = MagicMock(spec=["param"])
    del request.param
    result = plugin.provider_class.__wrapped__(request)  # type: ignore[attr-defined]
    assert result is ConformingStub


def test_provider_class_no_param_multiple_entry_points(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """provider_class fixture calls pytest.fail when multiple providers installed."""
    monkeypatch.setattr(
        importlib.metadata,
        "entry_points",
        lambda group=None: (
            [MagicMock(), MagicMock()] if group == "subshim.providers" else []
        ),
    )
    request = MagicMock(spec=["param"])
    del request.param
    with pytest.raises(pytest.fail.Exception, match="no provider name specified"):
        plugin.provider_class.__wrapped__(request)  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# _manifest_path tests
# ---------------------------------------------------------------------------


def test_manifest_path_import_error(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """_manifest_path returns None when the module cannot be imported."""

    class BadModuleStub(MusicProvider):
        __module__ = "nonexistent.module.xyz"
        id = "test-bad-module"

    assert plugin._manifest_path(BadModuleStub) is None  # type: ignore[type-abstract]


def test_manifest_path_no_file_attribute(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """_manifest_path returns None when the module has no __file__ attribute."""

    class NoFileStub(MusicProvider):
        __module__ = "subshim.testkit.plugin"
        id = "test-no-file"

    # The real module has __file__, so mock builtins.__import__ to return
    # a module without it
    fake_module = MagicMock()
    fake_module.__file__ = None
    monkeypatch.setattr(
        builtins,
        "__import__",
        lambda name, *args, **kwargs: fake_module,
    )
    assert plugin._manifest_path(NoFileStub) is None  # type: ignore[type-abstract]


def test_manifest_path_happy_path(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """_manifest_path returns the manifest.json path next to the module file."""
    manifest = tmp_path / "manifest.json"
    manifest.write_text("{}", encoding="utf-8")

    # Create a temp module file next to the manifest
    module_file = tmp_path / "mymodule.py"
    module_file.write_text("x = 1\n", encoding="utf-8")

    class TempModuleStub(MusicProvider):
        __module__ = "mymodule"
        id = "test-temp-module"

    monkeypatch.setattr(
        builtins,
        "__import__",
        lambda name, *args, **kwargs: type("M", (), {"__file__": str(module_file)})(),
    )
    result = plugin._manifest_path(TempModuleStub)  # type: ignore[type-abstract]
    assert result == module_file.parent / "manifest.json"


# ---------------------------------------------------------------------------
# check_capabilities happy path details
# ---------------------------------------------------------------------------


class EmptyCapabilitiesStub(MusicProvider):
    """Provider declaring an empty capabilities frozenset."""

    id = "test-empty-caps"
    name = "Test EmptyCapabilities"
    capabilities: frozenset[ProviderFeature] = frozenset()

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        async def _aiter() -> AsyncIterator[bytes]:
            yield b"x"

        return StreamHandle(_aiter(), "audio/mpeg")


def test_check_capabilities_empty_frozenset_passes() -> None:
    """check_capabilities passes with an empty capabilities frozenset."""
    check_capabilities(EmptyCapabilitiesStub)


# ---------------------------------------------------------------------------
# check_search: missing method branch
# ---------------------------------------------------------------------------


class NoSearchStub:
    """Provider that does not implement search at all."""

    id = "test-no-search"
    name = "Test NoSearch"

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        async def _aiter() -> AsyncIterator[bytes]:
            yield b"x"

        return StreamHandle(_aiter(), "audio/mpeg")


def test_check_search_missing_method_fails() -> None:
    """check_search fails when provider does not implement 'search'."""
    with pytest.raises(AssertionError, match="does not implement 'search'"):
        check_search(NoSearchStub)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# check_get_track_idempotent: missing method branch
# ---------------------------------------------------------------------------


class NoGetTrackStub:
    """Provider that does not implement get_track at all."""

    id = "test-no-get-track"
    name = "Test NoGetTrack"

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        async def _aiter() -> AsyncIterator[bytes]:
            yield b"x"

        return StreamHandle(_aiter(), "audio/mpeg")


def test_check_get_track_missing_method_fails() -> None:
    """check_get_track_idempotent fails when provider does not implement 'get_track'."""
    with pytest.raises(AssertionError, match="does not implement 'get_track'"):
        check_get_track_idempotent(NoGetTrackStub)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# check_stream: missing method branch
# ---------------------------------------------------------------------------


class NoOpenStreamStub:
    """Provider that does not implement open_stream at all."""

    id = "test-no-open-stream"
    name = "Test NoOpenStream"

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def get_cover(self, cover_id: str) -> bytes:
        return b""


def test_check_stream_missing_method_fails() -> None:
    """check_stream fails when provider does not implement 'open_stream'."""
    with pytest.raises(AssertionError, match="does not implement 'open_stream'"):
        check_stream(NoOpenStreamStub)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# _skip_when_transportless (W2)
# ---------------------------------------------------------------------------


class TransportfulStub(MusicProvider):
    """Declares a transport; must never skip when called with an instance."""

    id = "test-transportful"
    name = "Test Transportful"
    transport: ClassVar[str | None] = "http"
    capabilities: frozenset[ProviderFeature] = frozenset(
        {ProviderFeature.SEARCH, ProviderFeature.GET_TRACK}
    )

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        async def _aiter() -> AsyncIterator[bytes]:
            yield b"x"

        return StreamHandle(_aiter(), "audio/mpeg")


class TransportlessStub(MusicProvider):
    """Declares no transport; must skip when called with an instance."""

    id = "test-transportless"
    name = "Test Transportless"
    transport: ClassVar[str | None] = None
    capabilities: frozenset[ProviderFeature] = frozenset(
        {ProviderFeature.SEARCH, ProviderFeature.GET_TRACK}
    )

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        async def _aiter() -> AsyncIterator[bytes]:
            yield b"x"

        return StreamHandle(_aiter(), "audio/mpeg")


class BareClassStub(MusicProvider):
    """Declares no transport; called as a bare class (no instance) so must not
    skip — nothing is transport-gated without a real instance."""

    id = "test-bare-class"
    name = "Test BareClass"
    transport: ClassVar[str | None] = None
    capabilities: frozenset[ProviderFeature] = frozenset(
        {ProviderFeature.SEARCH, ProviderFeature.GET_TRACK}
    )

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        async def _aiter() -> AsyncIterator[bytes]:
            yield b"x"

        return StreamHandle(_aiter(), "audio/mpeg")


def test_skip_when_transportless_transportful_does_not_skip() -> None:
    """A transportful provider called with an instance is not skipped."""
    plugin._skip_when_transportless(
        "test", "write", TransportfulStub, TransportfulStub()
    )


def test_skip_when_transportless_transportless_skips() -> None:
    """A transportless provider called with an instance raises Skipped."""
    with pytest.raises(Skipped):
        plugin._skip_when_transportless(
            "test", "write", TransportlessStub, TransportlessStub()
        )


def test_skip_when_transportless_no_instance_does_not_skip() -> None:
    """A bare-class call with no instance is never transport-gated."""
    plugin._skip_when_transportless("test", "write", BareClassStub, None)


# ---------------------------------------------------------------------------
# zero-collection guard for the conformance selector
# ---------------------------------------------------------------------------


def test_conformance_mark_collects_at_least_one_test() -> None:
    """The conformance selector must match at least one real test (item 125 slice 1).

    Runs a nested ``--collect-only`` collection with ``-m conformance`` and
    fails when it selects zero tests, so a future change that drops the
    conformance marker from every test is caught instead of silently passing.
    """
    code = pytest.main(
        [
            "-m",
            "conformance",
            "--collect-only",
            "-q",
            "-o",
            "addopts=",
            "-p",
            "no:cacheprovider",
        ]
    )
    assert code == pytest.ExitCode.OK, (
        "conformance selector matched no tests; item 125 slice 1 made the "
        "conformance marker mandatory. Restore the marked conformance tests."
    )


# ---------------------------------------------------------------------------
# Enricher conformance checks
# ---------------------------------------------------------------------------


class ConformingEnricher(EnricherProvider):
    """Reference stub enricher satisfying every enricher conformance check."""

    id = "test-enricher"
    name = "Test Enricher"
    capabilities: ClassVar[frozenset[ProviderFeature]] = frozenset(
        {ProviderFeature.BPM}
    )

    async def enrich(
        self, track: Track, *, audio: AudioSource | None = None
    ) -> MetadataPatch:
        return MetadataPatch(bpm=120)


class RequiresAudioEnricher(EnricherProvider):
    """requires_audio=True enricher that must be skipped without audio."""

    id = "test-requires-audio"
    name = "Test Requires Audio"
    capabilities: ClassVar[frozenset[ProviderFeature]] = frozenset(
        {ProviderFeature.GENRE}
    )
    requires_audio = True

    async def enrich(
        self, track: Track, *, audio: AudioSource | None = None
    ) -> MetadataPatch:
        if audio is None:
            raise RuntimeError("audio is required")
        return MetadataPatch(genre="Rock")


def test_conforming_enricher_passes_all_checks() -> None:
    """A conforming enricher passes every enricher conformance check."""
    check_enricher_contract(ConformingEnricher)
    check_enricher_enrich(ConformingEnricher)
    check_enricher_requires_audio(ConformingEnricher)
    check_enricher_close(ConformingEnricher)
    check_enricher_contract(RequiresAudioEnricher)
    check_enricher_enrich(RequiresAudioEnricher)
    check_enricher_requires_audio(RequiresAudioEnricher)
    check_enricher_close(RequiresAudioEnricher)


def test_check_enricher_contract_rejects_non_subclass() -> None:
    """A class that does not implement EnricherProvider fails the contract."""
    with pytest.raises(AssertionError, match="EnricherProvider subclass"):
        check_enricher_contract(cast(type[EnricherProvider], object))


def test_all_enricher_checks_reject_non_subclass() -> None:
    """Every enricher check rejects an entry point that is not an EnricherProvider."""
    for check in (
        check_enricher_contract,
        check_enricher_enrich,
        check_enricher_requires_audio,
        check_enricher_close,
    ):
        with pytest.raises(AssertionError, match="EnricherProvider subclass"):
            check(cast(type[EnricherProvider], object))


def test_check_enricher_contract_rejects_missing_capability_method() -> None:
    """Declaring a capability without its mapped method fails conformance."""

    class MissingEnrichEnricher(EnricherProvider):
        id = "missing-enrich"
        name = "Missing Enrich"
        capabilities: ClassVar[frozenset[ProviderFeature]] = frozenset(
            {ProviderFeature.MOOD}
        )

    with pytest.raises(AssertionError, match="missing-enrich"):
        check_enricher_contract(cast(type[EnricherProvider], MissingEnrichEnricher))


def test_check_enricher_contract_rejects_empty_id() -> None:
    """An empty enricher id fails conformance."""

    class EmptyIdEnricher(ConformingEnricher):
        id = ""

    with pytest.raises(AssertionError, match="non-empty string"):
        check_enricher_contract(EmptyIdEnricher)


def test_check_enricher_contract_rejects_empty_name() -> None:
    """An empty enricher name fails conformance."""

    class EmptyNameEnricher(ConformingEnricher):
        name = ""

    with pytest.raises(AssertionError, match="non-empty string"):
        check_enricher_contract(EmptyNameEnricher)


@pytest.mark.parametrize("priority", ["high", True, 1.5])
def test_check_enricher_contract_rejects_non_int_priority(priority: Any) -> None:
    """A non-int (or bool) priority fails conformance."""

    class BadPriorityEnricher(ConformingEnricher):
        pass

    BadPriorityEnricher.priority = priority
    with pytest.raises(AssertionError, match="'priority' must be an int"):
        check_enricher_contract(BadPriorityEnricher)


def test_check_enricher_contract_rejects_non_bool_requires_audio() -> None:
    """A non-bool requires_audio fails conformance."""

    class BadRequiresAudioEnricher(ConformingEnricher):
        requires_audio: ClassVar[Any] = "yes"

    with pytest.raises(AssertionError, match="'requires_audio' must be a bool"):
        check_enricher_contract(BadRequiresAudioEnricher)


@pytest.mark.parametrize("rate_limited", ["yes", 1, None])
def test_check_enricher_contract_rejects_non_bool_rate_limited(
    rate_limited: Any,
) -> None:
    """A non-bool rate_limited fails conformance."""

    class BadRateLimitedEnricher(ConformingEnricher):
        id = "bad-rate-limited"

    BadRateLimitedEnricher.rate_limited = rate_limited
    with pytest.raises(AssertionError, match="'rate_limited' must be a bool"):
        check_enricher_contract(BadRateLimitedEnricher)


@pytest.mark.parametrize("interval", [0, -1, -0.5, "90", True, None])
def test_check_enricher_contract_rejects_non_positive_refresh_interval(
    interval: Any,
) -> None:
    """A non-positive or non-numeric refresh interval fails conformance."""

    class BadRefreshIntervalEnricher(ConformingEnricher):
        id = "bad-refresh-interval"

    BadRefreshIntervalEnricher.refresh_interval_seconds = interval
    with pytest.raises(
        AssertionError, match="'refresh_interval_seconds' must be a positive number"
    ):
        check_enricher_contract(BadRefreshIntervalEnricher)


def test_check_enricher_contract_accepts_positive_float_refresh_interval() -> None:
    """A positive float refresh interval is a valid positive number."""

    class FloatRefreshIntervalEnricher(ConformingEnricher):
        id = "float-refresh-interval"
        refresh_interval_seconds: ClassVar[Any] = 3600.5

        async def enrich(
            self, track: Track, *, audio: AudioSource | None = None
        ) -> MetadataPatch:
            return MetadataPatch(bpm=120)

    check_enricher_contract(FloatRefreshIntervalEnricher)


def test_check_enricher_contract_rejects_non_enricher_capability() -> None:
    """A capability outside ENRICHER_FEATURES fails conformance."""

    class ProviderCapabilityEnricher(ConformingEnricher):
        capabilities: ClassVar[frozenset[ProviderFeature]] = frozenset(
            {ProviderFeature.SEARCH}
        )

    with pytest.raises(AssertionError):
        check_enricher_contract(ProviderCapabilityEnricher)


def test_check_enricher_contract_rejects_empty_capabilities() -> None:
    """An empty capability set fails conformance."""

    class EmptyCapabilitiesEnricher(ConformingEnricher):
        capabilities: ClassVar[frozenset[ProviderFeature]] = frozenset()

    with pytest.raises(AssertionError):
        check_enricher_contract(EmptyCapabilitiesEnricher)


def test_check_enricher_contract_requires_subclass_method_not_inherited() -> None:
    """A capability method inherited from a base enricher does not count."""

    class InheritedEnrichEnricher(ConformingEnricher):
        id = "inherited-enrich"
        name = "Inherited Enrich"

    with pytest.raises(AssertionError):
        check_enricher_contract(InheritedEnrichEnricher)


def test_check_enricher_enrich_rejects_wrong_return_type() -> None:
    """A wrong enrich() return type fails conformance."""

    class WrongReturnEnricher(ConformingEnricher):
        id = "wrong-return"

        async def enrich(
            self, track: Track, *, audio: AudioSource | None = None
        ) -> Any:
            return {"bpm": 120}

    with pytest.raises(AssertionError, match="must return MetadataPatch"):
        check_enricher_enrich(WrongReturnEnricher)


def test_check_enricher_enrich_rejects_none_without_audio() -> None:
    """None returned for audio=None is not a MetadataPatch."""

    class NoneWithoutAudioEnricher(ConformingEnricher):
        id = "none-without-audio"

        async def enrich(
            self, track: Track, *, audio: AudioSource | None = None
        ) -> Any:
            if audio is None:
                return None
            return MetadataPatch(bpm=120)

    with pytest.raises(AssertionError, match="must return MetadataPatch"):
        check_enricher_enrich(NoneWithoutAudioEnricher)


def test_check_enricher_enrich_reports_exception() -> None:
    """An exception from enrich() is reported as a conformance failure."""

    class RaisingEnricher(ConformingEnricher):
        id = "raising"

        async def enrich(
            self, track: Track, *, audio: AudioSource | None = None
        ) -> MetadataPatch:
            raise RuntimeError("boom")

    with pytest.raises(AssertionError, match="RuntimeError: boom"):
        check_enricher_enrich(RaisingEnricher)


def test_check_enricher_enrich_rejects_track_mutation() -> None:
    """Mutating the input Track fails conformance."""

    class MutatingTrackEnricher(ConformingEnricher):
        id = "mutating-track"

        async def enrich(
            self, track: Track, *, audio: AudioSource | None = None
        ) -> MetadataPatch:
            track.title = "Mutated"
            return MetadataPatch(bpm=120)

    with pytest.raises(AssertionError, match="must not mutate the input Track"):
        check_enricher_enrich(MutatingTrackEnricher)


def test_check_enricher_enrich_rejects_audio_mutation() -> None:
    """Mutating the input AudioSource fails conformance."""

    class MutatingAudioEnricher(ConformingEnricher):
        id = "mutating-audio"

        async def enrich(
            self, track: Track, *, audio: AudioSource | None = None
        ) -> MetadataPatch:
            if audio is not None:
                audio.content_type = "audio/mutated"
            return MetadataPatch(bpm=120)

    with pytest.raises(AssertionError, match="must not mutate the input AudioSource"):
        check_enricher_enrich(MutatingAudioEnricher)


def test_check_enricher_enrich_rejects_undeclared_patch_key() -> None:
    """A patch key outside the declared capabilities fails conformance."""

    class UndeclaredKeyEnricher(ConformingEnricher):
        id = "undeclared-key"

        async def enrich(
            self, track: Track, *, audio: AudioSource | None = None
        ) -> MetadataPatch:
            return MetadataPatch(genre="Rock")

    with pytest.raises(AssertionError, match="outside declared capabilities") as info:
        check_enricher_enrich(UndeclaredKeyEnricher)
    assert "genre" in str(info.value)
    assert "bpm" in str(info.value)


def test_check_enricher_enrich_accepts_keys_of_all_declared_capabilities() -> None:
    """Patch keys from every declared capability are allowed."""

    class MultiCapabilityEnricher(ConformingEnricher):
        id = "multi-capability"
        capabilities: ClassVar[frozenset[ProviderFeature]] = frozenset(
            {ProviderFeature.BPM, ProviderFeature.GENRE}
        )

        async def enrich(
            self, track: Track, *, audio: AudioSource | None = None
        ) -> MetadataPatch:
            return MetadataPatch(bpm=120, genre="Rock", mood=None)

    check_enricher_contract(MultiCapabilityEnricher)
    check_enricher_enrich(MultiCapabilityEnricher)


def test_check_enricher_enrich_accepts_new_feature_patch_keys() -> None:
    """The new enricher features and their patch keys pass conformance."""

    class NewFeaturesEnricher(ConformingEnricher):
        id = "new-features"
        capabilities: ClassVar[frozenset[ProviderFeature]] = frozenset(
            {
                ProviderFeature.ISRC,
                ProviderFeature.ARTIST_GENRES,
                ProviderFeature.YEAR,
                ProviderFeature.MUSICBRAINZ,
            }
        )

        async def enrich(
            self, track: Track, *, audio: AudioSource | None = None
        ) -> MetadataPatch:
            return MetadataPatch(
                isrc="USRC17607839",
                artist_genres=["rock"],
                year=2020,
                musicbrainz_trackid="track-mbid",
                musicbrainz_albumid="album-mbid",
                musicbrainz_artistid="artist-mbid",
                musicbrainz_albumartistid="album-artist-mbid",
            )

    check_enricher_contract(NewFeaturesEnricher)
    check_enricher_enrich(NewFeaturesEnricher)


def test_check_enricher_enrich_rejects_undeclared_new_feature_patch_key() -> None:
    """A new patch key whose feature is not declared fails conformance."""

    class UndeclaredArtistGenresEnricher(ConformingEnricher):
        id = "undeclared-artist-genres"
        capabilities: ClassVar[frozenset[ProviderFeature]] = frozenset(
            {ProviderFeature.ISRC}
        )

        async def enrich(
            self, track: Track, *, audio: AudioSource | None = None
        ) -> MetadataPatch:
            return MetadataPatch(isrc="USRC17607839", artist_genres=["rock"])

    with pytest.raises(AssertionError, match="outside declared capabilities") as info:
        check_enricher_enrich(UndeclaredArtistGenresEnricher)
    assert "artist_genres" in str(info.value)


def test_check_enricher_instance_wraps_constructor_error() -> None:
    """A non-zero-argument enricher constructor fails with a clear message."""

    class BadInitEnricher(ConformingEnricher):
        id = "bad-init"

        def __init__(self, required: str) -> None:
            self.required = required

    with pytest.raises(AssertionError, match="constructible with no arguments"):
        check_enricher_close(cast(type[EnricherProvider], BadInitEnricher))


def test_check_enricher_close_rejects_non_idempotent_close() -> None:
    """close() raising on its second call fails conformance."""

    class NonIdempotentCloseEnricher(ConformingEnricher):
        id = "non-idempotent-close"

        def __init__(self) -> None:
            self.closed = 0

        async def close(self) -> None:
            self.closed += 1
            if self.closed > 1:
                raise RuntimeError("already closed")

    with pytest.raises(AssertionError, match="close\\(\\) must be optional"):
        check_enricher_close(NonIdempotentCloseEnricher)


def test_check_enricher_close_rejects_non_callable_close() -> None:
    """An enricher overriding close with a non-callable fails conformance."""

    class NonCallableCloseEnricher(ConformingEnricher):
        id = "non-callable-close"
        close: Any = None

    with pytest.raises(AssertionError, match="close\\(\\) hook must be callable"):
        check_enricher_close(NonCallableCloseEnricher)


def test_select_enrichers_for_audio_skips_requires_audio_without_audio() -> None:
    """Core selection keeps metadata-only enrichers and skips audio-only ones."""
    metadata_only = ConformingEnricher()
    audio_only = RequiresAudioEnricher()
    assert select_enrichers_for_audio([metadata_only, audio_only], None) == [
        metadata_only
    ]
    audio = AudioSource()
    audio.track_id = "test:1"
    assert select_enrichers_for_audio([metadata_only, audio_only], audio) == [
        metadata_only,
        audio_only,
    ]


def test_check_enricher_requires_audio_rejects_non_bool() -> None:
    """check_enricher_requires_audio validates the requires_audio type."""

    class BadRequiresAudioEnricher(ConformingEnricher):
        requires_audio: ClassVar[Any] = "yes"

    with pytest.raises(AssertionError, match="'requires_audio' must be a bool"):
        check_enricher_requires_audio(BadRequiresAudioEnricher)


def test_check_enricher_requires_audio_detects_core_dropping_metadata_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A core selection regression dropping a metadata-only enricher is caught."""
    monkeypatch.setattr(
        plugin, "select_enrichers_for_audio", lambda enrichers, audio: []
    )
    with pytest.raises(AssertionError, match="requires_audio=False expects kept"):
        check_enricher_requires_audio(ConformingEnricher)


def test_check_enricher_requires_audio_detects_core_dropping_with_audio(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A core selection regression dropping an enricher with audio is caught."""
    monkeypatch.setattr(
        plugin, "select_enrichers_for_audio", lambda enrichers, audio: []
    )
    with pytest.raises(AssertionError, match="core drops the enricher"):
        check_enricher_requires_audio(RequiresAudioEnricher)


# ---------------------------------------------------------------------------
# enricher_class fixture and conformance discovery
# ---------------------------------------------------------------------------


def test_resolve_enricher_class_returns_class_directly() -> None:
    """_resolve_enricher_class returns the class as-is when given a type."""
    assert plugin._resolve_enricher_class(ConformingEnricher) is ConformingEnricher


def test_resolve_enricher_class_via_entry_point(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_resolve_enricher_class loads an enricher from its entry point."""
    mock_ep = MagicMock()
    mock_ep.name = "test-enricher"
    mock_ep.load.return_value = ConformingEnricher
    monkeypatch.setattr(
        importlib.metadata,
        "entry_points",
        lambda group=None: [mock_ep] if group == "subshim.enrichers" else [],
    )
    assert plugin._resolve_enricher_class("test-enricher") is ConformingEnricher
    mock_ep.load.assert_called_once()


def test_resolve_enricher_class_unknown_entry_point(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_resolve_enricher_class calls pytest.fail when no matching entry point."""
    monkeypatch.setattr(importlib.metadata, "entry_points", lambda group=None: [])
    with pytest.raises(pytest.fail.Exception, match="no entry point"):
        plugin._resolve_enricher_class("nonexistent-enricher")


def test_enricher_class_parametrized_with_class() -> None:
    """enricher_class fixture returns the class when parametrized with a type."""
    request = MagicMock()
    request.param = ConformingEnricher
    result = plugin.enricher_class.__wrapped__(request)  # type: ignore[attr-defined]
    assert result is ConformingEnricher


def test_enricher_class_parametrized_with_entry_point(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """enricher_class fixture resolves an entry point name when parametrized."""
    mock_ep = MagicMock()
    mock_ep.name = "test-enricher"
    mock_ep.load.return_value = ConformingEnricher
    monkeypatch.setattr(
        importlib.metadata,
        "entry_points",
        lambda group=None: [mock_ep] if group == "subshim.enrichers" else [],
    )
    request = MagicMock()
    request.param = "test-enricher"
    result = plugin.enricher_class.__wrapped__(request)  # type: ignore[attr-defined]
    assert result is ConformingEnricher


def test_enricher_class_no_param_single_entry_point(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """enricher_class fixture uses the single installed enricher."""
    mock_ep = MagicMock()
    mock_ep.name = "test-enricher"
    mock_ep.load.return_value = ConformingEnricher
    monkeypatch.setattr(
        importlib.metadata,
        "entry_points",
        lambda group=None: [mock_ep] if group == "subshim.enrichers" else [],
    )
    request = MagicMock(spec=["param"])
    del request.param
    result = plugin.enricher_class.__wrapped__(request)  # type: ignore[attr-defined]
    assert result is ConformingEnricher


def test_enricher_class_no_param_multiple_entry_points(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """enricher_class fixture calls pytest.fail when multiple enrichers installed."""
    monkeypatch.setattr(
        importlib.metadata,
        "entry_points",
        lambda group=None: (
            [MagicMock(), MagicMock()] if group == "subshim.enrichers" else []
        ),
    )
    request = MagicMock(spec=["param"])
    del request.param
    with pytest.raises(pytest.fail.Exception, match="no enricher name specified"):
        plugin.enricher_class.__wrapped__(request)  # type: ignore[attr-defined]


def test_installed_enricher_names_sorted(monkeypatch: pytest.MonkeyPatch) -> None:
    """Conformance discovery reads the subshim.enrichers entry-point group."""
    import subshim.testkit.conformance as conformance

    b = MagicMock()
    b.name = "beta"
    a = MagicMock()
    a.name = "alpha"
    monkeypatch.setattr(
        importlib.metadata,
        "entry_points",
        lambda group=None: [b, a] if group == "subshim.enrichers" else [],
    )
    assert conformance._installed_enricher_names() == ["alpha", "beta"]


def test_conformance_enricher_cases_accept_reference_enricher() -> None:
    """The shipped enricher conformance cases pass on a conforming enricher."""
    import subshim.testkit.conformance as conformance

    conformance.test_conformance_enricher_contract(ConformingEnricher)
    conformance.test_conformance_enricher_enrich(ConformingEnricher)
    conformance.test_conformance_enricher_requires_audio(ConformingEnricher)
    conformance.test_conformance_enricher_close(ConformingEnricher)
