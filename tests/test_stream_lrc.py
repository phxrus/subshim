"""Tests for LRC rendering and [au:] tag escaping in stream.py."""

from __future__ import annotations

from subshim.services.lyrics import LyricsResult, ParsedLine
from subshim.services.stream import _escape_au_tag, _render_lrc


def _result(artist: str | None = None, synced: bool = True) -> LyricsResult:
    return LyricsResult(
        synced=synced,
        lines=[ParsedLine(value="Chorus", start=12500)],
        artist=artist,
        artist_provided=artist is not None,
    )


def test_escape_au_tag_strips_closing_bracket() -> None:
    assert _escape_au_tag("Te]st") == "Test"


def test_escape_au_tag_strips_newline_and_carriage_return() -> None:
    assert _escape_au_tag("Te\r\nst") == "Test"


def test_escape_au_tag_strips_control_characters() -> None:
    assert _escape_au_tag("Te\x00\x01st") == "Test"


def test_render_lrc_omits_au_tag_when_artist_missing() -> None:
    result = _result(artist=None)
    output = _render_lrc(result)
    assert "[au:" not in output


def test_render_lrc_omits_au_tag_when_artist_empty() -> None:
    result = _result(artist="")
    output = _render_lrc(result)
    assert "[au:" not in output


def test_render_lrc_artist_with_bracket_and_newline_is_single_line() -> None:
    result = _result(artist="Te]st\nArtist")
    output = _render_lrc(result)
    lines = output.splitlines()
    assert len(lines) == 2  # one [au:] tag + one synced line
    assert lines[0] == "[au:TestArtist]"
    assert "\n" not in lines[0]
    assert "\r" not in lines[0]


def test_render_lrc_includes_au_tag_for_normal_artist() -> None:
    result = _result(artist="Test Artist")
    output = _render_lrc(result)
    assert output.startswith("[au:Test Artist]")
    assert "[00:12.50] Chorus" in output
