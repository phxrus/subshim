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
    # The leading Cyrillic letter of the artist transliterates to 'B'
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


def test_conditional_block_present() -> None:
    template = PathTemplate("{artist}/{if:album}{album}{/if}/{title}")
    metadata = TrackMetadata(
        title="Song",
        artist="Artist",
        album="Album",
    )
    result = template.render(metadata)
    assert str(result) == "Artist/Album/Song"


def test_conditional_block_missing() -> None:
    template = PathTemplate("{artist}/{if:album}{album}/{/if}{title}")
    metadata = TrackMetadata(
        title="Song",
        artist="Artist",
        # album missing
    )
    result = template.render(metadata)
    assert str(result) == "Artist/Song"


def test_conditional_block_with_else() -> None:
    template = PathTemplate("{artist}/{if:album}{album}{else}no-album{/if}/{title}")
    metadata = TrackMetadata(
        title="Song",
        artist="Artist",
        # album missing
    )
    result = template.render(metadata)
    assert str(result) == "Artist/no-album/Song"


def test_conditional_block_with_else_present() -> None:
    template = PathTemplate("{artist}/{if:album}{album}{else}no-album{/if}/{title}")
    metadata = TrackMetadata(
        title="Song",
        artist="Artist",
        album="Album",
    )
    result = template.render(metadata)
    assert str(result) == "Artist/Album/Song"


def test_conditional_block_nested() -> None:
    template = PathTemplate(
        "{artist}/{if:album}{album}/{if:disc}{disc}/{/if}{/if}{title}"
    )
    metadata = TrackMetadata(
        title="Song",
        artist="Artist",
        album="Album",
        disc_number=1,
    )
    result = template.render(metadata)
    assert str(result) == "Artist/Album/1/Song"


def test_conditional_block_nested_missing_outer() -> None:
    template = PathTemplate(
        "{artist}/{if:album}{album}/{if:disc}{disc}/{/if}{/if}{title}"
    )
    metadata = TrackMetadata(
        title="Song",
        artist="Artist",
        # album missing
    )
    result = template.render(metadata)
    assert str(result) == "Artist/Song"


def test_conditional_block_unclosed_fails() -> None:
    try:
        PathTemplate("{artist}/{if:album}{album}{title}")
    except ValueError as e:
        assert "Unclosed" in str(e) or "missing" in str(e).lower()
        return
    raise AssertionError("Expected ValueError for unclosed conditional block")


def test_conditional_block_stray_close_fails() -> None:
    try:
        PathTemplate("{artist}{/if}{title}")
    except ValueError as e:
        assert "Unexpected" in str(e)
        return
    raise AssertionError("Expected ValueError for stray {/if}")


def test_conditional_block_stray_else_fails() -> None:
    try:
        PathTemplate("{artist}{else}{title}")
    except ValueError as e:
        assert "Unexpected" in str(e)
        return
    raise AssertionError("Expected ValueError for stray {else}")


def test_placeholder_total_tracks() -> None:
    template = PathTemplate("{artist}/{album}/{track:02d}/{total_tracks} - {title}")
    metadata = TrackMetadata(
        title="Song",
        artist="Artist",
        album="Album",
        track_number=2,
        total_tracks=12,
    )
    result = template.render(metadata)
    assert str(result) == "Artist/Album/02/12 - Song"


def test_placeholder_total_discs() -> None:
    template = PathTemplate("{disc}/{total_discs} - {title}")
    metadata = TrackMetadata(
        title="Song",
        artist="Artist",
        disc_number=2,
        total_discs=3,
    )
    result = template.render(metadata)
    assert str(result) == "2/3 - Song"


def test_placeholder_album_artist() -> None:
    template = PathTemplate("{album_artist}/{album}/{title}")
    metadata = TrackMetadata(
        title="Song",
        artist="Artist",
        album="Album",
        album_artist="Various Artists",
    )
    result = template.render(metadata)
    assert str(result) == "Various Artists/Album/Song"


def test_placeholder_composer() -> None:
    template = PathTemplate("{composer}/{title}")
    metadata = TrackMetadata(
        title="Song",
        artist="Artist",
        composer="Beethoven",
    )
    result = template.render(metadata)
    assert str(result) == "Beethoven/Song"


def test_placeholder_lyricist() -> None:
    template = PathTemplate("{lyricist}/{title}")
    metadata = TrackMetadata(
        title="Song",
        artist="Artist",
        lyricist="Some Writer",
    )
    result = template.render(metadata)
    assert str(result) == "Some Writer/Song"


def test_placeholder_isrc() -> None:
    template = PathTemplate("{isrc}/{title}")
    metadata = TrackMetadata(
        title="Song",
        artist="Artist",
        isrc="USRC12345678",
    )
    result = template.render(metadata)
    assert str(result) == "USRC12345678/Song"


def test_placeholder_explicit() -> None:
    template = PathTemplate("{explicit}/{title}")
    metadata = TrackMetadata(
        title="Song",
        artist="Artist",
        explicit=True,
    )
    result = template.render(metadata)
    assert str(result) == "1/Song"


def test_placeholder_explicit_false() -> None:
    template = PathTemplate("{explicit}/{title}")
    metadata = TrackMetadata(
        title="Song",
        artist="Artist",
        explicit=False,
    )
    result = template.render(metadata)
    assert str(result) == "Song"


def test_placeholder_bpm() -> None:
    template = PathTemplate("{bpm}/{title}")
    metadata = TrackMetadata(
        title="Song",
        artist="Artist",
        bpm=128,
    )
    result = template.render(metadata)
    assert str(result) == "128/Song"


def test_placeholder_mood() -> None:
    template = PathTemplate("{mood}/{title}")
    metadata = TrackMetadata(
        title="Song",
        artist="Artist",
        mood="happy",
    )
    result = template.render(metadata)
    assert str(result) == "happy/Song"


def test_malformed_template_unbalanced_braces_fails() -> None:
    try:
        PathTemplate("{artist}/{title")
    except ValueError as e:
        assert "Unbalanced" in str(e)
        return
    raise AssertionError("Expected ValueError for unbalanced braces")
