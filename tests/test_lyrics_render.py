from __future__ import annotations

import pytest

from subshim.services.lyrics import (
    LyricsResult,
    ParsedLine,
    escape_au_tag,
    lyrics_plain_text,
    render_lrc,
)


def _result(artist: str | None = None, synced: bool = True) -> LyricsResult:
    return LyricsResult(
        synced=synced,
        lines=[ParsedLine(value="Chorus", start=12500)],
        artist=artist,
        artist_provided=artist is not None,
    )


def test_escape_au_tag_strips_bracket_and_control_chars() -> None:
    assert escape_au_tag("Te]st") == "Test"
    assert escape_au_tag("Te\r\nst") == "Test"
    assert escape_au_tag("Te\x00\x01st") == "Test"


def test_render_lrc_synced_with_artist_is_byte_identical() -> None:
    result = LyricsResult(
        synced=True,
        lines=[ParsedLine("Chorus", 12500), ParsedLine("End", 65670)],
        artist="Test Artist",
        artist_provided=True,
    )
    assert render_lrc(result) == (
        "[au:Test Artist]\n[00:12.50] Chorus\n[01:05.67] End\n"
    )


def test_render_lrc_omits_au_tag_when_artist_missing_or_empty() -> None:
    assert render_lrc(_result(artist=None)) == "[00:12.50] Chorus\n"
    assert render_lrc(_result(artist="")) == "[00:12.50] Chorus\n"


def test_render_lrc_plain_with_artist_keeps_plain_lines() -> None:
    lines = [ParsedLine("First line"), ParsedLine("Second line")]
    result = LyricsResult(
        synced=False,
        lines=lines,
        artist="Te]st\nArtist",
        artist_provided=True,
    )
    assert render_lrc(result) == "[au:TestArtist]\nFirst line\nSecond line\n"
    assert render_lrc(LyricsResult(synced=False, lines=lines)) == (
        "First line\nSecond line\n"
    )


@pytest.mark.parametrize("synced", [True, False])
def test_lyrics_plain_text_joins_lines(synced: bool) -> None:
    result = LyricsResult(
        synced=synced,
        lines=[ParsedLine("Chorus", 12500), ParsedLine("End", 65670)],
    )
    assert lyrics_plain_text(result) == "Chorus\nEnd"
    assert lyrics_plain_text(LyricsResult(synced=synced, lines=[])) is None
