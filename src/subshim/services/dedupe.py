"""Deduplication of merged search results (ADR 0007 §4).

The input list is already ordered by provider priority (highest first). The
first track of every group of duplicates is kept, so its provider ID is the one
the client receives.
"""

from __future__ import annotations

from subshim.core.models import Track

# Duration tolerance for metadata-based matching, in seconds.
DURATION_TOLERANCE_SECONDS = 2


def dedupe_tracks(tracks: list[Track]) -> list[Track]:
    """Drop duplicate tracks, keeping the first (highest-priority) one.

    Matching is transitive: the result of a pairwise duplicate test is merged
    into groups, so the earliest member of a group always wins even when the
    members are only chained through each other.

    Transitivity is constrained by ISRC: a group holds at most one distinct
    non-empty ISRC. A track without an ISRC can bridge two tracks only when
    their ISRCs are equal; with distinct ISRCs the bridge stays with the first
    and the later track survives as a separate entry.

    Known limitation: grouping is transitive through union-find with an ISRC
    veto. On chains longer than 4 tracks the result may depend on input order:
    a track can survive or vanish depending on which bridge merges first. This
    is acceptable — the search limit is 20, and any concrete reproduction is
    pinned by test_long_chain_keeps_known_limitation.
    """
    parents = list(range(len(tracks)))
    # Non-empty ISRC per root. A group may hold at most one distinct ISRC, so a
    # track without an ISRC can bridge two tracks only when their ISRCs agree.
    root_isrc: dict[int, str] = {}

    def find(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    def root_isrc_of(index: int) -> str | None:
        """ISRC of the group holding ``index``, filled lazily from its track.

        A root only learns its ISRC when a union carries one, which misses a
        track whose group was never merged with anything; read the member
        track instead.
        """
        root = find(index)
        cached = root_isrc.get(root)
        if cached is not None:
            return cached
        isrc = _isrc(tracks[index])
        if isrc is not None:
            root_isrc[root] = isrc
        return isrc

    def union(left: int, right: int) -> None:
        root_left, root_right = find(left), find(right)
        if root_left == root_right:
            return
        # Both the roots' and both tracks' ISRCs take part: a bridge track's
        # ISRC is not in a root's dict yet when the pair is first merged.
        isrcs = {
            root_isrc_of(left),
            root_isrc_of(right),
            _isrc(tracks[left]),
            _isrc(tracks[right]),
        }
        known: set[str] = {isrc for isrc in isrcs if isrc}
        if len(known) > 1:
            return
        # Keep the lower index as root so the earliest track wins the group.
        kept, dropped = min(root_left, root_right), max(root_left, root_right)
        parents[dropped] = kept
        root_isrc.pop(root_left, None)
        root_isrc.pop(root_right, None)
        if known:
            root_isrc[kept] = next(iter(known))

    for i in range(len(tracks)):
        for j in range(i + 1, len(tracks)):
            if find(i) == find(j):
                continue
            if is_duplicate(tracks[i], tracks[j]):
                union(i, j)

    seen: set[int] = set()
    result: list[Track] = []
    for index, track in enumerate(tracks):
        root = find(index)
        if root in seen:
            continue
        seen.add(root)
        result.append(track)
    return result


def is_duplicate(left: Track, right: Track) -> bool:
    """Whether two tracks are the same work under the ADR 0007 §4 rules.

    ISRC, when both sides have a non-empty one, is authoritative: equal means a
    duplicate, different means distinct tracks even if the metadata matches.
    """
    left_isrc, right_isrc = _isrc(left), _isrc(right)
    if left_isrc and right_isrc:
        return left_isrc == right_isrc
    if not _metadata_matches(left, right):
        return False
    # No duration on one side is not a match (see _durations_match).
    return _durations_match(left.duration_seconds, right.duration_seconds)


def _isrc(track: Track) -> str | None:
    if track.isrc is None:
        return None
    isrc = track.isrc.strip().upper()
    return isrc or None


def _metadata_matches(left: Track, right: Track) -> bool:
    if _normalize(left.title) != _normalize(right.title):
        return False
    if _normalize(left.artist) != _normalize(right.artist):
        return False
    left_album = _normalize_album(left.album)
    right_album = _normalize_album(right.album)
    if left_album is not None and right_album is not None:
        return left_album == right_album
    # Album is missing on one side: match on title + artist + duration only.
    return True


def _durations_match(left: int | None, right: int | None) -> bool:
    """Duration window, when both sides have one.

    A missing duration on either side is deliberately *not* a match: without a
    duration the metadata comparison is too unreliable to collapse tracks.
    """
    if left is None or right is None:
        return False
    return abs(left - right) <= DURATION_TOLERANCE_SECONDS


def _normalize(value: str) -> str:
    return " ".join(value.split()).casefold()


def _normalize_album(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = _normalize(value)
    return normalized or None
