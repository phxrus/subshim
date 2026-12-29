"""Tests for Subsonic model conversion."""

from __future__ import annotations

from subshim.providers.subsonic.models import (
    to_album,
    to_artist,
    to_playlist,
    to_track,
)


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


def test_to_artist_carries_list_metadata_fields() -> None:
    """OpenSubsonic ArtistID3 fields map from a list payload (item 50)."""
    artist = to_artist(
        {
            "id": "ar-1",
            "name": "The Artist",
            "coverArt": "ar-1",
            "albumCount": 4,
            "roles": ["albumartist", "artist", "maincredit"],
            "sortName": "Artist, The",
            "musicBrainzId": "mbid-1",
            "artistImageUrl": "https://img.example/ar-1.jpg",
        },
        "upstream",
    )
    assert artist.cover_url == "upstream:ar-1"
    assert artist.album_count == 4
    assert artist.roles == ["albumartist", "artist", "maincredit"]
    assert artist.sort_name == "Artist, The"
    assert artist.musicbrainz_id == "mbid-1"
    assert artist.artist_image_url == "https://img.example/ar-1.jpg"


def test_to_artist_absent_list_metadata_is_none() -> None:
    """A legacy upstream artist without optional fields maps to empty values."""
    artist = to_artist({"id": "ar-2", "name": "Legacy"}, "upstream")
    assert artist.cover_url is None
    assert artist.album_count == 0
    assert artist.roles is None
    assert artist.sort_name is None
    assert artist.musicbrainz_id is None
    assert artist.artist_image_url is None


def test_models_prefix_raw_cover_art_ids() -> None:
    track = to_track({"id": "t1", "coverArt": "mf-1_hash"}, "upstream")
    album = to_album({"id": "a1", "coverArt": "al-1"}, "upstream")
    artist = to_artist({"id": "r1", "coverArt": "ar-1"}, "upstream")
    playlist = to_playlist({"id": "p1", "coverArt": "pl-1"}, "upstream")
    assert [track.cover_url, album.cover_url, artist.cover_url, playlist.cover_url] == [
        "upstream:mf-1_hash",
        "upstream:al-1",
        "upstream:ar-1",
        "upstream:pl-1",
    ]


def test_models_do_not_double_prefix_cover_art_ids() -> None:
    assert (
        to_track({"id": "t1", "coverArt": "upstream:mf-1"}, "upstream").cover_url
        == "upstream:mf-1"
    )
    assert to_album({"id": "a1", "coverArt": ""}, "upstream").cover_url is None
    assert to_artist({"id": "r1"}, "upstream").cover_url is None
    assert to_playlist({"id": "p1"}, "upstream").cover_url is None
