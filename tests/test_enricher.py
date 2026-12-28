"""Tests for the enricher plugin contract (core/enricher.py)."""

from __future__ import annotations

import pytest

from subshim.core.enricher import (
    ENRICHER_CAPABILITY_MAP,
    ENRICHER_FEATURES,
    ENRICHER_PATCH_KEYS,
    AudioSource,
    EnricherProvider,
    MetadataPatch,
    check_enricher_capabilities,
)
from subshim.core.models import Track
from subshim.core.provider import CAPABILITY_METHOD_MAP, ProviderFeature


class _GoodEnricher(EnricherProvider):
    id = "test-good"
    name = "Test Good"
    capabilities = ENRICHER_FEATURES

    async def enrich(
        self,
        track: Track,
        *,
        audio: AudioSource | None = None,
    ) -> MetadataPatch:
        return MetadataPatch(bpm=120, mood="happy")


class _NoEnrichMethod(EnricherProvider):
    id = "test-no-enrich"
    name = "Test No Enrich"
    capabilities = frozenset({ProviderFeature.BPM})


class _MissingCapabilities(EnricherProvider):
    id = "test-missing-caps"
    name = "Test Missing Caps"


class _EmptyCapabilities(EnricherProvider):
    id = "test-empty-caps"
    name = "Test Empty Caps"
    capabilities = frozenset()


class _NonFrozensetCapabilities(EnricherProvider):
    id = "test-non-frozenset"
    name = "Test Non Frozenset"
    capabilities = {ProviderFeature.BPM}  # type: ignore[assignment]


class _UnknownFeature(EnricherProvider):
    id = "test-unknown-feature"
    name = "Test Unknown Feature"
    capabilities = frozenset({"not_a_real_feature"})  # type: ignore[arg-type]


class _ProviderOnlyFeature(EnricherProvider):
    id = "test-provider-only"
    name = "Test Provider Only"
    capabilities = frozenset({ProviderFeature.SEARCH})


def test_enricher_features_are_eight_members() -> None:
    assert ENRICHER_FEATURES == frozenset(
        {
            ProviderFeature.ACOUSTID,
            ProviderFeature.BPM,
            ProviderFeature.MOOD,
            ProviderFeature.GENRE,
            ProviderFeature.ISRC,
            ProviderFeature.ARTIST_GENRES,
            ProviderFeature.YEAR,
            ProviderFeature.MUSICBRAINZ,
        }
    )
    for feature in ENRICHER_FEATURES:
        assert ENRICHER_CAPABILITY_MAP[feature] == ["enrich"]
        assert feature not in CAPABILITY_METHOD_MAP
    assert ENRICHER_PATCH_KEYS == {
        ProviderFeature.ACOUSTID: frozenset({"acoustid_id", "acoustid_fingerprint"}),
        ProviderFeature.BPM: frozenset({"bpm"}),
        ProviderFeature.MOOD: frozenset({"mood"}),
        ProviderFeature.GENRE: frozenset({"genre"}),
        ProviderFeature.ISRC: frozenset({"isrc"}),
        ProviderFeature.ARTIST_GENRES: frozenset({"artist_genres"}),
        ProviderFeature.YEAR: frozenset({"year"}),
        ProviderFeature.MUSICBRAINZ: frozenset(
            {
                "musicbrainz_trackid",
                "musicbrainz_albumid",
                "musicbrainz_artistid",
                "musicbrainz_albumartistid",
            }
        ),
    }


def test_good_enricher_passes_check() -> None:
    check_enricher_capabilities(_GoodEnricher)


def test_no_enrich_method_fails() -> None:
    with pytest.raises(AssertionError, match="enrich"):
        check_enricher_capabilities(_NoEnrichMethod)  # type: ignore[type-abstract]


def test_missing_capabilities_fails() -> None:
    with pytest.raises(AssertionError, match="does not declare"):
        check_enricher_capabilities(_MissingCapabilities)  # type: ignore[type-abstract]


def test_empty_capabilities_fails() -> None:
    with pytest.raises(AssertionError, match="empty"):
        check_enricher_capabilities(_EmptyCapabilities)  # type: ignore[type-abstract]


def test_non_frozenset_capabilities_fails() -> None:
    with pytest.raises(AssertionError, match="frozenset"):
        check_enricher_capabilities(_NonFrozensetCapabilities)  # type: ignore[type-abstract]


def test_unknown_feature_fails() -> None:
    with pytest.raises(AssertionError, match="not a ProviderFeature"):
        check_enricher_capabilities(_UnknownFeature)  # type: ignore[type-abstract]


def test_provider_only_feature_fails() -> None:
    with pytest.raises(AssertionError, match="not an enricher feature"):
        check_enricher_capabilities(_ProviderOnlyFeature)  # type: ignore[type-abstract]


class _MetadataPatchModel:
    pass


def test_metadata_patch_defaults_are_none() -> None:
    patch = MetadataPatch()
    assert patch.bpm is None
    assert patch.mood is None
    assert patch.acoustid_id is None
    assert patch.acoustid_fingerprint is None
    assert patch.title is None


def test_metadata_patch_populated_fields_only() -> None:
    patch = MetadataPatch(bpm=120, mood="happy", acoustid_id="acoustid:abc")
    assert patch.bpm == 120
    assert patch.mood == "happy"
    assert patch.acoustid_id == "acoustid:abc"
    assert patch.acoustid_fingerprint is None


def test_metadata_patch_is_not_a_track() -> None:
    patch = MetadataPatch(bpm=120)
    assert not hasattr(patch, "id")
    assert not hasattr(patch, "provider")


def test_audio_source_attributes() -> None:
    source = AudioSource()
    source.track_id = "subshim:t1"
    source.local_path = "track.mp3"
    source.content_type = "audio/mpeg"
    assert source.track_id == "subshim:t1"
    assert source.local_path == "track.mp3"
    assert source.content_type == "audio/mpeg"


def test_enricher_provides_a_patch_not_a_track() -> None:
    import asyncio

    patch = asyncio.run(
        _GoodEnricher().enrich(Track(id="x:t1", provider="x", title="T", artist="A"))
    )
    assert isinstance(patch, MetadataPatch)
    assert patch.bpm == 120
    assert patch.mood == "happy"
