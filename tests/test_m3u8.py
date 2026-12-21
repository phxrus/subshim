"""Tests for the extended-M3U8 adapter."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest

from subshim.adapters.m3u8 import (
    parse_m3u8,
    path_line,
    render_m3u8,
    write_m3u8_atomic,
)


@dataclass(frozen=True)
class Entry:
    """Minimal M3U8 entry for adapter tests."""

    artist: str = "Artist"
    title: str = "Title"
    duration_seconds: int | None = 120
    local_path: Path | None = Path("Artist/Album/01 - Track.flac")


def _entry(
    *,
    artist: str = "Artist",
    title: str = "Title",
    duration_seconds: int | None = 120,
    local_path: Path | None = Path("Artist/Album/01 - Track.flac"),
) -> Entry:
    return Entry(
        artist=artist,
        title=title,
        duration_seconds=duration_seconds,
        local_path=local_path,
    )


def test_render_parse_round_trip() -> None:
    entries = [
        _entry(local_path=Path("Artist/Album/01 - Track.flac")),
        _entry(
            artist="Other",
            title="Song",
            duration_seconds=200,
            local_path=Path("Other/02.mp3"),
        ),
    ]

    text = render_m3u8(entries)

    assert text.startswith("#EXTM3U\n")
    assert text.endswith("\n")
    assert parse_m3u8(text) == [
        "Artist/Album/01 - Track.flac",
        "Other/02.mp3",
    ]
    assert render_m3u8(entries) == text


def test_extinf_format_and_missing_duration() -> None:
    entries = [
        _entry(artist="Artist", title="Title", duration_seconds=185),
        _entry(
            artist="Other",
            title="Song",
            duration_seconds=None,
            local_path=Path("Other/02.mp3"),
        ),
    ]

    assert render_m3u8(entries) == (
        "#EXTM3U\n"
        "#EXTINF:185,Artist - Title\n"
        "Artist/Album/01 - Track.flac\n"
        "#EXTINF:-1,Other - Song\n"
        "Other/02.mp3\n"
    )


def test_newlines_in_artist_and_title_are_sanitized() -> None:
    entries = [
        _entry(artist="Artist\nLine", title="Title\r\nTwo", duration_seconds=10),
    ]

    text = render_m3u8(entries)

    lines = text.splitlines()
    assert lines[1] == "#EXTINF:10,Artist Line - Title Two"
    assert len(lines) == 3
    assert parse_m3u8(text) == ["Artist/Album/01 - Track.flac"]


def test_missing_local_path_is_not_rendered() -> None:
    entries = [
        _entry(local_path=None),
        _entry(local_path=Path("a.flac")),
    ]

    text = render_m3u8(entries)

    assert text == "#EXTM3U\n#EXTINF:120,Artist - Title\na.flac\n"
    assert parse_m3u8(text) == ["a.flac"]


def test_empty_entries_render_header_only() -> None:
    assert render_m3u8([]) == "#EXTM3U\n"
    assert parse_m3u8("#EXTM3U\n") == []


def test_posix_and_windows_relative_path_computation(tmp_path: Path) -> None:
    # POSIX-style absolute paths.
    assert (
        path_line(Path("/music/Artist/track.flac"), Path("/music/playlists"))
        == "../Artist/track.flac"
    )
    assert path_line(Path("/music/playlists"), Path("/music/playlists")) == "."

    # Windows-style absolute paths with a drive letter and backslashes.
    assert (
        path_line(
            Path(r"C:\music\Artist\track.flac"),
            Path(r"C:\music\playlists"),
        )
        == "../Artist/track.flac"
    )
    # Mixed separators and same-drive case-insensitivity.
    assert (
        path_line(
            Path("C:/music/Artist/track.flac"),
            Path("c:/music/playlists"),
        )
        == "../Artist/track.flac"
    )
    # UNC paths.
    assert (
        path_line(
            Path(r"\\server\share\music\Artist\track.flac"),
            Path(r"\\server\share\music\playlists"),
        )
        == "../Artist/track.flac"
    )
    # Windows root-relative paths (what Path("/music/...") becomes on Windows).
    assert (
        path_line(
            Path(r"\music\Artist\track.flac"),
            Path(r"\music\playlists"),
        )
        == "../Artist/track.flac"
    )
    # Different Windows drives cannot be related: name only.
    assert (
        path_line(
            Path(r"C:\music\Artist\track.flac"),
            Path(r"D:\music\playlists"),
        )
        == "track.flac"
    )
    # Mixed styles cannot be related: name only.
    assert (
        path_line(Path("/music/Artist/track.flac"), Path(r"C:\music\playlists"))
        == "track.flac"
    )
    assert (
        path_line(Path(r"C:\music\Artist\track.flac"), Path("/music/playlists"))
        == "track.flac"
    )

    # The real tmp_path root is absolute on both platforms.
    downloads = tmp_path / "downloads"
    track = downloads / "Artist" / "Album" / "track.flac"
    out_dir = tmp_path / "playlists"
    assert path_line(track, out_dir) == "../downloads/Artist/Album/track.flac"
    assert parse_m3u8(render_m3u8([_entry(local_path=track)], out_dir)) == [
        "../downloads/Artist/Album/track.flac"
    ]


def test_relative_base_dir_is_cwd_independent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Relative base_dir never depends on the process working directory.

    A relative ``base_dir`` is used as-is and never resolved against
    ``Path.cwd()`` (the host-dependent behaviour removed for #277). Both
    POSIX-style and Windows-style absolute local paths fall back to the file
    name when relative computation is impossible, and that output is identical
    regardless of cwd.
    """
    posix_local = Path("/music/Artist/track.flac")
    windows_local = Path(r"C:\music\Artist\track.flac")

    dir_a = tmp_path / "a"
    dir_b = tmp_path / "deep" / "b"
    for directory in (dir_a, dir_b):
        directory.mkdir(parents=True, exist_ok=True)

    base_dirs = [Path("playlists"), Path("nested/relative"), Path(".")]
    locals_ = [posix_local, windows_local]
    expected_name = "track.flac"
    for base_dir in base_dirs:
        for local in locals_:
            monkeypatch.chdir(dir_a)
            first = path_line(local, base_dir)
            monkeypatch.chdir(dir_b)
            second = path_line(local, base_dir)
            assert first == second == expected_name


