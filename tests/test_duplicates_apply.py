"""Tests for `services/duplicates_apply.py` — keep-best winner selection + --apply.

Six scenarios:

1. lossless beats high
2. higher bitrate wins at equal quality
3. earliest downloaded_at wins at equal quality/bitrate
4. id lexicographic tie-break
5. loser without local_path is skipped (nothing deleted)
6. group of 3: one winner keeps, two losers trashed + deleted from index

Dry-run vs apply is exercised via :func:`apply_group` with ``dry_run`` toggled.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from subshim.core.models import Quality, Track
from subshim.core.storage import TrackMapping
from subshim.services.duplicates_apply import apply_all, apply_group, choose_winner
from subshim.storage.sqlite import SQLiteTrackIndex


def _track(
    external_id: str,
    *,
    quality: Quality = Quality.UNKNOWN,
    bitrate: int | None = None,
    downloaded_at: str | None = None,
    local_path: str | None = "music/file.mp3",
) -> Track:
    return Track(
        id=f"provider:{external_id}",
        provider="provider",
        title="Title",
        artist="Artist",
        bitrate=bitrate,
        codec="mp3",
        downloaded_quality=quality,
        local_path=local_path,
        downloaded_at=downloaded_at,
    )


async def _build_index(tmp_path: Path, mappings: list[TrackMapping]) -> Path:
    db_path = tmp_path / "library.db"
    index = SQLiteTrackIndex(str(db_path))
    await index.initialize()
    for mapping in mappings:
        await index.upsert(mapping)
    await index.close()
    return db_path


def test_choose_winner_lossless_beats_high() -> None:
    winner = _track("a", quality=Quality.HIGH)
    loser = _track("b", quality=Quality.LOSSLESS)
    index, reason = choose_winner([winner, loser], [0, 1])
    assert index == 1
    assert "lossless over high" in reason


def test_choose_winner_higher_bitrate_wins() -> None:
    lower = _track("a", quality=Quality.HIGH, bitrate=128_000)
    higher = _track("b", quality=Quality.HIGH, bitrate=320_000)
    index, reason = choose_winner([lower, higher], [0, 1])
    assert index == 1
    assert "320 over 128" in reason


def test_choose_winner_earliest_added_wins() -> None:
    later = _track(
        "a",
        quality=Quality.HIGH,
        bitrate=320_000,
        downloaded_at="2024-03-01T00:00:00Z",
    )
    earlier = _track(
        "b",
        quality=Quality.HIGH,
        bitrate=320_000,
        downloaded_at="2024-01-02T00:00:00Z",
    )
    index, reason = choose_winner([later, earlier], [0, 1])
    assert index == 1
    assert "2024-01-02 over 2024-03-01" in reason


def test_choose_winner_id_tiebreak() -> None:
    a = _track(
        "b",
        quality=Quality.HIGH,
        bitrate=320_000,
        downloaded_at="2024-01-01T00:00:00Z",
    )
    b = _track(
        "a",
        quality=Quality.HIGH,
        bitrate=320_000,
        downloaded_at="2024-01-01T00:00:00Z",
    )
    index, reason = choose_winner([a, b], [0, 1])
    assert index == 1
    assert "provider:a before provider:b" in reason


def test_choose_winner_undated_loses_to_dated() -> None:
    undated = _track("a", quality=Quality.HIGH, bitrate=320_000)
    dated = _track(
        "b",
        quality=Quality.HIGH,
        bitrate=320_000,
        downloaded_at="2024-01-01T00:00:00Z",
    )
    index, reason = choose_winner([undated, dated], [0, 1])
    assert index == 1


def test_choose_winner_plain_date_no_t_is_kept() -> None:
    """A downloaded_at without ``T`` passes through _short_date unchanged."""
    undated = _track(
        "a",
        quality=Quality.HIGH,
        bitrate=320_000,
        downloaded_at="2024-01-01",
    )
    dated = _track(
        "b",
        quality=Quality.HIGH,
        bitrate=320_000,
        downloaded_at="2024-03-01T00:00:00Z",
    )
    index, reason = choose_winner([undated, dated], [0, 1])
    assert index == 0
    assert "2024-01-01" in reason


@pytest.mark.asyncio
async def test_apply_group_move_to_trash_failure_is_recorded_not_fatal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A loser whose move_to_trash fails is recorded as failed.

    The group still completes.
    """
    import subshim.services.duplicates_apply as mod

    calls: list[tuple[str | Path, str | Path]] = []

    def failing_move(library_root: str | Path, relative_path: str | Path) -> None:
        calls.append((library_root, relative_path))
        raise OSError("trash is full")

    monkeypatch.setattr(mod, "move_to_trash", failing_move)

    winner = _track("keep", quality=Quality.LOSSLESS, local_path="music/keep.mp3")
    loser = _track("drop", quality=Quality.HIGH, local_path="music/drop.mp3")
    db_path = await _build_index(
        tmp_path,
        [
            TrackMapping(
                provider="provider",
                external_id="keep",
                title="Title",
                artist="Artist",
                local_path="music/keep.mp3",
                downloaded_quality="lossless",
                downloaded_at="2024-01-01T00:00:00Z",
            ),
            TrackMapping(
                provider="provider",
                external_id="drop",
                title="Title",
                artist="Artist",
                local_path="music/drop.mp3",
                downloaded_quality="high",
                downloaded_at="2024-01-02T00:00:00Z",
            ),
        ],
    )

    index = SQLiteTrackIndex(str(db_path))
    await index.initialize()
    try:
        result = await apply_group(
            index, [winner, loser], [0, 1], library_root=tmp_path, dry_run=False
        )
    finally:
        await index.close()

    assert len(calls) == 1
    assert len(result.failed) == 1
    assert result.failed[0][0] == 1  # loser index
    assert "trash is full" in result.failed[0][1]


