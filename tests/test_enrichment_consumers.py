"""Tests for enrichment consumers (ADR-0025 item 185).

Covers the shared schema reader and the additive Subsonic song fields.
"""

from __future__ import annotations

from typing import Any

import pytest

from subshim.api.models import SongResponse, child_entry_from_track
from subshim.core.enrichment_consumer import read_enrichment_values
from subshim.core.models import Track


def _enrichment(fields: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "enrichment": {
            "version": 1,
            "fields": fields,
            "sources": {
                "musicbrainz_trackid": {"enricher": "musicbrainz"},
            },
        }
    }
    payload["enrichment"].update(overrides)
    return payload


def _track(**kwargs: Any) -> Track:
    values: dict[str, Any] = {
        "id": "test:1",
        "provider": "test",
        "title": "Track",
        "artist": "Artist",
    }
    values.update(kwargs)
    return Track(**values)


def test_schema_reader_validates_wrapper_and_fields() -> None:
    values = read_enrichment_values(
        _enrichment(
            {
                "musicbrainz_trackid": " mb-track ",
                "musicbrainz_albumid": "mb-album",
                "isrc": "USMB12345678",
                "year": 2024,
                "artist_genres": ["Rock", 1, " Alternative ", ""],
            }
        )
    )
    assert values.musicbrainz_trackid == "mb-track"
    assert values.musicbrainz_albumid == "mb-album"
    assert values.isrc == "USMB12345678"
    assert values.year == 2024
    assert values.artist_genres == ("Rock", "Alternative")


@pytest.mark.parametrize(
    "extra",
    [
        None,
        [],
        {},
        {"enrichment": []},
        {"enrichment": {"version": 2, "fields": {}, "sources": {}}},
        {"enrichment": {"version": 1.0, "fields": {}, "sources": {}}},
        {"enrichment": {"version": True, "fields": {}, "sources": {}}},
        {"enrichment": {"version": 1, "fields": [], "sources": {}}},
        {"enrichment": {"version": 1, "fields": {}, "sources": []}},
        {"enrichment": {"version": 1, "fields": {}, "sources": {"isrc": []}}},
    ],
)
def test_schema_reader_rejects_invalid_wrappers(extra: Any) -> None:
    values = read_enrichment_values(extra)
    assert not values.has_tag_values
    assert not values.has_subsonic_values


def test_child_entry_exposes_signed_off_enrichment_fields() -> None:
    track = _track(
        extra=_enrichment(
            {
                "musicbrainz_trackid": "mb-track",
                "isrc": "USMB12345678",
                "artist_genres": ["Rock", "Alternative"],
                "genre": "Not Exposed",
                "year": 2024,
            }
        )
    )
    entry = child_entry_from_track(track)
    assert entry.musicBrainzId == "mb-track"
    assert entry.isrc == "USMB12345678"
    assert entry.genres == ["Rock", "Alternative"]
    assert entry.genre is None
    assert entry.year is None

    payload = SongResponse(song=entry).xml_content()["song"]
    assert payload["musicBrainzId"] == "mb-track"
    assert payload["isrc"] == "USMB12345678"
    assert payload["genres"] == ["Rock", "Alternative"]
    assert "genre" not in payload
    assert "year" not in payload


def test_child_entry_unenriched_response_unchanged() -> None:
    entry = child_entry_from_track(_track())
    payload = entry.model_dump(mode="json", by_alias=True, exclude_none=True)
    assert "musicBrainzId" not in payload
    assert "isrc" not in payload
    assert "genres" not in payload


@pytest.mark.parametrize(
    "extra",
    [
        {"enrichment": {"version": 2, "fields": {"isrc": "BAD"}, "sources": {}}},
        {"enrichment": {"version": 1, "fields": [], "sources": {}}},
        {"enrichment": {"version": 1, "fields": {}, "sources": {"isrc": "bad"}}},
    ],
)
def test_child_entry_malformed_enrichment_isolated(extra: dict[str, Any]) -> None:
    entry = child_entry_from_track(_track(extra=extra))
    payload = entry.model_dump(mode="json", by_alias=True, exclude_none=True)
    assert "musicBrainzId" not in payload
    assert "isrc" not in payload
    assert "genres" not in payload


def test_child_entry_explicit_fields_take_precedence() -> None:
    track = _track(
        musicbrainz_trackid="provider-track",
        isrc="PROVIDERISRC",
        artist_genres=["Provider Genre"],
        extra=_enrichment(
            {
                "musicbrainz_trackid": "enriched-track",
                "isrc": "ENRICHEDISRC",
                "artist_genres": ["Enriched Genre"],
            }
        ),
    )
    entry = child_entry_from_track(track)
    assert entry.musicBrainzId == "provider-track"
    assert entry.isrc == "PROVIDERISRC"
    assert entry.genres == ["Provider Genre"]


def test_child_entry_ignores_non_signed_off_enrichment() -> None:
    entry = child_entry_from_track(
        _track(
            extra=_enrichment(
                {
                    "genre": "Enriched Genre",
                    "year": 2024,
                    "mood": "energetic",
                }
            )
        )
    )
    payload = entry.model_dump(mode="json", by_alias=True, exclude_none=True)
    assert "musicBrainzId" not in payload
    assert "isrc" not in payload
    assert "genres" not in payload
    assert "genre" not in payload
    assert "year" not in payload
