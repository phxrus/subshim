"""Unit tests for scripts/check_plugin_api.py proving the pure decision logic.

Tests the `decide` functions in isolation (no git, no filesystem):

* ABC change without ADR and without version bump -> fail.
* ABC change + ADR only -> fail.
* ABC change + version bump only -> fail.
* ABC change + ADR + version bump -> pass.
* no ABC change (even with ADR/bump) -> pass.
* additive ProviderFeature members and CAPABILITY_METHOD_MAP entries -> pass.
* removed or value-changed ProviderFeature member / map entry -> fail.

Tests `extract_surface` prove that adding/removing/renaming an abstract method
and changing a signature are all detected as ABC surface changes.
"""

from __future__ import annotations

import sys

sys.path.insert(0, "scripts")

from check_plugin_api import (  # noqa: E402
    AbcSurface,
    EnricherSurface,
    FrozenSurface,
    additive_violations,
    decide_abc,
    decide_additive,
    decide_frozen,
    extract_abc_surface,
    extract_enricher_surface,
    extract_frozen_surface,
)

# Canonical MusicProvider source (module-level PLUGIN_API_VERSION, two
# abstract methods, one non-abstract default).
_MUSIC_PROVIDER_SOURCE = '''from __future__ import annotations

PLUGIN_API_VERSION = "1"


class MusicProvider:
    id: str

    name: str

    @abstractmethod
    def search(self, query: str, *, limit: int = 20) -> list[str]:
        """Search."""

    @abstractmethod
    def get_track(self, track_id: str) -> str | None:
        """Get track."""

    def search_all(self, query: str) -> list[str]:
        """Non-abstract default."""
        return []
'''

# Method templates keyed by name; each value is the indented class-body text
# for one method (with its decorator if abstract).
_METHODS = {
    "search": (
        "    @abstractmethod\n"
        "    def search(self, query: str, *, limit: int = 20) -> list[str]:\n"
        '        """Search."""\n'
    ),
    "get_track": (
        "    @abstractmethod\n"
        "    def get_track(self, track_id: str) -> str | None:\n"
        '        """Get track."""\n'
    ),
    "get_album": (
        "    @abstractmethod\n"
        "    def get_album(self, album_id: str) -> str | None:\n"
        '        """Album."""\n'
    ),
    "search_all": (
        "    def search_all(self, query: str) -> list[str]:\n"
        '        """Non-abstract default."""\n'
        "        return []\n"
    ),
}


def _source(methods: list[str], version: str = "1") -> str:
    body = "\n".join(_METHODS[m] for m in methods)
    return (
        "from __future__ import annotations\n\n"
        f'PLUGIN_API_VERSION = "{version}"\n\n\n'
        "class MusicProvider:\n"
        "    id: str\n\n"
        "    name: str\n\n"
        f"{body}"
    )


def _parse(source: str) -> AbcSurface:
    return extract_abc_surface(source)


# Frozen-surface fixtures (provider.py + models.py fragments).
_PROVIDER_SOURCE = """from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import ClassVar

PLUGIN_API_VERSION = "1"


class ProviderFeature(str, Enum):
    SEARCH = "search"
    GET_TRACK = "get_track"
    GET_ALBUM = "get_album"
    GET_ARTIST = "get_artist"
    STREAM = "stream"


CAPABILITY_METHOD_MAP: dict = {
    ProviderFeature.SEARCH: ["search"],
    ProviderFeature.GET_TRACK: ["get_track"],
    ProviderFeature.GET_ALBUM: ["get_album"],
    ProviderFeature.GET_ARTIST: ["get_artist"],
    ProviderFeature.STREAM: ["open_stream"],
}

class SearchResult:
    tracks: list["Track"] = field(default_factory=list)


class Quality(str, Enum):
    LOW = "low"
    HIGH = "high"


class StreamHandle:
    def __init__(self, iterator, content_type: str, content_length: int | None = None):
        self.content_type = content_type
        self.content_length = content_length


class TrackMetadata:
    title: str


class Track(TrackMetadata):
    id: str
    provider: str
"""
_MODELS_SOURCE = """from __future__ import annotations

from enum import Enum


class Quality(str, Enum):
    LOW = "low"
    HIGH = "high"


class StreamHandle:
    def __init__(self, iterator, content_type: str, content_length: int | None = None):
        self.content_type = content_type
        self.content_length = content_length


class TrackMetadata:
    title: str


class Track(TrackMetadata):
    id: str
    provider: str
"""


def _frozen(provider_source: str, models_source: str) -> FrozenSurface:
    return extract_frozen_surface(provider_source, models_source)