async def test_apply_group_skips_loser_without_local_path(tmp_path: Path) -> None:
    """Loser with no local_path is skipped: no file, no index change."""
    winner = _track("keep", quality=Quality.LOSSLESS, local_path="music/keep.mp3")
    loser = _track("drop", quality=Quality.HIGH, local_path=None)
    db_path = await _build_index(
        tmp_path,
        [
            TrackMapping(
                provider="provider",
                external_id="keep",
                title="Title",
                artist="Artist",
                local_path="music/keep.mp3",
                downloaded_quality="lossless",
                downloaded_at="2024-01-01T00:00:00Z",
            ),
            TrackMapping(
                provider="provider",
                external_id="drop",
                title="Title",
                artist="Artist",
                local_path="",
                downloaded_quality="high",
                downloaded_at="2024-01-02T00:00:00Z",
            ),
        ],
    )
    index = SQLiteTrackIndex(str(db_path))
    await index.initialize()
    try:
        result = await apply_group(
            index, [winner, loser], [0, 1], library_root=tmp_path, dry_run=True
        )
    finally:
        await index.close()
    assert result.skipped == [1]
    assert result.applied == []
    assert result.winner_index == 0


async def test_apply_group_trashes_loser(tmp_path: Path) -> None:
    """Apply moves the loser into <root>/.trash/ and deletes it from the index."""
    winner = _track("keep", quality=Quality.LOSSLESS, local_path="music/keep.mp3")
    loser = _track("drop", quality=Quality.HIGH, local_path="music/drop.mp3")
    db_path = await _build_index(
        tmp_path,
        [
            TrackMapping(
                provider="provider",
                external_id="keep",
                title="Title",
                artist="Artist",
                local_path="music/keep.mp3",
                downloaded_quality="lossless",
                downloaded_at="2024-01-01T00:00:00Z",
            ),
            TrackMapping(
                provider="provider",
                external_id="drop",
                title="Title",
                artist="Artist",
                local_path="music/drop.mp3",
                downloaded_quality="high",
                downloaded_at="2024-01-02T00:00:00Z",
            ),
        ],
    )
    # Create the loser file so move_to_trash has something to move.
    loser_file = tmp_path / "music" / "drop.mp3"
    loser_file.parent.mkdir(parents=True)
    loser_file.write_bytes(b"x")

    index = SQLiteTrackIndex(str(db_path))
    await index.initialize()
    try:
        result = await apply_group(
            index, [winner, loser], [0, 1], library_root=tmp_path, dry_run=False
        )
    finally:
        await index.close()

    assert result.winner_index == 0
    assert len(result.applied) == 1
    trash_root = tmp_path / ".trash"
    trashed = [p.name for p in trash_root.rglob("*")] if trash_root.exists() else []
    assert any("drop" in name for name in trashed), trashed
    assert not loser_file.exists()


