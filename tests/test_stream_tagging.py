"""Tests for tag embedding in StreamService.download_track."""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

import subshim.core.config as config_module
import subshim.services.stream as stream_module
from subshim.core.models import Track
from subshim.core.provider import MusicProvider, ProviderRegistry
from subshim.services.stream import StreamService
from subshim.storage.sqlite import SQLiteTrackIndex

_NO_ENV = (
    "SUBSHIM_DATA_DIR",
    "SUBSHIM_UPSTREAM_TYPE",
    "SUBSHIM_UPSTREAM_URL",
    "SUBSHIM_UPSTREAM_USER",
    "SUBSHIM_UPSTREAM_PASS",
    "SUBSHIM_CLIENT_USER",
    "SUBSHIM_CLIENT_PASS",
    "SUBSHIM_PATH_TEMPLATE",
    "SUBSHIM_STORAGE_MODE",
    "SUBSHIM_CACHE_TTL",
    "SUBSHIM_PROMOTE_MIN_RATING",
)


@pytest.fixture
async def env_tagging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[
    tuple[config_module.Settings, SQLiteTrackIndex, MagicMock, StreamService], None
]:
    """Isolated settings + storage + StreamService for tagging tests."""
    for name in _NO_ENV:
        monkeypatch.delenv(name, raising=False)
    settings = config_module.Settings(
        upstreams=[{"name": "test", "type": "local", "default": True}],  # type: ignore[list-item]
        clients=[{"username": "u", "password": "p"}],  # type: ignore[list-item]
        storage={"sqlite_path": str(tmp_path / "library.db")},  # type: ignore[arg-type]
        download={
            "downloads_dir": str(tmp_path / "downloads"),
            "persisted_dir": str(tmp_path / "persisted"),
        },  # type: ignore[arg-type]
        path_template="{artist}/{title}",
        tagging={"enabled": True, "embed_cover": True, "cover_max_size": 1048576},  # type: ignore[arg-type]
        storage_mode="cache",
    )
    monkeypatch.setattr(config_module, "settings", settings)
    storage = SQLiteTrackIndex(settings.storage.sqlite_path)
    await storage.initialize()
    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"
    provider.get_track = AsyncMock(return_value=_track())
    provider.open_stream = AsyncMock(return_value=_audio(b"AUDIO"))
    provider.get_cover = AsyncMock(return_value=b"COVER")
    provider.close = AsyncMock()
    registry = ProviderRegistry()
    registry.register(provider)
    yield settings, storage, provider, StreamService(registry, storage)
    await storage.close()


def _audio(data: bytes) -> object:
    """A StreamHandle-like async iterator over one chunk."""

    class _Handle:
        def __aiter__(self) -> AsyncIterator[bytes]:
            async def gen() -> AsyncIterator[bytes]:
                yield data

            return gen()

        async def close(self) -> None:
            return None

    return _Handle()


def _track() -> Track:
    return Track(
        id="mock:1",
        provider="mock",
        title="Title",
        artist="Artist",
        album="Album",
        cover_url="cov123",
    )


def _spy_apply(
    monkeypatch: pytest.MonkeyPatch,
) -> MagicMock:
    spy = MagicMock()
    monkeypatch.setattr(stream_module, "apply_tags", spy)
    return spy


@pytest.mark.asyncio
async def test_tagging_disabled_does_not_call_apply_tags(
    env_tagging: tuple[
        config_module.Settings, SQLiteTrackIndex, MagicMock, StreamService
    ],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """tagging.enabled=False -> apply_tags not called."""
    settings, _storage, provider, service = env_tagging
    settings.tagging.enabled = False
    spy = _spy_apply(monkeypatch)

    await service.download_track("mock:1")

    spy.assert_not_called()
    provider.get_cover.assert_not_called()


@pytest.mark.asyncio
async def test_tagging_enabled_passes_path_metadata_and_cover(
    env_tagging: tuple[
        config_module.Settings, SQLiteTrackIndex, MagicMock, StreamService
    ],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """enabled=True -> apply_tags called with final path, metadata and cover bytes."""
    settings, _storage, provider, service = env_tagging
    spy = _spy_apply(monkeypatch)

    await service.download_track("mock:1")

    spy.assert_called_once()
    path, metadata = spy.call_args.args
    final_path = Path(settings.download.downloads_dir) / "Artist" / "Title.mp3"
    tag_path = final_path.with_name(final_path.stem + ".tagging" + final_path.suffix)
    # Tagging happens at the .tagging temp path; the file only becomes visible
    # at final_path once tagging is complete.
    assert path == tag_path
    assert not tag_path.exists()
    assert final_path.exists()
    assert final_path.stat().st_size > 0
    assert metadata.title == "Title"
    assert metadata.artist == "Artist"
    assert metadata.album == "Album"
    assert spy.call_args.kwargs["embed_cover"] is True
    assert spy.call_args.kwargs["cover_bytes"] == b"COVER"
    assert spy.call_args.kwargs["cover_max_size"] == 1048576
    # get_cover validates the "mock:cov123" id and forwards the bare external id
    provider.get_cover.assert_awaited_once_with("cov123")


@pytest.mark.asyncio
async def test_cover_error_still_writes_tags_and_completes_download(
    env_tagging: tuple[
        config_module.Settings, SQLiteTrackIndex, MagicMock, StreamService
    ],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """get_cover raising -> tags still written without cover, download state tmp."""
    _settings, storage, provider, service = env_tagging
    provider.get_cover = AsyncMock(side_effect=RuntimeError("cover down"))
    spy = _spy_apply(monkeypatch)

    mapping = await service.download_track("mock:1")

    spy.assert_called_once()
    assert spy.call_args.kwargs["cover_bytes"] is None
    assert mapping.state == "tmp"
    stored = await storage.get("mock", "1")
    assert stored is not None


@pytest.mark.asyncio
async def test_apply_tags_exception_does_not_fail_download(
    env_tagging: tuple[
        config_module.Settings, SQLiteTrackIndex, MagicMock, StreamService
    ],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """apply_tags raising -> download succeeds, index row exists."""
    _settings, storage, provider, service = env_tagging
    spy = _spy_apply(monkeypatch)
    spy.side_effect = ValueError("bad tags")

    mapping = await service.download_track("mock:1")

    assert mapping.local_path == "Artist/Title.mp3"
    stored = await storage.get("mock", "1")
    assert stored is not None
    assert stored.local_path == "Artist/Title.mp3"
    provider.get_cover.assert_awaited_once()


@pytest.mark.asyncio
async def test_embed_cover_false_passes_no_cover_bytes(
    env_tagging: tuple[
        config_module.Settings, SQLiteTrackIndex, MagicMock, StreamService
    ],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """embed_cover=False -> apply_tags called with cover_bytes=None."""
    settings, _storage, provider, service = env_tagging
    settings.tagging.embed_cover = False
    spy = _spy_apply(monkeypatch)

    await service.download_track("mock:1")

    spy.assert_called_once()
    assert spy.call_args.kwargs["embed_cover"] is False
    assert spy.call_args.kwargs["cover_bytes"] is None
    provider.get_cover.assert_not_called()