def test_frozen_surface_unchanged_passes() -> None:
    """No change to the strict frozen surface -> pass."""
    passed, message = decide_frozen(
        {
            "SearchResult fields": False,
            "Quality members": False,
            "StreamHandle.__init__ params": False,
            "Track fields": False,
        }
    )
    assert passed is True
    assert "PASS" in message
    passed_additive, additive_message = decide_additive(
        {
            "ProviderFeature members": [],
            "CAPABILITY_METHOD_MAP entries": [],
        }
    )
    assert passed_additive is True
    assert "PASS" in additive_message


def test_adding_provider_feature_member_and_map_key_passes() -> None:
    """Additive ProviderFeature members and map entries pass the guard."""
    base = _frozen(_PROVIDER_SOURCE, _MODELS_SOURCE)
    after_source = _PROVIDER_SOURCE.replace(
        '    STREAM = "stream"\n',
        '    STREAM = "stream"\n    SEARCH_OFFSETS = "search_offsets"\n',
    ).replace(
        '    ProviderFeature.STREAM: ["open_stream"],\n',
        '    ProviderFeature.STREAM: ["open_stream"],\n'
        '    ProviderFeature.SEARCH_OFFSETS: ["search_page"],\n',
    )
    after = _frozen(after_source, _MODELS_SOURCE)

    added = {
        name
        for name, _ in after.provider_feature_members - base.provider_feature_members
    }
    assert added == {"SEARCH_OFFSETS"}
    violations = additive_violations(base, after)
    assert violations == {
        "ProviderFeature members": [],
        "CAPABILITY_METHOD_MAP entries": [],
    }
    passed, message = decide_additive(violations)
    assert passed is True
    assert "PASS" in message


def test_adding_enricher_only_provider_feature_member_passes() -> None:
    """An enricher-only ProviderFeature needs no CAPABILITY_METHOD_MAP entry."""
    base = _frozen(_PROVIDER_SOURCE, _MODELS_SOURCE)
    after_source = _PROVIDER_SOURCE.replace(
        '    STREAM = "stream"\n',
        '    STREAM = "stream"\n    ISRC = "isrc"\n',
    )
    after = _frozen(after_source, _MODELS_SOURCE)
    violations = additive_violations(base, after)
    assert violations == {
        "ProviderFeature members": [],
        "CAPABILITY_METHOD_MAP entries": [],
    }
    passed, message = decide_additive(violations)
    assert passed is True
    assert "PASS" in message


def test_removing_provider_feature_member_fails() -> None:
    """Removing an existing ProviderFeature member fails the guard."""
    base = _frozen(_PROVIDER_SOURCE, _MODELS_SOURCE)
    after_source = _PROVIDER_SOURCE.replace('    STREAM = "stream"\n', "")
    after = _frozen(after_source, _MODELS_SOURCE)
    violations = additive_violations(base, after)
    assert violations["ProviderFeature members"]
    assert any("STREAM" in entry for entry in violations["ProviderFeature members"])
    passed, message = decide_additive(violations)
    assert passed is False
    assert "ProviderFeature members" in message


def test_changing_provider_feature_value_fails() -> None:
    """Changing an existing ProviderFeature value fails the guard."""
    base = _frozen(_PROVIDER_SOURCE, _MODELS_SOURCE)
    after_source = _PROVIDER_SOURCE.replace('SEARCH = "search"', 'SEARCH = "find"')
    after = _frozen(after_source, _MODELS_SOURCE)
    violations = additive_violations(base, after)
    assert violations["ProviderFeature members"]
    passed, message = decide_additive(violations)
    assert passed is False
    assert "ProviderFeature members" in message
    assert "SEARCH" in message


def test_removing_capability_method_map_key_fails() -> None:
    """Removing an existing CAPABILITY_METHOD_MAP key fails the guard."""
    base = _frozen(_PROVIDER_SOURCE, _MODELS_SOURCE)
    after_source = _PROVIDER_SOURCE.replace(
        '    ProviderFeature.STREAM: ["open_stream"],\n', ""
    )
    after = _frozen(after_source, _MODELS_SOURCE)
    violations = additive_violations(base, after)
    assert violations["ProviderFeature members"] == []
    assert violations["CAPABILITY_METHOD_MAP entries"] == ["STREAM"]
    passed, message = decide_additive(violations)
    assert passed is False
    assert "CAPABILITY_METHOD_MAP entries" in message
    assert "STREAM" in message


def test_changing_capability_method_map_entry_fails() -> None:
    """Changing the mapped methods of an existing map key fails the guard."""
    base = _frozen(_PROVIDER_SOURCE, _MODELS_SOURCE)
    after_source = _PROVIDER_SOURCE.replace(
        '    ProviderFeature.STREAM: ["open_stream"],',
        '    ProviderFeature.STREAM: ["stream"],',
    )
    after = _frozen(after_source, _MODELS_SOURCE)
    violations = additive_violations(base, after)
    assert violations["ProviderFeature members"] == []
    assert violations["CAPABILITY_METHOD_MAP entries"] == ["STREAM"]
    passed, message = decide_additive(violations)
    assert passed is False
    assert "CAPABILITY_METHOD_MAP entries" in message
    assert "STREAM" in message


