"""Keep-best duplicate resolution with ``--apply`` (epic 4.6, task 4.6.3).

For every duplicate group found by
:func:`subshim.services.duplicate_keys.find_duplicate_keys` the *best* track is
kept and every loser is moved into ``<library>/.trash/`` then deleted from the
track index. Without ``--apply`` nothing is written: the command prints the
winner, the reason it won, and the planned losers per group.

Winner selection, in order:

1. quality — ``downloaded_quality`` ranked ``LOSSLESS > HIGH > MEDIUM > LOW > UNKNOWN``
2. bitrate — higher wins; ``None``/``0`` loses
3. ``downloaded_at`` — earlier wins; a dated track beats an undated
   one; both undated ties
4. ``track.id`` — lexicographic, smaller wins

Nothing outside ``.trash/`` is ever deleted, and a loser with no ``local_path`` or a
missing file is skipped rather than moved.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import structlog

from subshim.core.models import Quality, Track
from subshim.services.trash import move_to_trash, trash_dir
from subshim.storage.sqlite import SQLiteTrackIndex

logger = structlog.get_logger()

#: Quality rank: higher ``(lossless, bits)`` wins. Pure lossy qualities report
#: their nominal kbps as bits; bitrate is compared separately afterwards so a
#: reported 320 kbps MP3 still beats a reported 128 kbps MP3 of the same quality.
QUALITY_RANK: dict[Quality, tuple[int, int]] = {
    Quality.LOSSLESS: (1, 0),
    Quality.HIGH: (0, 320_000),
    Quality.MEDIUM: (0, 192_000),
    Quality.LOW: (0, 96_000),
    Quality.UNKNOWN: (0, 0),
}


@dataclass(frozen=True)
class KeepResult:
    """Outcome of keeping the best track in one duplicate group."""

    group: list[int]
    winner_index: int
    reason: str
    losers: list[int]
    applied: list[tuple[int, Path, Path | None]]
    skipped: list[int]
    failed: list[tuple[int, str]]


def _date_sort_key(track: Track) -> tuple[int, str]:
    """Dated tracks sort before undated ones; earlier ISO8601 wins."""
    if track.downloaded_at is None:
        return (1, "")
    return (0, track.downloaded_at)


def _winner_sort_key(track: Track) -> tuple[int, int, int, tuple[int, str], str]:
    """Sort key whose minimum is the track to keep."""
    lossless, bits = QUALITY_RANK[track.downloaded_quality]
    return (-lossless, -bits, -(track.bitrate or 0), _date_sort_key(track), track.id)


def _short_date(value: str | None) -> str:
    """Render an ISO8601 stamp as a date when it carries one."""
    if value is None:
        return "undated"
    if "T" in value:
        return value[:10]
    return value


def _reason_between(winner: Track, loser: Track) -> str:
    """Human reason why ``winner`` outranks ``loser`` at the first decisive
    criterion."""
    w_rank = QUALITY_RANK[winner.downloaded_quality]
    l_rank = QUALITY_RANK[loser.downloaded_quality]
    if w_rank != l_rank:
        return (
            f"higher quality ({winner.downloaded_quality.value} "
            f"over {loser.downloaded_quality.value})"
        )
    w_bit = winner.bitrate or 0
    l_bit = loser.bitrate or 0
    if w_bit != l_bit:
        return f"higher bitrate ({w_bit // 1000} over {l_bit // 1000})"
    w_date = winner.downloaded_at
    l_date = loser.downloaded_at
    if w_date is not None or l_date is not None:
        if w_date != l_date:
            return f"earliest added ({_short_date(w_date)} over {_short_date(l_date)})"
    return f"tie-break by id ({winner.id} before {loser.id})"


def choose_winner(tracks: list[Track], group: list[int]) -> tuple[int, str]:
    """Return ``(winner_index, reason)`` for one duplicate group.

    The reason compares the winner against the strongest loser (the one closest
    to winning), so it names the criterion that actually decided.
    """
    winner_index = min(group, key=lambda index: _winner_sort_key(tracks[index]))
    winner = tracks[winner_index]
    losers = [tracks[index] for index in group if index != winner_index]
    if not losers:
        return winner_index, "only member"
    best_loser = min(losers, key=_winner_sort_key)
    return winner_index, _reason_between(winner, best_loser)


async def apply_group(
    storage: SQLiteTrackIndex,
    tracks: list[Track],
    group: list[int],
    *,
    library_root: Path | None = None,
    dry_run: bool = False,
) -> KeepResult:
    """Keep the best track of ``group`` and trash/delete every loser.

    With ``dry_run=True`` nothing is written; ``applied`` lists the planned
    moves (destination is the planned path, possibly renamed on the real move).
    ``library_root`` is the directory that contains the files referenced by
    ``local_path`` (typically the data dir holding ``library.db``).
    """
    winner_index, reason = choose_winner(tracks, group)
    losers = [index for index in group if index != winner_index]
    root = library_root or Path.cwd()
    applied: list[tuple[int, Path, Path | None]] = []
    skipped: list[int] = []
    failed: list[tuple[int, str]] = []

    for index in losers:
        track = tracks[index]
        relative = track.local_path
        if not relative:
            skipped.append(index)
            continue
        source = root / relative
        if dry_run:
            destination = trash_dir(root) / relative
            applied.append((index, source, destination))
            continue
        try:
            src, dst = move_to_trash(root, relative)
            external_id = track.id.removeprefix(f"{track.provider}:")
            await storage.delete(track.provider, external_id)
            applied.append((index, src, dst))
        except Exception as exc:  # noqa: BLE001 - one loser must not abort the group
            logger.error(
                "duplicate_apply_failed",
                track=track.id,
                relative=relative,
                error=str(exc),
            )
            failed.append((index, str(exc)))

    return KeepResult(
        group=list(group),
        winner_index=winner_index,
        reason=reason,
        losers=losers,
        applied=applied,
        skipped=skipped,
        failed=failed,
    )


async def apply_all(
    storage: SQLiteTrackIndex,
    tracks: list[Track],
    groups: list[list[int]],
    *,
    library_root: Path | None = None,
    dry_run: bool = False,
) -> list[KeepResult]:
    """Apply keep-best to every duplicate group."""
    return [
        await apply_group(
            storage, tracks, group, library_root=library_root, dry_run=dry_run
        )
        for group in groups
    ]
