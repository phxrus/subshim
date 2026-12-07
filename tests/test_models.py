"""Tests for core models."""

from __future__ import annotations

from subshim.core.models import Album, Artist, Quality, Track, TrackMetadata


def test_track_creation() -> None:
    track = Track(
        id="yandex:123",
        provider="yandex",
        title="Test Track",
        artist="Test Artist",
    )
    assert track.id == "yandex:123"
    assert track.provider == "yandex"
    assert track.title == "Test Track"
    assert track.artist == "Test Artist"


def test_track_with_all_fields() -> None:
    track = Track(
        id="yandex:123",
        provider="yandex",
        title="Test Track",
        artist="Test Artist",
        album="Test Album",
        album_artist="Album Artist",
        duration_seconds=180,
        track_number=1,
        disc_number=1,
        year=2020,
        genre="Electronic",
        artist_genres=["electronic", "ambient"],
        isrc="ABC123456789",
        explicit=False,
        cover_url="https://example.com/cover.jpg",
        bitrate=320000,
        codec="mp3",
        downloaded_quality=Quality.HIGH,
    )
    assert track.album == "Test Album"
    assert track.duration_seconds == 180
    assert track.track_number == 1
    assert track.downloaded_quality == Quality.HIGH


def test_album_creation() -> None:
    album = Album(
        id="yandex:album:456",
        provider="yandex",
        title="Test Album",
        artist="Test Artist",
        year=2020,
        genre="Electronic",
        track_count=10,
        duration_seconds=1800,
    )
    assert album.title == "Test Album"
    assert album.track_count == 10


def test_artist_creation() -> None:
    artist = Artist(
        id="yandex:artist:789",
        provider="yandex",
        name="Test Artist",
        genres=["electronic", "ambient"],
        album_count=5,
        track_count=50,
    )
    assert artist.name == "Test Artist"
    assert artist.album_count == 5


def test_track_metadata() -> None:
    metadata = TrackMetadata(
        title="Test",
        artist="Artist",
        album="Album",
        track_number=1,
        year=2020,
    )
    assert metadata.title == "Test"
    assert metadata.track_number == 1
