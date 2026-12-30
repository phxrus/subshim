"""Tests for required OpenSubsonic created/changed timestamps."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from subshim.api.models import (
    FALLBACK_DATETIME,
    AlbumDetail,
    AlbumEntry,
    ArtistDetail,
    ArtistEntry,
    PlaylistDetail,
    PlaylistEntry,
    iso_created,
)
from subshim.core.dates import normalize_iso_datetime, playlist_dates


@pytest.mark.parametrize(
    ("value", "year", "expected"),
    [
        ("2024-02-03T04:05:06Z", 1999, "2024-02-03T04:05:06Z"),
        ("2024-02-03T04:05:06+02:00", None, "2024-02-03T02:05:06Z"),
        ("2024-02-03", None, "2024-02-03T00:00:00Z"),
        (datetime(2024, 2, 3, 4, 5, 6, tzinfo=UTC), None, "2024-02-03T04:05:06Z"),
        (date(2024, 2, 3), None, "2024-02-03T00:00:00Z"),
        (None, 1960, "1960-01-01T00:00:00Z"),
        (None, "1960", "1960-01-01T00:00:00Z"),
        (None, 0, FALLBACK_DATETIME),
        (None, -1, FALLBACK_DATETIME),
        (None, 10000, FALLBACK_DATETIME),
        (None, True, FALLBACK_DATETIME),
        (None, "invalid", FALLBACK_DATETIME),
        ("not-a-date", 1975, "1975-01-01T00:00:00Z"),
        ("", 0, FALLBACK_DATETIME),
    ],
)
def test_iso_created_normalizes_and_falls_back(
    value: object, year: object, expected: str
) -> None:
    assert iso_created(value, year) == expected


def test_iso_created_fallback_precedence() -> None:
    assert (
        iso_created(
            None,
            1960,
            downloaded_at="2020-01-01T00:00:00Z",
            added_at="2021-01-01T00:00:00Z",
            changed="2022-01-01T00:00:00Z",
        )
        == "2020-01-01T00:00:00Z"
    )
    assert (
        iso_created(
            None,
            1960,
            added_at="2021-01-01T00:00:00Z",
            changed="2022-01-01T00:00:00Z",
        )
        == "2021-01-01T00:00:00Z"
    )
    assert (
        iso_created(None, 1960, changed="2022-01-01T00:00:00Z")
        == "2022-01-01T00:00:00Z"
    )
    assert iso_created(None, 1960) == "1960-01-01T00:00:00Z"


def test_normalize_iso_datetime_rejects_empty_and_invalid() -> None:
    assert normalize_iso_datetime(None) is None
    assert normalize_iso_datetime("") is None
    assert normalize_iso_datetime("   ") is None
    assert normalize_iso_datetime("not-a-date") is None
    assert normalize_iso_datetime(True) is None
    assert normalize_iso_datetime(12345) is None


def test_playlist_dates_fallbacks() -> None:
    assert playlist_dates("2024-01-01T00:00:00Z", None) == (
        "2024-01-01T00:00:00Z",
        "2024-01-01T00:00:00Z",
    )
    assert playlist_dates(None, "2024-01-02T00:00:00Z") == (
        "2024-01-02T00:00:00Z",
        "2024-01-02T00:00:00Z",
    )
    assert playlist_dates(None, None) == (FALLBACK_DATETIME, FALLBACK_DATETIME)
    assert playlist_dates(None, None, year=1960) == (
        "1960-01-01T00:00:00Z",
        "1960-01-01T00:00:00Z",
    )


def test_album_and_artist_models_always_emit_created() -> None:
    album_entry = AlbumEntry(
        id="mock:album:a1",
        name="Album",
        artist="Artist",
        artistId="mock:artist:r1",
    )
    assert album_entry.created == FALLBACK_DATETIME
    assert album_entry.model_dump(mode="json", exclude_none=True)["created"] == (
        FALLBACK_DATETIME
    )

    album_with_year = AlbumEntry(
        id="mock:album:a2",
        name="Album",
        artist="Artist",
        artistId="mock:artist:r1",
        year=1960,
    )
    assert album_with_year.created == "1960-01-01T00:00:00Z"

    album_detail = AlbumDetail(
        id="mock:album:a3",
        name="Album",
        created="2024-01-01T00:00:00+00:00",
    )
    assert album_detail.created == "2024-01-01T00:00:00Z"

    artist_entry = ArtistEntry(id="mock:artist:r1", name="Artist")
    assert artist_entry.created == FALLBACK_DATETIME

    artist_detail = ArtistDetail(id="mock:artist:r1", name="Artist")
    assert artist_detail.created == FALLBACK_DATETIME


def test_album_created_fallback_precedence_from_mapping() -> None:
    entry = AlbumEntry.model_validate(
        {
            "id": "mock:album:a1",
            "name": "Album",
            "artist": "Artist",
            "artistId": "mock:artist:r1",
            "year": 1960,
            "downloaded_at": "2020-01-01T00:00:00Z",
            "added_at": "2021-01-01T00:00:00Z",
            "changed": "2022-01-01T00:00:00Z",
        }
    )
    assert entry.created == "2020-01-01T00:00:00Z"


def test_playlist_models_always_emit_created_and_changed() -> None:
    entry = PlaylistEntry(id="mock:playlist:p1", name="Mix", owner="owner")
    assert entry.created == FALLBACK_DATETIME
    assert entry.changed == FALLBACK_DATETIME
    dumped = entry.model_dump(mode="json", exclude_none=True)
    assert dumped["created"] == FALLBACK_DATETIME
    assert dumped["changed"] == FALLBACK_DATETIME

    detail = PlaylistDetail(
        id="mock:playlist:p1",
        name="Mix",
        owner="owner",
        created="2024-01-01T00:00:00Z",
    )
    assert detail.created == "2024-01-01T00:00:00Z"
    assert detail.changed == "2024-01-01T00:00:00Z"

    changed_only = PlaylistDetail(
        id="mock:playlist:p1",
        name="Mix",
        owner="owner",
        changed="2024-01-02T00:00:00Z",
    )
    assert changed_only.created == "2024-01-02T00:00:00Z"
    assert changed_only.changed == "2024-01-02T00:00:00Z"
