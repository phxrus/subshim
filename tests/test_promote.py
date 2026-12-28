"""Tests for LibraryService.promote_if_needed."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from subshim.core.config import (
    ClientConfig,
    DownloadConfig,
    Settings,
    UpstreamConfig,
)
from subshim.core.storage import TrackIndex, TrackMapping
from subshim.services.library import LibraryService
from subshim.services.stream import StreamService
from subshim.storage.sqlite import SQLiteTrackIndex


def _mapping(
    state: str = "tmp",
    starred: bool = False,
    rating: int = 0,
    local_path: str = "a/b.flac",
) -> TrackMapping:
    return TrackMapping(
        provider="mock",
        external_id="1",
        local_path=local_path,
        state=state,
        starred=starred,
        rating=rating,
        downloaded_at="2026-01-01T00:00:00Z",
    )


def _storage(mapping: TrackMapping | None) -> AsyncMock:
    s = AsyncMock(spec=TrackIndex)
    s.get = AsyncMock(return_value=mapping)
    s.upsert = AsyncMock()
    return s


def _install_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Settings:
    """Isolated Settings without live SUBSHIM_* env."""
    for key in list(os.environ):
        if key.startswith("SUBSHIM_"):
            monkeypatch.delenv(key, raising=False)
    import subshim.core.config as cfg

    dl = DownloadConfig(
        downloads_dir=str(tmp_path / "downloads"),
        persisted_dir=str(tmp_path / "persisted"),
    )
    settings = Settings(
        download=dl,
        upstreams=[
            UpstreamConfig(name="test", type="local", default=True, priority=10)
        ],
        clients=[ClientConfig(username="u", password="p")],
    )
    monkeypatch.setattr(cfg, "settings", settings)
    return settings


def _service(storage: AsyncMock) -> LibraryService:
    return LibraryService(provider_registry=MagicMock(), storage=storage)


@pytest.mark.asyncio
async def test_starred_promotes_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_settings(monkeypatch, tmp_path)
    storage = _storage(_mapping(state="tmp", starred=True, rating=0))
    src = tmp_path / "downloads" / "a" / "b.flac"
    src.parent.mkdir(parents=True)
    src.write_bytes(b"audio")
    svc = _service(storage)

    await svc.promote_if_needed("mock", "1")

    dst = tmp_path / "persisted" / "a" / "b.flac"
    assert dst.exists()
    assert not src.exists()
    record = storage.get.return_value
    assert record.state == "persisted"
    storage.upsert.assert_awaited_once_with(record)


@pytest.mark.asyncio
async def test_rating_at_threshold_promotes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_settings(monkeypatch, tmp_path)
    storage = _storage(_mapping(state="tmp", starred=False, rating=5))
    src = tmp_path / "downloads" / "a" / "b.flac"
    src.parent.mkdir(parents=True)
    src.write_bytes(b"audio")
    svc = _service(storage)

    await svc.promote_if_needed("mock", "1")

    assert (tmp_path / "persisted" / "a" / "b.flac").exists()
    assert not src.exists()


@pytest.mark.asyncio
async def test_rating_below_threshold_no_promote(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_settings(monkeypatch, tmp_path)
    storage = _storage(_mapping(state="tmp", starred=False, rating=3))
    src = tmp_path / "downloads" / "a" / "b.flac"
    src.parent.mkdir(parents=True)
    src.write_bytes(b"audio")
    svc = _service(storage)

    await svc.promote_if_needed("mock", "1")

    assert src.exists()
    assert not (tmp_path / "persisted" / "a" / "b.flac").exists()
    assert storage.get.return_value.state == "tmp"
    storage.upsert.assert_not_awaited()


@pytest.mark.asyncio
async def test_missing_file_keeps_tmp_no_crash(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_settings(monkeypatch, tmp_path)
    storage = _storage(_mapping(state="tmp", starred=True, rating=0))
    svc = _service(storage)

    await svc.promote_if_needed("mock", "1")

    assert storage.get.return_value.state == "tmp"
    storage.upsert.assert_not_awaited()


def _star_service(storage: TrackIndex) -> LibraryService:
    registry = MagicMock()
    registry.get.return_value = None
    return LibraryService(provider_registry=registry, storage=storage)


async def _sqlite_with_mapping(
    tmp_path: Path, mapping: TrackMapping
) -> tuple[SQLiteTrackIndex, Path]:
    index = SQLiteTrackIndex(str(tmp_path / "index.db"))
    await index.initialize()
    await index.upsert(mapping)
    root = (
        tmp_path / "persisted"
        if mapping.state == "persisted"
        else tmp_path / "downloads"
    )
    path = root / mapping.local_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"audio")
    return index, path


@pytest.mark.asyncio
async def test_star_track_promotes_cached_track_and_updates_index(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_settings(monkeypatch, tmp_path)
    index, src = await _sqlite_with_mapping(
        tmp_path, _mapping(state="tmp", local_path="a/b.flac")
    )
    try:
        svc = _star_service(index)
        await svc.star_track("mock:1")

        dst = tmp_path / "persisted" / "a" / "b.flac"
        assert dst.exists()
        assert not src.exists()
        record = await index.get("mock", "1")
        assert record is not None
        assert record.state == "persisted"
        assert record.starred is True
    finally:
        await index.close()


@pytest.mark.asyncio
async def test_unstar_after_promotion_keeps_track_persisted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_settings(monkeypatch, tmp_path)
    index, src = await _sqlite_with_mapping(
        tmp_path, _mapping(state="tmp", local_path="a/b.flac")
    )
    try:
        svc = _star_service(index)
        await svc.star_track("mock:1")
        await svc.unstar_track("mock:1")

        dst = tmp_path / "persisted" / "a" / "b.flac"
        assert dst.exists()
        assert not src.exists()
        record = await index.get("mock", "1")
        assert record is not None
        assert record.state == "persisted"
        assert record.starred is False
    finally:
        await index.close()


@pytest.mark.asyncio
async def test_star_track_already_persisted_is_noop(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_settings(monkeypatch, tmp_path)
    index, dst = await _sqlite_with_mapping(
        tmp_path, _mapping(state="persisted", local_path="a/b.flac")
    )
    try:
        svc = _star_service(index)
        await svc.star_track("mock:1")

        assert dst.exists()
        assert not (tmp_path / "downloads" / "a" / "b.flac").exists()
        record = await index.get("mock", "1")
        assert record is not None
        assert record.state == "persisted"
    finally:
        await index.close()


@pytest.mark.asyncio
async def test_star_track_not_downloaded_does_not_download(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_settings(monkeypatch, tmp_path)
    storage = _storage(None)
    svc = _star_service(storage)

    await svc.star_track("mock:1")

    storage.star_track.assert_awaited_once_with("mock", "1")
    storage.upsert.assert_not_awaited()
    assert not (tmp_path / "downloads").exists()
    assert not (tmp_path / "persisted").exists()


@pytest.mark.asyncio
async def test_starred_promotes_lyrics_sidecar_too(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_settings(monkeypatch, tmp_path)
    storage = _storage(_mapping(state="tmp", starred=True, rating=0))
    src = tmp_path / "downloads" / "a" / "b.flac"
    src.parent.mkdir(parents=True)
    src.write_bytes(b"audio")
    src_lrc = src.with_suffix(".lrc")
    src_lrc.write_text("[00:01.00] Hello\n", encoding="utf-8")
    svc = _service(storage)

    await svc.promote_if_needed("mock", "1")

    dst = tmp_path / "persisted" / "a" / "b.flac"
    assert dst.exists()
    assert not src.exists()
    assert not src_lrc.exists()
    dst_lrc = dst.with_suffix(".lrc")
    assert dst_lrc.exists()
    assert dst_lrc.read_text(encoding="utf-8") == "[00:01.00] Hello\n"


@pytest.mark.asyncio
async def test_persisted_record_late_heals_stray_lyrics(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_settings(monkeypatch, tmp_path)
    storage = _storage(_mapping(state="persisted", starred=True, rating=0))
    persisted = tmp_path / "persisted" / "a" / "b.flac"
    persisted.parent.mkdir(parents=True)
    persisted.write_bytes(b"audio")
    stray = tmp_path / "downloads" / "a" / "b.lrc"
    stray.parent.mkdir(parents=True)
    stray.write_text("[00:02.00] Late\n", encoding="utf-8")
    svc = _service(storage)

    await svc.promote_if_needed("mock", "1")

    target = persisted.with_suffix(".lrc")
    assert target.exists()
    assert target.read_text(encoding="utf-8") == "[00:02.00] Late\n"
    assert not stray.exists()
    assert persisted.exists()
    storage.upsert.assert_not_awaited()


@pytest.mark.asyncio
async def test_stream_resolve_local_file_late_heals_stray_lyrics(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_settings(monkeypatch, tmp_path)
    persisted = tmp_path / "persisted" / "a" / "b.flac"
    persisted.parent.mkdir(parents=True)
    persisted.write_bytes(b"audio")
    stray = tmp_path / "downloads" / "a" / "b.lrc"
    stray.parent.mkdir(parents=True)
    stray.write_text("[00:03.00] Stream\n", encoding="utf-8")
    svc = StreamService(MagicMock(), MagicMock())

    resolved = await svc._resolve_local_file("a/b.flac")

    assert resolved == persisted
    target = persisted.with_suffix(".lrc")
    assert target.exists()
    assert target.read_text(encoding="utf-8") == "[00:03.00] Stream\n"
    assert not stray.exists()


@pytest.mark.asyncio
async def test_promoted_record_late_heal_oserror_logs_warning(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_settings(monkeypatch, tmp_path)
    storage = _storage(_mapping(state="persisted", starred=True, rating=0))
    persisted = tmp_path / "persisted" / "a" / "b.flac"
    persisted.parent.mkdir(parents=True)
    persisted.write_bytes(b"audio")
    stray = tmp_path / "downloads" / "a" / "b.lrc"
    stray.parent.mkdir(parents=True)
    stray.write_text("lyrics", encoding="utf-8")
    import shutil as shutil_mod

    def fail_move(src: str, dst: str) -> None:
        raise OSError("move failed")

    monkeypatch.setattr(shutil_mod, "move", fail_move)
    svc = _service(storage)

    await svc.promote_if_needed("mock", "1")

    assert stray.exists()
    assert not persisted.with_suffix(".lrc").exists()


@pytest.mark.asyncio
async def test_promote_lyrics_oserror_keeps_audio_promoted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_settings(monkeypatch, tmp_path)
    storage = _storage(_mapping(state="tmp", starred=True, rating=0))
    src = tmp_path / "downloads" / "a" / "b.flac"
    src.parent.mkdir(parents=True)
    src.write_bytes(b"audio")
    src_lrc = src.with_suffix(".lrc")
    src_lrc.write_text("lyrics", encoding="utf-8")
    import shutil as shutil_mod

    real_move = shutil_mod.move

    def flaky_move(src_arg: str, dst_arg: str) -> str:
        if str(src_arg).endswith(".lrc"):
            raise OSError("sidecar move failed")
        return real_move(src_arg, dst_arg)

    monkeypatch.setattr(shutil_mod, "move", flaky_move)
    svc = _service(storage)

    await svc.promote_if_needed("mock", "1")

    assert (tmp_path / "persisted" / "a" / "b.flac").exists()
    assert not src.exists()
    assert src_lrc.exists()
    assert storage.get.return_value.state == "persisted"


@pytest.mark.asyncio
async def test_stream_resolve_local_file_removes_duplicate_stray_lyrics(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_settings(monkeypatch, tmp_path)
    persisted = tmp_path / "persisted" / "a" / "b.flac"
    persisted.parent.mkdir(parents=True)
    persisted.write_bytes(b"audio")
    target = persisted.with_suffix(".lrc")
    target.write_text("persisted lyrics", encoding="utf-8")
    stray = tmp_path / "downloads" / "a" / "b.lrc"
    stray.parent.mkdir(parents=True)
    stray.write_text("stale lyrics", encoding="utf-8")
    svc = StreamService(MagicMock(), MagicMock())

    resolved = await svc._resolve_local_file("a/b.flac")

    assert resolved == persisted
    assert not stray.exists()
    assert target.read_text(encoding="utf-8") == "persisted lyrics"


@pytest.mark.asyncio
async def test_stream_resolve_local_file_lyrics_oserror_logs_warning(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install_settings(monkeypatch, tmp_path)
    persisted = tmp_path / "persisted" / "a" / "b.flac"
    persisted.parent.mkdir(parents=True)
    persisted.write_bytes(b"audio")
    stray = tmp_path / "downloads" / "a" / "b.lrc"
    stray.parent.mkdir(parents=True)
    stray.write_text("lyrics", encoding="utf-8")
    import shutil as shutil_mod

    def fail_move(src: str, dst: str) -> None:
        raise OSError("move failed")

    monkeypatch.setattr(shutil_mod, "move", fail_move)
    svc = StreamService(MagicMock(), MagicMock())

    resolved = await svc._resolve_local_file("a/b.flac")

    assert resolved == persisted
    assert stray.exists()
    assert not persisted.with_suffix(".lrc").exists()