def test_absolute_path_without_base_dir_falls_back_to_name() -> None:
    assert path_line(Path("/music/Artist/track.flac")) == "track.flac"
    assert path_line(Path("/music/Artist/track.flac"), None) == "track.flac"
    assert path_line(Path(r"C:\music\Artist\track.flac")) == "track.flac"
    assert path_line(Path(r"\music\Artist\track.flac")) == "track.flac"
    assert path_line(Path(r"\\server\share\music\track.flac")) == "track.flac"
    assert path_line(Path("relative/track.flac")) == "relative/track.flac"
    assert path_line(Path(r"relative\track.flac")) == "relative/track.flac"


def test_parse_skips_directives_blank_lines_and_bom() -> None:
    text = (
        "\ufeff#EXTM3U\n"
        "\n"
        "# comment\n"
        "#EXTINF:120,Artist - Title\n"
        "first.flac\n"
        "\n"
        "#EXTINF:-1,X - Y\n"
        "second.mp3\n"
    )

    assert parse_m3u8(text) == ["first.flac", "second.mp3"]


def test_write_m3u8_atomic_creates_parents_and_replaces(tmp_path: Path) -> None:
    output = tmp_path / "nested" / "playlists" / "mix.m3u8"

    write_m3u8_atomic(output, "#EXTM3U\none.flac\n")

    assert output.read_text(encoding="utf-8") == "#EXTM3U\none.flac\n"
    assert [entry.name for entry in output.parent.iterdir()] == ["mix.m3u8"]

    write_m3u8_atomic(output, "#EXTM3U\ntwo.flac\n")

    assert output.read_text(encoding="utf-8") == "#EXTM3U\ntwo.flac\n"
    assert [entry.name for entry in output.parent.iterdir()] == ["mix.m3u8"]
