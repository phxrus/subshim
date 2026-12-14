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
    high = _track("high", duration=200)
    low = _track("low", duration=202)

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
    high = _track("high", album="Album")
    low = _track("low", album=None)

    assert [t.id for t in dedupe_tracks([high, low])] == ["high:1"]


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


def test_transitive_chain_keeps_first_member() -> None:
    first = _track("first", duration=200)
    middle = _track("middle", duration=202)
    last = _track("last", duration=204)

    assert [t.id for t in dedupe_tracks([first, middle, last])] == ["first:1"]


def test_long_chain_keeps_known_limitation() -> None:
    """Known limitation: on a chain of >4 the entry order decides the outcome.

    A chain of five tracks, adjacent pairs within 2 s:
    X(200,A) — X'(202,A) — bridge(204,None) — Y'(206,None) — Y(208,B).

    Full transitivity would collapse everything into one group, but the ISRC veto
    splits it into X(A) and Y(B). If the Y-group bridge (Y' — bridge) fires
    before the X-group bridge (bridge — X'), the real X and Y are lost, and their
    duplicates remain instead. This documents actual behaviour, not a regression:
    the fix is a separate task (see the dedupe_tracks docstring).
    """
    x = _track("x", duration=200, isrc="USABC1234567")
    x_dup = _track("x_dup", duration=202, isrc="USABC1234567")
    bridge = _track("bridge", duration=204, isrc=None)
    y_dup = _track("y_dup", duration=206, isrc=None)
    y = _track("y", duration=208, isrc="USABC7654321")

    # The Y-group bridge fires first: the real X and Y are dropped.
    assert [t.id for t in dedupe_tracks([y_dup, bridge, x_dup, x, y])] == [
        "y_dup:1",
        "x_dup:1",
    ]

    # For contrast: entering X first keeps the real X and Y.
    assert [t.id for t in dedupe_tracks([x, x_dup, bridge, y_dup, y])] == [
        "x:1",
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
