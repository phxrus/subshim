"""Tests for PathTemplate engine."""

from __future__ import annotations

from subshim.core.models import TrackMetadata
from subshim.core.path_template import PathTemplate, render_path


def test_basic_render() -> None:
    template = PathTemplate("{artist}/{album}/{track:02d} - {title}")
    metadata = TrackMetadata(
        title="Song Title",
        artist="Artist Name",
        album="Album Name",
        track_number=3,
    )
    result = template.render(metadata)
    assert str(result) == "Artist Name/Album Name/03 - Song Title"


def test_render_with_missing_fields() -> None:
    template = PathTemplate("{artist}/{album}/{track:02d} - {title}")
    metadata = TrackMetadata(
        title="Song Title",
        artist="Artist Name",
        # album is missing
        track_number=3,
    )
    result = template.render(metadata)
    # album segment should be skipped
    assert str(result) == "Artist Name/03 - Song Title"


def test_artist_letter() -> None:
    template = PathTemplate("{artistLetter}/{artist}/{title}")
    metadata = TrackMetadata(
        title="Song",
        artist="Борис Гребенщиков",
    )
    result = template.render(metadata)
    # Cyrillic 'Б' transliterates to 'B'
    assert str(result).startswith("B/Борис Гребенщиков/")


def test_sanitization() -> None:
    template = PathTemplate("{artist}/{title}")
    metadata = TrackMetadata(
        title='Song <with> "bad" chars',
        artist="Artist:Name",
    )
    result = template.render(metadata)
    # Invalid chars should be removed
    assert "<" not in str(result)
    assert ">" not in str(result)
    assert '"' not in str(result)
    assert ":" not in str(result)


def test_unicode_handling() -> None:
    template = PathTemplate("{artist}/{title}")
    metadata = TrackMetadata(
        title="Привет мир",
        artist="Исполнитель",
    )
    result = template.render(metadata)
    assert "Привет мир" in str(result)
    assert "Исполнитель" in str(result)


def test_max_length() -> None:
    template = PathTemplate("{title}")
    metadata = TrackMetadata(
        title="A" * 300,  # Very long title
        artist="Artist",
    )
    result = template.render(metadata)
    # Should be truncated to <= 255 bytes
    assert len(str(result).encode("utf-8")) <= 255


def test_windows_reserved_names() -> None:
    template = PathTemplate("{title}")
    metadata = TrackMetadata(
        title="CON",  # Windows reserved name
        artist="Artist",
    )
    result = template.render(metadata)
    assert str(result) == "_CON_"


def test_date_placeholder() -> None:
    template = PathTemplate("{date:yyyy-MM}/{artist}/{title}")
    metadata = TrackMetadata(
        title="Song",
        artist="Artist",
    )
    result = template.render(metadata)
    # Should contain current year-month
    from datetime import datetime

    expected_prefix = datetime.now().strftime("%Y-%m")
    assert str(result).startswith(expected_prefix)


def test_render_path_helper() -> None:
    metadata = TrackMetadata(
        title="Song",
        artist="Artist",
        album="Album",
        track_number=1,
    )
    result = render_path("{artist}/{album}/{track:02d} - {title}", metadata)
    assert str(result) == "Artist/Album/01 - Song"
