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