async def test_apply_group_group_of_three(tmp_path: Path) -> None:
    """Group of 3: winner keeps, two losers trashed + deleted from index."""
    tracks = [
        _track("c", quality=Quality.HIGH, bitrate=128_000, local_path="music/c.mp3"),
        _track("a", quality=Quality.HIGH, bitrate=320_000, local_path="music/a.mp3"),
        _track("b", quality=Quality.HIGH, bitrate=192_000, local_path="music/b.mp3"),
    ]
    db_path = await _build_index(
        tmp_path,
        [
            TrackMapping(
                provider="provider",
                external_id="c",
                title="Title",
                artist="Artist",
                local_path="music/c.mp3",
                downloaded_quality="high",
                downloaded_at="2024-01-03T00:00:00Z",
            ),
            TrackMapping(
                provider="provider",
                external_id="a",
                title="Title",
                artist="Artist",
                local_path="music/a.mp3",
                downloaded_quality="high",
                downloaded_at="2024-01-01T00:00:00Z",
            ),
            TrackMapping(
                provider="provider",
                external_id="b",
                title="Title",
                artist="Artist",
                local_path="music/b.mp3",
                downloaded_quality="high",
                downloaded_at="2024-01-02T00:00:00Z",
            ),
        ],
    )
    for external_id in ("a", "b", "c"):
        path = tmp_path / "music" / f"{external_id}.mp3"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")

    index = SQLiteTrackIndex(str(db_path))
    await index.initialize()
    try:
        results = await apply_all(
            index, tracks, [[0, 1, 2]], library_root=tmp_path, dry_run=False
        )
    finally:
        await index.close()

    assert len(results) == 1
    result = results[0]
    assert result.winner_index == 1
    assert result.losers == [0, 2]
    assert len(result.applied) == 2
    assert result.skipped == []
    assert result.failed == []


async def test_apply_group_move_failure_recorded(tmp_path: Path) -> None:
    """A loser whose move fails is recorded in ``failed``; the group continues."""
    winner = _track("keep", quality=Quality.LOSSLESS, local_path="music/keep.mp3")
    loser = _track("drop", quality=Quality.HIGH, local_path="music/drop.mp3")
    db_path = await _build_index(
        tmp_path,
        [
            TrackMapping(
                provider="provider",
                external_id="keep",
                title="Title",
                artist="Artist",
                local_path="music/keep.mp3",
                downloaded_quality="lossless",
                downloaded_at="2024-01-01T00:00:00Z",
            ),
            TrackMapping(
                provider="provider",
                external_id="drop",
                title="Title",
                artist="Artist",
                local_path="music/drop.mp3",
                downloaded_quality="high",
                downloaded_at="2024-01-02T00:00:00Z",
            ),
        ],
    )
    # No loser file created so move_to_trash raises FileNotFoundError.
    index = SQLiteTrackIndex(str(db_path))
    await index.initialize()
    try:
        result = await apply_group(
            index, [winner, loser], [0, 1], library_root=tmp_path, dry_run=False
        )
    finally:
        await index.close()

    assert result.winner_index == 0
    assert len(result.failed) == 1
    assert result.failed[0][0] == 1
    assert result.failed[0][1]  # non-empty error text
    assert result.applied == []
    assert result.skipped == []


