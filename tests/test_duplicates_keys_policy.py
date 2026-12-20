"""Duplicate key selection policy and keep-best resolution (epic 4.6, task 4.6.4).

Covers:

1. A group of three sharing one ISRC resolves to one winner; the documented
   reason strings match the exact code strings from duplicates_apply._reason_between.
2. ISRC-but-not-hash: same ISRC + different hash is a duplicate by isrc only;
   same hash + different ISRC is a duplicate by hash only; same isrc + same
   hash is one group (isrc primary, not two groups).
3. Key selection: find_duplicate_keys(keys="isrc"|"hash") and CLI
   `library duplicates --by isrc|hash`.
4. Transitive grouping + group-of-three resolved to one via
   `library duplicates --apply`: one track remains indexed and two files are
   in <root>/.trash/ with the reason reported.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import cast

from typer.testing import CliRunner

from subshim.cli.main import app
from subshim.core.models import Quality, Track
from subshim.core.storage import TrackMapping
from subshim.services.duplicate_keys import find_duplicate_keys
from subshim.services.duplicates_apply import apply_all, choose_winner
from subshim.services.trash import trash_dir
from subshim.storage.sqlite import SQLiteTrackIndex

runner = CliRunner()


def _track(
    external_id: str,
    *,
    isrc: str | None = None,
    content_hash: str | None = None,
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
        isrc=isrc,
        content_hash=content_hash,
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


# ---------------------------------------------------------------------------
# 1. Exact reason strings from _reason_between
# ---------------------------------------------------------------------------


def test_reason_higher_quality() -> None:
    winner = _track("a", quality=Quality.LOSSLESS)
    loser = _track("b", quality=Quality.HIGH)
    _, reason = choose_winner([winner, loser], [0, 1])
    assert reason == "higher quality (lossless over high)"


def test_reason_higher_bitrate() -> None:
    lower = _track("a", quality=Quality.HIGH, bitrate=128_000)
    higher = _track("b", quality=Quality.HIGH, bitrate=320_000)
    _, reason = choose_winner([lower, higher], [0, 1])
    assert reason == "higher bitrate (320 over 128)"


def test_reason_earliest_added() -> None:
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
    _, reason = choose_winner([later, earlier], [0, 1])
    assert reason == "earliest added (2024-01-02 over 2024-03-01)"


def test_reason_tie_break_by_id() -> None:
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
    _, reason = choose_winner([a, b], [0, 1])
    assert reason == "tie-break by id (provider:a before provider:b)"


def test_group_of_three_quality_reason() -> None:
    tracks = [
        _track(
            "c",
            isrc="USABC1234567",
            quality=Quality.MEDIUM,
            bitrate=192_000,
            local_path="music/c.mp3",
        ),
        _track(
            "a",
            isrc="USABC1234567",
            quality=Quality.LOSSLESS,
            bitrate=1_411_000,
            local_path="music/a.mp3",
        ),
        _track(
            "b",
            isrc="USABC1234567",
            quality=Quality.HIGH,
            bitrate=320_000,
            local_path="music/b.mp3",
        ),
    ]
    winner_index, reason = choose_winner(tracks, [0, 1, 2])
    assert winner_index == 1
    assert reason == "higher quality (lossless over high)"


# ---------------------------------------------------------------------------
# 2. ISRC-but-not-hash key cases
# ---------------------------------------------------------------------------


def test_isrc_but_not_hash() -> None:
    high = _track("a", isrc="USABC1234567", content_hash="sha256:aaa")
    low = _track("b", isrc="USABC1234567", content_hash="sha256:bbb")
    assert find_duplicate_keys([high, low], keys="isrc") == [[0, 1]]
    assert find_duplicate_keys([high, low], keys="hash") == []


def test_hash_but_not_isrc() -> None:
    high = _track("a", isrc="USABC1234567", content_hash="sha256:same")
    low = _track("b", isrc="USABC7654321", content_hash="sha256:same")
    assert find_duplicate_keys([high, low], keys="hash") == [[0, 1]]
    assert find_duplicate_keys([high, low], keys="isrc") == []


def test_same_isrc_and_hash_is_one_group() -> None:
    high = _track("a", isrc="USABC1234567", content_hash="sha256:same")
    low = _track("b", isrc="USABC1234567", content_hash="sha256:same")
    assert find_duplicate_keys([high, low], keys="isrc") == [[0, 1]]
    assert find_duplicate_keys([high, low], keys="hash") == [[0, 1]]


# ---------------------------------------------------------------------------
# 3. Key selection via find_duplicate_keys and CLI --by
# ---------------------------------------------------------------------------


def test_find_duplicate_keys_isrc_groups_same_isrc_any_hash() -> None:
    a = _track("a", isrc="USABC1234567", content_hash="sha256:aaa")
    b = _track("b", isrc="USABC1234567", content_hash="sha256:bbb")
    c = _track("c", isrc="USABC7654321", content_hash="sha256:ccc")
    assert find_duplicate_keys([a, b, c], keys="isrc") == [[0, 1]]


def test_find_duplicate_keys_hash_groups_same_hash_any_isrc() -> None:
    a = _track("a", isrc="USABC1234567", content_hash="sha256:same")
    b = _track("b", isrc="USABC7654321", content_hash="sha256:same")
    c = _track("c", isrc="USABC1111111", content_hash="sha256:other")
    assert find_duplicate_keys([a, b, c], keys="hash") == [[0, 1]]


def test_transitive_group_of_three_all_keys() -> None:
    # A and B share ISRC; B and C share hash -> one transitive group of three.
    a = _track("a", isrc="USABC1234567", content_hash="sha256:aaa")
    b = _track("b", isrc="USABC1234567", content_hash="sha256:shared")
    c = _track("c", isrc="USABC7654321", content_hash="sha256:shared")
    assert find_duplicate_keys([a, b, c]) == [[0, 1, 2]]


def test_cli_by_isrc_groups_same_isrc_any_hash(tmp_path: Path) -> None:
    db_path = _make_db(
        tmp_path,
        [
            {"external_id": "a", "isrc": "USABC1234567", "content_hash": "sha256:aaa"},
            {"external_id": "b", "isrc": "USABC1234567", "content_hash": "sha256:bbb"},
            {"external_id": "c", "isrc": "USABC7654321", "content_hash": "sha256:ccc"},
        ],
    )
    result = runner.invoke(
        app,
        ["library", "duplicates", "--by", "isrc", "--db", str(db_path)],
    )
    assert result.exit_code == 0, result.output
    assert "local:a" in result.output
    assert "local:b" in result.output
    assert "local:c" not in result.output


def test_cli_by_hash_groups_same_hash_any_isrc(tmp_path: Path) -> None:
    db_path = _make_db(
        tmp_path,
        [
            {"external_id": "a", "isrc": "USABC1234567", "content_hash": "sha256:same"},
            {"external_id": "b", "isrc": "USABC7654321", "content_hash": "sha256:same"},
            {
                "external_id": "c",
                "isrc": "USABC1111111",
                "content_hash": "sha256:other",
            },
        ],
    )
    result = runner.invoke(
        app,
        ["library", "duplicates", "--by", "hash", "--db", str(db_path)],
    )
    assert result.exit_code == 0, result.output
    assert "local:a" in result.output
    assert "local:b" in result.output
    assert "local:c" not in result.output


def test_cli_default_dryrun_prints_winner_and_reason(tmp_path: Path) -> None:
    db_path = _make_db(
        tmp_path,
        [
            {
                "external_id": "a",
                "isrc": "USABC1234567",
                "content_hash": "sha256:aaa",
                "downloaded_quality": "lossless",
                "bitrate": 1411000,
            },
            {
                "external_id": "b",
                "isrc": "USABC1234567",
                "content_hash": "sha256:bbb",
                "downloaded_quality": "high",
                "bitrate": 320000,
            },
        ],
    )
    result = runner.invoke(
        app,
        ["library", "duplicates", "--by", "isrc", "--db", str(db_path)],
    )
    assert result.exit_code == 0, result.output
    assert "keep local:a — higher quality (lossless over high)" in result.output
    assert "  would trash local:b" in result.output
    # Table still printed.
    assert "local:a" in result.output
    assert "local:b" in result.output


def test_cli_default_dryrun_prints_skip_for_no_local_file(tmp_path: Path) -> None:
    db_path = _make_db(
        tmp_path,
        [
            {
                "external_id": "a",
                "isrc": "USABC1234567",
                "content_hash": "sha256:aaa",
                "downloaded_quality": "lossless",
                "bitrate": 1411000,
                "local_path": "music/a.mp3",
            },
            {
                "external_id": "b",
                "isrc": "USABC1234567",
                "content_hash": "sha256:bbb",
                "downloaded_quality": "high",
                "bitrate": 320000,
                "local_path": "",
            },
        ],
    )
    result = runner.invoke(
        app,
        ["library", "duplicates", "--by", "isrc", "--db", str(db_path)],
    )
    assert result.exit_code == 0, result.output
    assert "keep local:a — higher quality (lossless over high)" in result.output
    assert "  skip local:b (no local file)" in result.output
    assert "would trash" not in result.output


def test_cli_default_dryrun_writes_nothing(tmp_path: Path) -> None:
    db_path = _make_db(
        tmp_path,
        [
            {
                "external_id": "a",
                "isrc": "USABC1234567",
                "content_hash": "sha256:aaa",
                "downloaded_quality": "lossless",
                "bitrate": 1411000,
                "local_path": "music/a.mp3",
            },
            {
                "external_id": "b",
                "isrc": "USABC1234567",
                "content_hash": "sha256:bbb",
                "downloaded_quality": "high",
                "bitrate": 320000,
                "local_path": "music/b.mp3",
            },
        ],
    )
    # Create the local files so losers are eligible for trashing (but still dry-run).
    for external_id in ("a", "b"):
        path = tmp_path / "music" / f"{external_id}.mp3"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")

    result = runner.invoke(
        app,
        ["library", "duplicates", "--by", "isrc", "--db", str(db_path)],
    )
    assert result.exit_code == 0, result.output
    assert "keep local:a — higher quality (lossless over high)" in result.output
    assert "  would trash local:b" in result.output
    # Dry run: nothing moved to trash.
    trash_root = trash_dir(tmp_path)
    trashed = (
        [p for p in trash_root.rglob("*") if p.is_file()] if trash_root.exists() else []
    )
    assert trashed == []


# ---------------------------------------------------------------------------
# 4. Group-of-three resolved to one via --apply
# ---------------------------------------------------------------------------


async def test_apply_all_group_of_three(tmp_path: Path) -> None:
    tracks = [
        _track(
            "c",
            isrc="USABC1234567",
            quality=Quality.MEDIUM,
            bitrate=192_000,
            local_path="music/c.mp3",
        ),
        _track(
            "a",
            isrc="USABC1234567",
            quality=Quality.LOSSLESS,
            bitrate=1_411_000,
            local_path="music/a.mp3",
        ),
        _track(
            "b",
            isrc="USABC1234567",
            quality=Quality.HIGH,
            bitrate=320_000,
            local_path="music/b.mp3",
        ),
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
                downloaded_quality="medium",
                bitrate=192000,
                codec="mp3",
                isrc="USABC1234567",
                content_hash=None,
                downloaded_at="2024-01-03T00:00:00Z",
            ),
            TrackMapping(
                provider="provider",
                external_id="a",
                title="Title",
                artist="Artist",
                local_path="music/a.mp3",
                downloaded_quality="lossless",
                bitrate=1411000,
                codec="mp3",
                isrc="USABC1234567",
                content_hash=None,
                downloaded_at="2024-01-01T00:00:00Z",
            ),
            TrackMapping(
                provider="provider",
                external_id="b",
                title="Title",
                artist="Artist",
                local_path="music/b.mp3",
                downloaded_quality="high",
                bitrate=320000,
                codec="mp3",
                isrc="USABC1234567",
                content_hash=None,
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
    assert result.reason == "higher quality (lossless over high)"
    assert result.losers == [0, 2]
    assert len(result.applied) == 2
    assert result.skipped == []
    assert result.failed == []

    index = SQLiteTrackIndex(str(db_path))
    await index.initialize()
    try:
        assert (await index.get("provider", "a")) is not None
        assert (await index.get("provider", "b")) is None
        assert (await index.get("provider", "c")) is None
    finally:
        await index.close()

    trash_root = trash_dir(tmp_path)
    trashed = (
        [p for p in trash_root.rglob("*") if p.is_file()] if trash_root.exists() else []
    )
    assert len(trashed) == 2


def test_cli_apply_group_of_three(tmp_path: Path) -> None:
    db_path = _make_db(
        tmp_path,
        [
            {
                "external_id": "a",
                "isrc": "USABC1234567",
                "content_hash": "sha256:aaa",
                "downloaded_quality": "lossless",
                "bitrate": 1411000,
                "local_path": "music/a.mp3",
                "downloaded_at": "2024-01-01T00:00:00Z",
            },
            {
                "external_id": "b",
                "isrc": "USABC1234567",
                "content_hash": "sha256:bbb",
                "downloaded_quality": "high",
                "bitrate": 320000,
                "local_path": "music/b.mp3",
                "downloaded_at": "2024-01-02T00:00:00Z",
            },
            {
                "external_id": "c",
                "isrc": "USABC1234567",
                "content_hash": "sha256:ccc",
                "downloaded_quality": "medium",
                "bitrate": 192000,
                "local_path": "music/c.mp3",
                "downloaded_at": "2024-01-03T00:00:00Z",
            },
        ],
    )
    for external_id in ("a", "b", "c"):
        path = tmp_path / "music" / f"{external_id}.mp3"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")

    result = runner.invoke(
        app,
        ["library", "duplicates", "--by", "isrc", "--apply", "--db", str(db_path)],
    )
    assert result.exit_code == 0, result.output
    assert "keep local:a" in result.output
    assert "higher quality (lossless over high)" in result.output
    assert "trash local:b" in result.output
    assert "trash local:c" in result.output

    got = _index_snapshot(db_path)
    assert got["a"] is not None
    assert got["b"] is None
    assert got["c"] is None

    trash_root = trash_dir(tmp_path)
    trashed = (
        [p for p in trash_root.rglob("*") if p.is_file()] if trash_root.exists() else []
    )
    assert len(trashed) == 2


def _index_snapshot(db_path: Path) -> dict[str, object | None]:
    async def _go() -> dict[str, object | None]:
        index = SQLiteTrackIndex(str(db_path))
        await index.initialize()
        try:
            return {
                "a": await index.get("local", "a"),
                "b": await index.get("local", "b"),
                "c": await index.get("local", "c"),
            }
        finally:
            await index.close()

    return asyncio.run(_go())


async def _build_db(tmp_path: Path, tracks: list[dict[str, object]]) -> Path:
    db_path = tmp_path / "library.db"
    index = SQLiteTrackIndex(str(db_path))
    await index.initialize()
    for fields in tracks:
        await _seed_track(index, **fields)
    await index.close()
    return db_path


def _make_db(tmp_path: Path, tracks: list[dict[str, object]]) -> Path:
    return asyncio.run(_build_db(tmp_path, tracks))


async def _seed_track(index: SQLiteTrackIndex, **fields: object) -> None:
    lp = fields.get("local_path")
    local_path = str(
        lp if lp is not None else f"/music/{fields.get('external_id', 'x')}.mp3"
    )
    record = TrackMapping(
        provider="local",
        external_id=str(fields.get("external_id", "n/a")),
        title=str(fields.get("title", "Untitled")),
        artist=str(fields.get("artist", "Unknown")),
        isrc=cast("str | None", fields.get("isrc")),
        content_hash=cast("str | None", fields.get("content_hash")),
        local_path=local_path,
        album_artist=None,
        duration_seconds=None,
        track_number=None,
        disc_number=None,
        year=None,
        genre=None,
        artist_genres="",
        explicit=None,
        cover_url=None,
        bitrate=cast("int | None", fields.get("bitrate")),
        codec="mp3",
        downloaded_quality=str(fields.get("downloaded_quality", "unknown")),
        file_size=None,
        downloaded_at=str(fields.get("downloaded_at", "1970-01-01T00:00:00Z")),
        updated_at=None,
    )
    await index.upsert(record)
