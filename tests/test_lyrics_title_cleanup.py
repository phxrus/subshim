"""Tests for the LRCLIB title-cleanup fallback search."""

from __future__ import annotations

from typing import Any

import pytest

from subshim.core.models import Track
from subshim.services.lyrics import LyricsService, clean_title
from subshim.services.negative_cache import NegativeTTLCache

LYRICS: dict[str, Any] = {
    "syncedLyrics": "[00:01.00] Hello",
    "plainLyrics": None,
}


class _RecordingFetcher:
    def __init__(self, responses: dict[str, dict[str, Any] | None]) -> None:
        self.responses = responses
        self.titles: list[str] = []

    async def fetch(self, track: Track) -> dict[str, Any] | None:
        self.titles.append(track.title)
        return self.responses.get(track.title)

    async def aclose(self) -> None:
        return None


def _track(title: str, track_id: str = "123") -> Track:
    return Track(
        id=track_id,
        provider="mock",
        title=title,
        artist="Artist",
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Song (Remastered 2011)", "Song"),
        ("Song [Remastered 2011]", "Song"),
        ("Song - Remastered 2011", "Song"),
        ("Song Remastered 2011", "Song"),
        ("Song (Remastered)", "Song"),
        ("Song Remastered", "Song"),
        ("Song (2011 Remaster)", "Song"),
        ("Song - Remastered", "Song"),
        ("Song [Official Audio]", "Song"),
        ("Song (Official Audio)", "Song"),
        ("Song [Official Video]", "Song"),
        ("Song (Official Video)", "Song"),
        ("Song Official Music Video", "Song"),
        ("Song Official Lyric Video", "Song"),
        ("Song Lyric Video", "Song"),
        ("Song - Audio", "Song"),
        ("Song [HD]", "Song"),
        ("Song HD", "Song"),
        ("Song (Official Video) [HD]", "Song"),
        ("  Song (Official Audio)  ", "Song"),
        ("Песня (Remastered 2011)", "Песня"),
        ("Chanson café [Official Video]", "Chanson café"),
        ("Song\u00a0(Official Audio)", "Song"),
    ],
)
def test_clean_title_strips_known_suffixes(raw: str, expected: str) -> None:
    assert clean_title(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Song", "Song"),
        ("Audio", "Audio"),
        ("HD", "HD"),
        ("Remastered", "Remastered"),
        ("Video", "Video"),
        ("[Official Audio]", "[Official Audio]"),
        ("(Official Video)", "(Official Video)"),
        ("Song (Live)", "Song (Live)"),
        ("Song (Acoustic)", "Song (Acoustic)"),
        ("Song - Live", "Song - Live"),
        ("Song feat. Artist", "Song feat. Artist"),
        ("", ""),
    ],
)
def test_clean_title_keeps_meaningful_titles(raw: str, expected: str) -> None:
    assert clean_title(raw) == expected


async def test_exact_hit_does_not_query_fallback() -> None:
    fetcher = _RecordingFetcher(
        {"Song (Official Video)": LYRICS, "Song": {"plainLyrics": "Other"}}
    )
    service = LyricsService(fetcher)

    result = await service.fetch(_track("Song (Official Video)"))

    assert result is not None
    assert result.lines[0].value == "Hello"
    assert fetcher.titles == ["Song (Official Video)"]


@pytest.mark.parametrize(
    "title",
    [
        "Song (Remastered 2011)",
        "Song [Remastered 2011]",
        "Song - Remastered 2011",
        "Song Remastered 2011",
    ],
)
async def test_remastered_title_falls_back_to_cleaned_title(title: str) -> None:
    fetcher = _RecordingFetcher({"Song": LYRICS})
    service = LyricsService(fetcher)

    result = await service.fetch(_track(title))

    assert result is not None
    assert result.lines[0].value == "Hello"
    assert fetcher.titles == [title, "Song"]


@pytest.mark.parametrize(
    "title",
    [
        "Song [Official Audio]",
        "Song (Official Audio)",
        "Song [Official Video]",
        "Song (Official Video)",
        "Song Official Music Video",
        "Song Official Lyric Video",
        "Song Lyric Video",
        "Song Audio",
        "Song HD",
    ],
)
async def test_official_marker_title_falls_back_to_cleaned_title(title: str) -> None:
    fetcher = _RecordingFetcher({"Song": LYRICS})
    service = LyricsService(fetcher)

    result = await service.fetch(_track(title))

    assert result is not None
    assert fetcher.titles == [title, "Song"]


@pytest.mark.parametrize(
    "title",
    ["Song", "Song (Live)", "[Official Audio]", "   "],
)
async def test_already_clean_title_is_not_queried_twice(title: str) -> None:
    fetcher = _RecordingFetcher({})
    service = LyricsService(fetcher)

    assert await service.fetch(_track(title)) is None
    assert fetcher.titles == [title]


async def test_empty_exact_payload_falls_back_to_cleaned_title() -> None:
    fetcher = _RecordingFetcher(
        {
            "Song (Official Audio)": {"plainLyrics": "  ", "syncedLyrics": None},
            "Song": LYRICS,
        }
    )
    service = LyricsService(fetcher)

    result = await service.fetch(_track("Song (Official Audio)"))

    assert result is not None
    assert fetcher.titles == ["Song (Official Audio)", "Song"]


async def test_unicode_and_whitespace_title_falls_back() -> None:
    fetcher = _RecordingFetcher({"Песня": LYRICS})
    service = LyricsService(fetcher)

    result = await service.fetch(_track("  Песня\u00a0(Remastered 2011)  "))

    assert result is not None
    assert fetcher.titles == ["  Песня\u00a0(Remastered 2011)  ", "Песня"]


async def test_fallback_hit_does_not_record_negative_cache() -> None:
    cache = NegativeTTLCache(ttl_seconds=300.0, clock=lambda: 0.0)
    fetcher = _RecordingFetcher({"Song": LYRICS})
    service = LyricsService(fetcher, miss_cache=cache)
    track = _track("Song [Official Audio]", track_id="fallback-hit")

    assert await service.fetch(track) is not None

    assert cache.get("get_lyrics:mock:fallback-hit") is False
    assert len(cache) == 0


async def test_double_miss_records_negative_cache_once() -> None:
    cache = NegativeTTLCache(ttl_seconds=300.0, clock=lambda: 0.0)
    fetcher = _RecordingFetcher({})
    service = LyricsService(fetcher, miss_cache=cache)
    track = _track("Song (Remastered 2011)", track_id="double-miss")

    assert await service.fetch(track) is None
    assert fetcher.titles == ["Song (Remastered 2011)", "Song"]
    assert cache.get("get_lyrics:mock:double-miss") is True

    assert await service.fetch(track) is None
    assert fetcher.titles == ["Song (Remastered 2011)", "Song"]


async def test_fallback_error_is_not_cached() -> None:
    class _ErrorFetcher:
        async def fetch(self, track: Track) -> dict[str, Any] | None:
            if track.title == "Song":
                raise RuntimeError("boom")
            return None

        async def aclose(self) -> None:
            return None

    cache = NegativeTTLCache(ttl_seconds=300.0, clock=lambda: 0.0)
    service = LyricsService(_ErrorFetcher(), miss_cache=cache)
    track = _track("Song (Official Audio)", track_id="fallback-error")

    with pytest.raises(RuntimeError):
        await service.fetch(track)

    assert cache.get("get_lyrics:mock:fallback-error") is False
    assert len(cache) == 0
