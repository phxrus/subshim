"""Deduplication of merged search results (ADR 0007 §4).

The input list is already ordered by provider priority (highest first). The
first track of every group of duplicates is kept, so its provider ID is the one
the client receives.

Dedupe is O(n): tracks are grouped by a hash key of normalized title, artist,
album and a rounded duration bucket. A non-empty ISRC is authoritative -- two
tracks sharing an ISRC are always duplicates, and two tracks with distinct
non-empty ISRCs are never merged (ISRC veto over a metadata group).

Duration is bucketed in :data:`DURATION_TOLERANCE_SECONDS`-second windows, so
the match is approximate at bucket boundaries: two durations inside the same
bucket match, while two in adjacent buckets are treated as distinct even if
they happen to be within tolerance. This is the trade-off that makes dedupe
O(n) instead of O(n^2). A track with no duration is never merged by metadata
(only by ISRC).
"""

from __future__ import annotations

from subshim.core.models import Track

# Duration bucket width, in seconds. Matches the former +/- 2 s tolerance.
DURATION_TOLERANCE_SECONDS = 2


def dedupe_tracks(tracks: list[Track]) -> list[Track]:
    """Drop duplicate tracks, keeping the first (highest-priority) one.

    Grouping is a single pass over the input (O(n)):

    * tracks sharing a non-empty ISRC form one group (first wins);
    * tracks with a duration are grouped by
      ``(normalized title, normalized artist, normalized album, rounded
      duration)`` (first wins);
    * a track with a distinct non-empty ISRC is vetoed from joining a metadata
      group that already carries a different ISRC, so it survives as its own
      entry.

    A track with no duration is only eligible for ISRC-based dedupe; metadata
    matching never collapses tracks without a duration.
    """
    kept: list[Track] = []
    isrc_to_index: dict[str, int] = {}
    meta_to_index: dict[tuple[str, str, str | None, int], int] = {}
    meta_isrcs: dict[tuple[str, str, str | None, int], set[str]] = {}

    for track in tracks:
        isrc = _isrc(track)
        meta_key = _meta_key(track)

        if _is_duplicate(isrc, meta_key, isrc_to_index, meta_to_index, meta_isrcs):
            continue

        index = len(kept)
        kept.append(track)
        if isrc is not None:
            isrc_to_index[isrc] = index
        if meta_key is not None:
            if meta_key not in meta_to_index:
                meta_to_index[meta_key] = index
                meta_isrcs[meta_key] = set()
            if isrc is not None:
                meta_isrcs[meta_key].add(isrc)

    return kept


def _is_duplicate(
    isrc: str | None,
    meta_key: tuple[str, str, str | None, int] | None,
    isrc_to_index: dict[str, int],
    meta_to_index: dict[tuple[str, str, str | None, int], int],
    meta_isrcs: dict[tuple[str, str, str | None, int], set[str]],
) -> bool:
    """Whether *track* (described by ``isrc`` and ``meta_key``) is a duplicate.

    A track is a duplicate when it shares an ISRC with a kept track, or when it
    joins a metadata group that carries no conflicting ISRC. A distinct,
    non-empty ISRC vetoes joining a metadata group.
    """
    if isrc is not None:
        if isrc in isrc_to_index:
            return True
        if meta_key is not None and meta_key in meta_to_index:
            existing = meta_isrcs.get(meta_key, set())
            if existing and isrc not in existing:
                # ISRC veto: distinct ISRC, keep as a separate entry.
                return False
            return True
    # No ISRC (or no metadata key): only metadata can dedupe.
    if meta_key is not None and meta_key in meta_to_index:
        return True
    return False


def _isrc(track: Track) -> str | None:
    if track.isrc is None:
        return None
    isrc = track.isrc.strip().upper()
    return isrc or None


def _normalize(value: str) -> str:
    return " ".join(value.split()).casefold()


def _normalize_album(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = _normalize(value)
    return normalized or None


def _round_duration(duration: int) -> int:
    return (duration // DURATION_TOLERANCE_SECONDS) * DURATION_TOLERANCE_SECONDS


def _meta_key(
    track: Track,
) -> tuple[str, str, str | None, int] | None:
    """Metadata hash key; ``None`` when the track has no duration."""
    if track.duration_seconds is None:
        return None
    duration = track.duration_seconds
    return (
        _normalize(track.title),
        _normalize(track.artist),
        _normalize_album(track.album),
        _round_duration(duration),
    )
