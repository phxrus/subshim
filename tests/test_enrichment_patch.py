"""Tests for ADR-0025 enrichment patch validation, merge, and provenance.

These pin the normative enrichment schema written into ``Track.extra``:

    extra["enrichment"] = {
        "version": 1,
        "fields": {field: value, ...},
        "sources": {
            field: {
                "enricher": enricher_id,
                "enriched_at": iso_utc,
                "refresh_after": iso_utc,
            }
        },
    }
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from subshim.core.enricher import ENRICHER_FEATURES, MetadataPatch
from subshim.core.provider import ProviderFeature
from subshim.services.enrichment import (
    ENRICHMENT_KEY,
    ENRICHMENT_SCHEMA_VERSION,
    FIELD_TO_FEATURE,
    PATCH_FIELDS,
    _is_json_compatible,
    merge_candidates,
    merge_patch,
    validate_patch,
)

NOW = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)


def _patch(**fields: object) -> MetadataPatch:
    return MetadataPatch(**fields)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# validate_patch
# ---------------------------------------------------------------------------


def test_validate_patch_drops_none_fields() -> None:
    """None means 'no value': never present in the returned dict."""
    patch = _patch(bpm=120, mood=None, acoustid_id=None, genre="rock")
    out = validate_patch(patch, ENRICHER_FEATURES)
    assert out == {"bpm": 120, "genre": "rock"}


def test_validate_patch_keeps_only_declared_feature_fields() -> None:
    """A field whose feature is not in allowed_features is dropped."""
    patch = _patch(bpm=120, mood="happy")
    out = validate_patch(patch, frozenset({ProviderFeature.BPM}))
    assert out == {"bpm": 120}


def test_validate_patch_drops_out_of_scope_fields() -> None:
    """Non-enrichment fields (title, artist) are dropped, never raised."""
    patch = _patch(title="T", artist="A", bpm=120)
    out = validate_patch(patch, ENRICHER_FEATURES)
    assert out == {"bpm": 120}
    assert "title" not in out and "artist" not in out


def test_validate_patch_empty_when_nothing_allowed() -> None:
    patch = _patch(bpm=120)
    out = validate_patch(patch, frozenset())
    assert out == {}


def test_validate_patch_returns_empty_for_empty_patch() -> None:
    patch = _patch()
    out = validate_patch(patch, ENRICHER_FEATURES)
    assert out == {}


def test_validate_patch_all_eight_features() -> None:
    patch = _patch(
        bpm=120,
        mood="happy",
        acoustid_id="acoustid:abc",
        acoustid_fingerprint="fp:123",
        genre="rock",
        isrc="USRC17607839",
        artist_genres=["rock", "electronic"],
        year=2020,
        musicbrainz_trackid="track-mbid",
        musicbrainz_albumid="album-mbid",
        musicbrainz_artistid="artist-mbid",
        musicbrainz_albumartistid="album-artist-mbid",
    )
    out = validate_patch(patch, ENRICHER_FEATURES)
    assert out == {
        "bpm": 120,
        "mood": "happy",
        "acoustid_id": "acoustid:abc",
        "acoustid_fingerprint": "fp:123",
        "genre": "rock",
        "isrc": "USRC17607839",
        "artist_genres": ["rock", "electronic"],
        "year": 2020,
        "musicbrainz_trackid": "track-mbid",
        "musicbrainz_albumid": "album-mbid",
        "musicbrainz_artistid": "artist-mbid",
        "musicbrainz_albumartistid": "album-artist-mbid",
    }


def test_validate_patch_drops_undeclared_new_feature_fields() -> None:
    """Declared capabilities gate the new feature patch keys."""
    patch = _patch(
        isrc="USRC17607839",
        artist_genres=["rock"],
        year=2020,
        musicbrainz_trackid="track-mbid",
        musicbrainz_albumid="album-mbid",
        musicbrainz_artistid="artist-mbid",
        musicbrainz_albumartistid="album-artist-mbid",
    )
    assert validate_patch(patch, frozenset({ProviderFeature.ISRC})) == {
        "isrc": "USRC17607839"
    }
    assert validate_patch(patch, frozenset({ProviderFeature.ARTIST_GENRES})) == {
        "artist_genres": ["rock"]
    }
    assert validate_patch(patch, frozenset({ProviderFeature.YEAR})) == {"year": 2020}
    assert validate_patch(patch, frozenset({ProviderFeature.MUSICBRAINZ})) == {
        "musicbrainz_trackid": "track-mbid",
        "musicbrainz_albumid": "album-mbid",
        "musicbrainz_artistid": "artist-mbid",
        "musicbrainz_albumartistid": "album-artist-mbid",
    }


def test_patch_fields_covers_every_mapped_patch_key() -> None:
    assert set(PATCH_FIELDS) == set(FIELD_TO_FEATURE)


# ---------------------------------------------------------------------------
# merge_patch
# ---------------------------------------------------------------------------


def test_merge_patch_writes_exact_schema() -> None:
    result = merge_patch(
        None,
        {"bpm": 120},
        enricher_id="mb",
        capability_feature=ProviderFeature.BPM,
        now=NOW,
        refresh_interval_seconds=86400,
    )
    assert result["version"] == ENRICHMENT_SCHEMA_VERSION
    assert result["fields"] == {"bpm": 120}
    source = result["sources"]["bpm"]
    assert source["enricher"] == "mb"
    assert source["enriched_at"] == "2026-01-01T12:00:00Z"
    assert source["refresh_after"] == "2026-01-02T12:00:00Z"


def test_merge_patch_preserves_other_extra_keys() -> None:
    existing = {
        "other": "keep",
        "enrichment": {"version": 1, "fields": {}, "sources": {}},
    }
    result = merge_patch(
        existing,
        {"mood": "happy"},
        enricher_id="mb",
        capability_feature=ProviderFeature.MOOD,
        now=NOW,
        refresh_interval_seconds=3600,
    )
    assert result["other"] == "keep"
    assert result["version"] == 1


def test_merge_patch_merge_keeps_existing_fields() -> None:
    existing = {
        "version": 1,
        "fields": {"bpm": 100},
        "sources": {
            "bpm": {"enricher": "old", "enriched_at": "x", "refresh_after": "y"}
        },
    }
    result = merge_patch(
        existing,
        {"mood": "happy"},
        enricher_id="mb",
        capability_feature=ProviderFeature.MOOD,
        now=NOW,
        refresh_interval_seconds=3600,
    )
    assert result["fields"] == {"bpm": 100, "mood": "happy"}


def test_merge_patch_never_touches_provider_owned_keys() -> None:
    existing = {"provider": "local", "extra_key": 1}
    result = merge_patch(
        existing,
        {"bpm": 120},
        enricher_id="mb",
        capability_feature=ProviderFeature.BPM,
        now=NOW,
        refresh_interval_seconds=3600,
    )
    assert result["provider"] == "local"
    assert result["extra_key"] == 1


def test_merge_patch_field_not_mapped_to_feature_is_skipped() -> None:
    """bpm patch applied under MOOD capability is skipped (out of feature scope)."""
    result = merge_patch(
        None,
        {"bpm": 120},
        enricher_id="mb",
        capability_feature=ProviderFeature.MOOD,
        now=NOW,
        refresh_interval_seconds=3600,
    )
    assert result["fields"] == {}


def test_merge_patch_refresh_after_is_future() -> None:
    result = merge_patch(
        None,
        {"bpm": 120},
        enricher_id="mb",
        capability_feature=ProviderFeature.BPM,
        now=NOW,
        refresh_interval_seconds=86400,
    )
    refresh = datetime.fromisoformat(
        result["sources"]["bpm"]["refresh_after"].replace("Z", "+00:00")
    )
    assert refresh == NOW + timedelta(seconds=86400)


# ---------------------------------------------------------------------------
# merge_candidates
# ---------------------------------------------------------------------------


def test_merge_candidates_fresh_higher_priority_wins() -> None:
    candidates = [
        ("low", 200, True, "low-val"),
        ("high", 100, True, "high-val"),
    ]
    value, src = merge_candidates(candidates)
    assert value == "high-val"
    assert src == "high"


def test_merge_candidates_tie_breaks_by_id() -> None:
    candidates = [
        ("bbb", 100, True, "bbb-val"),
        ("aaa", 100, True, "aaa-val"),
    ]
    value, src = merge_candidates(candidates)
    assert value == "aaa-val"
    assert src == "aaa"


def test_merge_candidates_stale_only_when_no_fresh() -> None:
    candidates = [
        ("fresh", 100, True, None),
        ("stale", 100, False, "stale-val"),
    ]
    value, src = merge_candidates(candidates)
    assert value == "stale-val"
    assert src == "stale"


def test_merge_candidates_lower_priority_fills_uncovered_field() -> None:
    """Lower priority fills only when no fresh higher-priority value exists."""
    candidates = [
        ("high", 100, True, None),
        ("low", 200, True, "low-val"),
    ]
    value, src = merge_candidates(candidates)
    assert value == "low-val"
    assert src == "low"


def test_merge_candidates_none_when_no_values() -> None:
    candidates = [("a", 100, True, None), ("b", 200, False, None)]
    value, src = merge_candidates(candidates)
    assert value is None
    assert src is None


def test_merge_candidates_fresh_beats_stale_regardless_of_priority() -> None:
    candidates = [
        ("stale-low-prio", 100, False, "stale"),
        ("fresh-high-prio", 200, True, "fresh"),
    ]
    value, src = merge_candidates(candidates)
    assert value == "fresh"
    assert src == "fresh-high-prio"


def test_enrichment_key_and_version_constants() -> None:
    assert ENRICHMENT_KEY == "enrichment"
    assert ENRICHMENT_SCHEMA_VERSION == 1


# ---------------------------------------------------------------------------
# _is_json_compatible (missing-line coverage)
# ---------------------------------------------------------------------------


def test_is_json_compatible_none_is_true() -> None:
    assert _is_json_compatible(None) is True


def test_is_json_compatible_list_of_scalars_is_true() -> None:
    assert _is_json_compatible([1, "two", 3.0, True, None]) is True


def test_is_json_compatible_list_with_non_scalar_is_false() -> None:
    assert _is_json_compatible([1, object()]) is False


def test_is_json_compatible_dict_with_str_keys_is_true() -> None:
    assert _is_json_compatible({"a": 1, "b": None}) is True


def test_is_json_compatible_dict_with_non_str_key_is_false() -> None:
    assert _is_json_compatible({1: "a"}) is False


def test_is_json_compatible_unknown_object_is_false() -> None:
    assert _is_json_compatible(object()) is False


# ---------------------------------------------------------------------------
# validate_patch malformed value (missing-line coverage)
# ---------------------------------------------------------------------------


def test_validate_patch_drops_malformed_value_without_raising() -> None:
    """A non-JSON-compatible value is logged and dropped, never raised."""
    patch = MetadataPatch.model_construct(bpm=object())  # bypasses pydantic coercion
    out = validate_patch(patch, ENRICHER_FEATURES)
    assert out == {}