def test_frozen_track_field_changes_fails() -> None:
    """A changed Track field fails the guard."""
    base = _frozen(_PROVIDER_SOURCE, _MODELS_SOURCE)
    after_source = _MODELS_SOURCE.replace("id: str", "external_id: str")
    after = _frozen(_PROVIDER_SOURCE, after_source)
    changed = base.track_fields != after.track_fields
    assert changed
    passed, message = decide_frozen(
        {
            "SearchResult fields": False,
            "Quality members": False,
            "StreamHandle.__init__ params": False,
            "Track fields": changed,
        }
    )
    assert passed is False
    assert "Track fields" in message


def test_abc_change_no_adr_no_bump_fails() -> None:
    """ABC change without ADR and without version bump -> fail."""
    passed, message = decide_abc(
        abc_changed=True, adr_changed=False, version_bumped=False
    )
    assert passed is False
    assert "FAIL" in message
    assert "an ADR file added or modified under docs/adr/" in message
    assert "PLUGIN_API_VERSION bumped" in message


def test_abc_change_adr_only_fails() -> None:
    """ABC change + ADR only -> fail (version bump missing)."""
    passed, message = decide_abc(
        abc_changed=True, adr_changed=True, version_bumped=False
    )
    assert passed is False
    assert "PLUGIN_API_VERSION bumped" in message


def test_abc_change_bump_only_fails() -> None:
    """ABC change + version bump only -> fail (ADR missing)."""
    passed, message = decide_abc(
        abc_changed=True, adr_changed=False, version_bumped=True
    )
    assert passed is False
    assert "an ADR file added or modified under docs/adr/" in message


def test_abc_change_adr_and_bump_passes() -> None:
    """ABC change + ADR + version bump -> pass."""
    passed, message = decide_abc(
        abc_changed=True, adr_changed=True, version_bumped=True
    )
    assert passed is True
    assert "PASS" in message


def test_no_abc_change_passes() -> None:
    """No ABC change -> pass even with ADR and bump."""
    passed, message = decide_abc(
        abc_changed=False, adr_changed=True, version_bumped=True
    )
    assert passed is True
    assert "unchanged" in message


def test_no_abc_change_no_governance_passes() -> None:
    """No ABC change and no ADR/bump -> pass."""
    passed, message = decide_abc(
        abc_changed=False, adr_changed=False, version_bumped=False
    )
    assert passed is True
    assert "PASS" in message


def test_extract_surface_detects_abstract_methods() -> None:
    """The abstract methods of MusicProvider are extracted."""
    surface = _parse(_MUSIC_PROVIDER_SOURCE)
    assert surface.plugin_api_version == "1"
    names = {m.name for m in surface.methods}
    assert names == {"search", "get_track"}
    assert "search_all" not in names  # not abstract


def test_extract_surface_detects_adding_abstract_method() -> None:
    """Adding an abstract method is an ABC surface change."""
    before = _parse(_source(["search", "get_track", "search_all"]))
    after = _parse(_source(["search", "get_track", "get_album", "search_all"]))
    assert before.methods != after.methods
    assert {m.name for m in after.methods} == {"search", "get_track", "get_album"}


def test_extract_surface_detects_removing_abstract_method() -> None:
    """Removing an abstract method is an ABC surface change."""
    before = _parse(_source(["search", "get_track", "search_all"]))
    after = _parse(_source(["search", "search_all"]))
    assert before.methods != after.methods
    assert {m.name for m in after.methods} == {"search"}


def test_extract_surface_detects_renaming_abstract_method() -> None:
    """Renaming an abstract method is an ABC surface change."""
    source = _MUSIC_PROVIDER_SOURCE.replace(
        "def search(self, query: str, *, limit: int = 20)",
        "def find(self, query: str, *, limit: int = 20)",
    )
    before = _parse(_MUSIC_PROVIDER_SOURCE)
    after = _parse(source)
    assert before.methods != after.methods
    assert {m.name for m in after.methods} == {"find", "get_track"}


