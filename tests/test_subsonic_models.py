"""Tests for Subsonic model conversion."""

from __future__ import annotations

from subshim.providers.subsonic.models import to_artist, to_track


def test_to_track_carries_external_album_artist_ids() -> None:
    """to_track keeps albumId/artistId from the Subsonic payload (item 58)."""
    track = to_track(
        {
            "id": "song-1",
            "title": "Track",
            "artist": "Artist",
            "album": "Album",
            "albumId": "album-42",
            "artistId": "artist-7",
            "duration": 180,
        },
        "upstream",
    )
    assert track.album_id == "album-42"
    assert track.artist_id == "artist-7"


def test_to_track_without_external_ids_is_none() -> None:
    track = to_track({"id": "song-2", "title": "Track", "artist": "Artist"}, "upstream")
    assert track.album_id is None
    assert track.artist_id is None


def test_to_artist_carries_albums_from_get_artist() -> None:
    artist = to_artist(
        {
            "id": "ar-1",
            "name": "Artist",
            "album": [
                {"id": "al-1", "name": "Album", "songCount": 3},
                {"id": "al-2", "name": "Other", "songCount": 2},
            ],
        },
        "upstream",
    )
    assert artist.album_count == 2
    assert artist.track_count == 5
    assert [album.id for album in artist.albums] == [
        "upstream:al-1",
        "upstream:al-2",
    ]


def test_to_artist_ignores_non_list_album_field() -> None:
    artist = to_artist(
        {"id": "ar-1", "name": "Artist", "album": {"id": "al-1"}},
        "upstream",
    )
    assert artist.album_count == 0
    assert artist.albums == []
