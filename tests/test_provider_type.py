"""Tests for provider type normalization."""

from __future__ import annotations

from subshim.api.main import canonical_provider_type


def test_subsonic_alias_maps_to_entry_point_name() -> None:
    """Legacy ``type: subsonic`` from examples matches the entry point name."""
    assert canonical_provider_type("subsonic") == "subsonic_upstream"


def test_canonical_name_is_unchanged() -> None:
    """The real entry point name passes through as is."""
    assert canonical_provider_type("subsonic_upstream") == "subsonic_upstream"


def test_unknown_type_is_unchanged() -> None:
    """An unknown type stays untouched so it is reported as unconfigured."""
    assert canonical_provider_type("yandex") == "yandex"
    assert canonical_provider_type("") == ""