def test_extract_surface_detects_signature_change() -> None:
    """Changing a signature (default / annotation / parameter kind) is a change."""
    before = _parse(_source(["search", "get_track", "search_all"]))

    source_default = _MUSIC_PROVIDER_SOURCE.replace(
        "limit: int = 20", "limit: int = 50"
    )
    after_default = _parse(source_default)
    assert before.methods != after_default.methods

    source_return = _MUSIC_PROVIDER_SOURCE.replace("-> list[str]:", "-> list[int]:")
    after_return = _parse(source_return)
    assert before.methods != after_return.methods

    source_kw = _MUSIC_PROVIDER_SOURCE.replace(
        "def search(self, query: str, *, limit: int = 20)",
        "def search(self, query: str, limit: int = 20)",
    )
    after_kw = _parse(source_kw)
    assert before.methods != after_kw.methods


_ENRICHER_SOURCE = """from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import field
from typing import ClassVar

from pydantic import BaseModel


class AudioSource:
    track_id: str
    local_path: str | None
    content_type: str | None

    async def open_stream(self): ...


class MetadataPatch(BaseModel):
    bpm: int | None = None
    mood: str | None = None
    extra: dict[str, int] = field(default_factory=dict)


class EnricherProvider(ABC):
    id: ClassVar[str]
    name: ClassVar[str]
    priority: ClassVar[int] = 100
    rate_limited: ClassVar[bool] = False
    refresh_interval_seconds: ClassVar[int] = 90 * 24 * 60 * 60
    requires_audio: ClassVar[bool] = False

    @abstractmethod
    async def enrich(
        self, track: object, *, audio: AudioSource | None = None
    ) -> MetadataPatch: ...

    async def close(self) -> None: ...
"""


def _enricher(source: str = _ENRICHER_SOURCE) -> EnricherSurface:
    return extract_enricher_surface(source)


def test_extract_enricher_surface_captures_frozen_members() -> None:
    """The guard extracts EnricherProvider, MetadataPatch and AudioSource surfaces."""
    surface = _enricher()
    assert {attr[0] for attr in surface.enricher_provider_attrs} == {
        "id",
        "name",
        "priority",
        "rate_limited",
        "refresh_interval_seconds",
        "requires_audio",
    }
    assert {
        method.name: method.is_abstract for method in surface.enricher_provider_methods
    } == {"enrich": True, "close": False}
    assert {attr[0] for attr in surface.metadata_patch_fields} == {
        "bpm",
        "mood",
        "extra",
    }
    assert {attr[0] for attr in surface.audio_source_attrs} == {
        "track_id",
        "local_path",
        "content_type",
    }
    assert {method.name for method in surface.audio_source_methods} == {"open_stream"}


def test_enricher_provider_attr_default_change_is_drift() -> None:
    """Changing an EnricherProvider class attribute default fails the guard."""
    before = _enricher()
    after = _enricher(
        _ENRICHER_SOURCE.replace(
            "priority: ClassVar[int] = 100", "priority: ClassVar[int] = 200"
        )
    )
    changed = before.enricher_provider_attrs != after.enricher_provider_attrs
    assert changed
    passed, message = decide_frozen(
        {
            "SearchResult fields": False,
            "Quality members": False,
            "StreamHandle.__init__ params": False,
            "Track fields": False,
            "EnricherProvider attributes": changed,
            "EnricherProvider methods": False,
            "MetadataPatch fields": False,
            "AudioSource attributes": False,
            "AudioSource methods": False,
        }
    )
    assert passed is False
    assert "EnricherProvider attributes" in message


def test_enricher_provider_method_signature_change_is_drift() -> None:
    """Changing an EnricherProvider method signature or abstractness fails."""
    before = _enricher()
    after_sig = _enricher(
        _ENRICHER_SOURCE.replace(
            "self, track: object, *, audio: AudioSource | None = None",
            "self, track: object",
        )
    )
    assert before.enricher_provider_methods != after_sig.enricher_provider_methods
    after_abstract = _enricher(_ENRICHER_SOURCE.replace("    @abstractmethod\n", ""))
    assert before.enricher_provider_methods != after_abstract.enricher_provider_methods


def test_metadata_patch_field_change_is_drift() -> None:
    """Adding or changing a MetadataPatch field fails the guard."""
    before = _enricher()
    after = _enricher(
        _ENRICHER_SOURCE.replace(
            "mood: str | None = None",
            "mood: str | None = None\n    genre: str | None = None",
        )
    )
    assert before.metadata_patch_fields != after.metadata_patch_fields


def test_audio_source_attr_and_method_changes_are_drift() -> None:
    """Changing AudioSource attributes or open_stream fails the guard."""
    before = _enricher()
    after_attr = _enricher(_ENRICHER_SOURCE.replace("track_id: str", "track_id: int"))
    assert before.audio_source_attrs != after_attr.audio_source_attrs
    after_method = _enricher(
        _ENRICHER_SOURCE.replace(
            "async def open_stream(self): ...",
            "async def open_stream(self, *, offset: int = 0): ...",
        )
    )
    assert before.audio_source_methods != after_method.audio_source_methods
