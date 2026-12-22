"""Dedupe of tracks after a search fan-out (ADR 0007 §4, item 53)."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from test_search_fanout import FakeProvider, _registry

from subshim.core.models import Track
from subshim.core.provider import ProviderRegistry
from subshim.services.dedupe import dedupe_tracks
from subshim.services.library import LibraryService
from subshim.storage.sqlite import SQLiteTrackIndex


def _track(
    provider_id: str,
    *,
    title: str = "Song",
    artist: str = "Artist",
    album: str | None = "Album",
    duration: int | None = 200,
    isrc: str | None = None,
) -> Track:
    return Track(
        id=f"{provider_id}:1",
        provider=provider_id,
        title=title,
        artist=artist,
        album=album,
        duration_seconds=duration,
        isrc=isrc,
    )


def test_isrc_match_collapses_despite_metadata() -> None:
    high = _track("high", title="Different", isrc="USABC1234567")
    low = _track("low", title="Other", duration=None, isrc="USABC1234567")

    assert [t.id for t in dedupe_tracks([high, low])] == ["high:1"]


def test_isrc_conflict_keeps_both() -> None:
    high = _track("high", isrc="USABC1234567")
    low = _track("low", isrc="USABC7654321")

    assert [t.id for t in dedupe_tracks([high, low])] == ["high:1", "low:1"]


def test_metadata_match_within_two_seconds() -> None:
    # Same bucket: 200//2*2 == 201//2*2 == 200.
    high = _track("high", duration=200)
    low = _track("low", duration=201)

    assert [t.id for t in dedupe_tracks([high, low])] == ["high:1"]


def test_metadata_three_seconds_apart_is_distinct() -> None:
    high = _track("high", duration=200)
    low = _track("low", duration=203)

    assert [t.id for t in dedupe_tracks([high, low])] == ["high:1", "low:1"]


def test_case_and_whitespace_are_ignored() -> None:
    high = _track("high", title="  Song  ", artist="ARTIST", album="Album")
    low = _track("low", title="song", artist=" artist ", album="ALBUM ")

    assert [t.id for t in dedupe_tracks([high, low])] == ["high:1"]


def test_missing_album_on_one_side_matches_on_title_artist_duration() -> None:
    # album=None vs album="Album" normalize to different keys → distinct.
    high = _track("high", album="Album")
    low = _track("low", album=None)

    assert [t.id for t in dedupe_tracks([high, low])] == ["high:1", "low:1"]


def test_missing_album_and_different_other_album_is_distinct() -> None:
    high = _track("high", album="Album A")
    low = _track("low", album="Album B")

    assert [t.id for t in dedupe_tracks([high, low])] == ["high:1", "low:1"]


def test_missing_duration_on_both_sides_is_not_a_match() -> None:
    # By design: without a duration, identical metadata is not enough to merge.
    high = _track("high", duration=None)
    low = _track("low", duration=None)

    assert [t.id for t in dedupe_tracks([high, low])] == ["high:1", "low:1"]


def test_missing_duration_on_one_side_is_not_a_match() -> None:
    high = _track("high", duration=200)
    low = _track("low", duration=None)

    assert [t.id for t in dedupe_tracks([high, low])] == ["high:1", "low:1"]


def test_isrc_bridge_does_not_merge_conflicting_isrcs() -> None:
    # B has no ISRC and matches both A and C on metadata; the distinct ISRCs
    # of A and C must still veto a common group.
    a = _track("a", isrc="USABC1234567")
    bridge = _track("bridge", isrc=None)
    c = _track("c", isrc="USABC7654321")

    assert [t.id for t in dedupe_tracks([a, bridge, c])] == ["a:1", "c:1"]


def test_isrc_vetoes_conflicting_bridge_group_formed_first() -> None:
    # The bridge joins the Y group before X arrives, so the ISRC of the group
    # was never written to its root by a union: the veto must still fire.
    x = _track("x", isrc="USABC1234567")
    bridge = _track("bridge", isrc=None)
    y = _track("y", isrc="USABC7654321")

    assert [t.id for t in dedupe_tracks([x, bridge, y])] == ["x:1", "y:1"]


def test_isrc_bridge_merges_tracks_with_equal_isrc() -> None:
    a = _track("a", isrc="USABC1234567")
    bridge = _track("bridge", isrc=None)
    c = _track("c", isrc="USABC1234567")

    assert [t.id for t in dedupe_tracks([a, bridge, c])] == ["a:1"]


def test_transitive_chain_in_same_bucket_keeps_first_member() -> None:
    # Both durations fall in bucket 200 (200//2*2 == 201//2*2 == 200).
    first = _track("first", duration=200)
    middle = _track("middle", duration=201)

    assert [t.id for t in dedupe_tracks([first, middle])] == ["first:1"]


def test_bucket_boundary_splits_adjacent_chain() -> None:
    # Bucket width is 2 s: 204 and 206 fall in different buckets (204 vs 206),
    # so even though they're within tolerance they're treated as distinct.
    x_dup = _track("x_dup", duration=204)
    bridge = _track("bridge", duration=206)
    y = _track("y", duration=208)

    assert [t.id for t in dedupe_tracks([x_dup, bridge, y])] == [
        "x_dup:1",
        "bridge:1",
        "y:1",
    ]


@pytest.fixture
async def library() -> AsyncIterator[LibraryService]:
    storage = SQLiteTrackIndex(":memory:")
    await storage.initialize()
    yield LibraryService(ProviderRegistry(), storage)
    await storage.close()


async def test_search_dedupes_and_keeps_priority_id(library: LibraryService) -> None:
    library._registry = _registry(
        (FakeProvider("high", tracks=[_track("high")]), True, None),
        (FakeProvider("low", tracks=[_track("low")]), True, None),
    )

    tracks = await library.search("q")

    assert [t.id for t in tracks] == ["high:1"]


async def test_search_all_dedupes_tracks_only(library: LibraryService) -> None:
    library._registry = _registry(
        (FakeProvider("high", tracks=[_track("high")]), True, None),
        (FakeProvider("low", tracks=[_track("low")]), True, None),
    )

    result = await library.search_all("q")

    assert [t.id for t in result.tracks] == ["high:1"]
    assert [a.id for a in result.artists] == ["high:artist", "low:artist"]
    assert [a.id for a in result.albums] == ["high:album", "low:album"]


async def test_search_single_provider_is_noop(library: LibraryService) -> None:
    # A single search-target provider keeps its own order; dedupe is skipped.
    library._registry = _registry(
        (
            FakeProvider(
                "only",
                tracks=[
                    _track("only", title="Song A", duration=200),
                    _track("only", title="Song A", duration=200),
                    _track("only", title="Song B", duration=300),
                ],
            ),
            True,
            None,
        )
    )

    tracks = await library.search("q")

    assert [t.id for t in tracks] == ["only:1", "only:1", "only:1"]


async def test_search_offset_stable_page_length(library: LibraryService) -> None:
    # Multiple tracks share title/artist/album with durations within +/-2 s,
    # so per-page dedupe can drop rows between pages → variable page size.
    library._registry = _registry(
        (
            FakeProvider(
                "p",
                tracks=[
                    _track("p", title="Same", duration=200),
                    _track("p", title="Same", duration=201),
                    _track("p", title="Same", duration=202),
                    _track("p", title="Same", duration=203),
                ],
            ),
            True,
            None,
        )
    )

    page1 = await library.search_all("q", limit=2)
    page2 = await library.search_all("q", song_offset=2, limit=2)

    assert len(page1.tracks) == 2
    assert [t.id for t in page1.tracks] == ["p:1", "p:1"]
    assert [t.id for t in page2.tracks] == ["p:1", "p:1"]


def test_metadata_bucket_two_seconds_apart() -> None:
    # Same bucket: 200//2=100, 201//2=100 → dedupe.
    high = _track("high", duration=200)
    low = _track("low", duration=201)
    assert [t.id for t in dedupe_tracks([high, low])] == ["high:1"]


def test_metadata_bucket_adjacent_buckets_distinct() -> None:
    # 202//2=101 vs 204//2=102 → distinct buckets → kept as separate entries.
    high = _track("high", duration=202)
    low = _track("low", duration=204)
    assert [t.id for t in dedupe_tracks([high, low])] == ["high:1", "low:1"]


def test_metadata_bucket_boundary_exact_tolerance_still_distinct() -> None:
    # 199//2=99 vs 201//2=100 → distinct buckets, even though they differ by 2s.
    high = _track("high", duration=199)
    low = _track("low", duration=201)
    assert [t.id for t in dedupe_tracks([high, low])] == ["high:1", "low:1"]


def test_empty_isrc_treated_as_none_merges_by_metadata() -> None:
    # Empty ISRC is normalized to None, so both tracks share the metadata key.
    high = _track("high", isrc="", duration=200)
    low = _track("low", isrc="", duration=200)

    assert [t.id for t in dedupe_tracks([high, low])] == ["high:1"]