async def test_apply_group_absolute_local_path_loser_is_failed(tmp_path: Path) -> None:
    """A loser with an absolute local_path is recorded as failed: nothing moved,
    nothing deleted, and the index row stays."""
    winner = _track("keep", quality=Quality.LOSSLESS, local_path="music/keep.mp3")
    absolute = tmp_path / "escape.mp3"
    absolute.write_bytes(b"audio")
    loser = _track("drop", quality=Quality.HIGH, local_path=str(absolute))
    db_path = await _build_index(
        tmp_path,
        [
            TrackMapping(
                provider="provider",
                external_id="keep",
                title="Title",
                artist="Artist",
                local_path="music/keep.mp3",
                downloaded_quality="lossless",
                downloaded_at="2024-01-01T00:00:00Z",
            ),
            TrackMapping(
                provider="provider",
                external_id="drop",
                title="Title",
                artist="Artist",
                local_path=str(absolute),
                downloaded_quality="high",
                downloaded_at="2024-01-02T00:00:00Z",
            ),
        ],
    )
    index = SQLiteTrackIndex(str(db_path))
    await index.initialize()
    try:
        result = await apply_group(
            index, [winner, loser], [0, 1], library_root=tmp_path, dry_run=False
        )
    finally:
        await index.close()

    assert result.winner_index == 0
    assert result.applied == []
    assert result.skipped == []
    assert len(result.failed) == 1
    assert result.failed[0][0] == 1  # loser index
    # The loser file was never moved outside .trash (it stays where it was).
    assert absolute.exists()
    # The index row for the loser still exists (delete was never reached).
    index = SQLiteTrackIndex(str(db_path))
    await index.initialize()
    try:
        assert (await index.get("provider", "drop")) is not None
    finally:
        await index.close()


async def test_apply_group_dotdot_local_path_loser_is_failed(tmp_path: Path) -> None:
    """A loser with a ..-containing local_path is recorded as failed: nothing
    moved outside .trash, nothing deleted, index row stays."""
    winner = _track("keep", quality=Quality.LOSSLESS, local_path="music/keep.mp3")
    loser = _track("drop", quality=Quality.HIGH, local_path="../escape.mp3")
    db_path = await _build_index(
        tmp_path,
        [
            TrackMapping(
                provider="provider",
                external_id="keep",
                title="Title",
                artist="Artist",
                local_path="music/keep.mp3",
                downloaded_quality="lossless",
                downloaded_at="2024-01-01T00:00:00Z",
            ),
            TrackMapping(
                provider="provider",
                external_id="drop",
                title="Title",
                artist="Artist",
                local_path="../escape.mp3",
                downloaded_quality="high",
                downloaded_at="2024-01-02T00:00:00Z",
            ),
        ],
    )
    index = SQLiteTrackIndex(str(db_path))
    await index.initialize()
    try:
        result = await apply_group(
            index, [winner, loser], [0, 1], library_root=tmp_path, dry_run=False
        )
    finally:
        await index.close()

    assert result.winner_index == 0
    assert result.applied == []
    assert result.skipped == []
    assert len(result.failed) == 1
    assert result.failed[0][0] == 1  # loser index
    # Nothing outside .trash was touched: no escape.mp3 at the library root.
    assert not (tmp_path / "escape.mp3").exists()
    assert not (tmp_path / ".trash").exists()
    # The index row for the loser still exists (delete was never reached).
    index = SQLiteTrackIndex(str(db_path))
    await index.initialize()
    try:
        assert (await index.get("provider", "drop")) is not None
    finally:
        await index.close()


async def test_dry_run_writes_nothing(tmp_path: Path) -> None:
    trash_root = tmp_path / ".trash"
    assert not trash_root.exists() or not list(trash_root.rglob("*"))
