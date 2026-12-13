"""Tests for StreamService.download_track."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

import subshim.core.config as config_module
from subshim.core.models import Quality, Track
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
)


@pytest.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Isolated settings + storage + StreamService with a mock provider."""
    for name in _NO_ENV:
        monkeypatch.delenv(name, raising=False)
    settings = config_module.Settings(
        upstreams=[{"name": "test", "type": "local", "default": True}],  # type: ignore[list-item]
        clients=[{"username": "u", "password": "p"}],  # type: ignore[list-item]
        storage={"sqlite_path": str(tmp_path / "library.db")},  # type: ignore[arg-type]
        download={"downloads_dir": str(tmp_path / "downloads")},  # type: ignore[arg-type]
        path_template="{artist}/{title}",
    )
    monkeypatch.setattr(config_module, "settings", settings)
    storage = SQLiteTrackIndex(settings.storage.sqlite_path)
    await storage.initialize()
    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"
    provider.get_track = AsyncMock(return_value=None)
    provider.open_stream = AsyncMock()
    provider.close = AsyncMock()
    registry = ProviderRegistry()
    registry.register(provider)
    yield settings, storage, provider, StreamService(registry, storage)
    await storage.close()


def _audio(data: bytes) -> Any:
    """A StreamHandle-like async iterator over one chunk."""

    class _Handle:
        def __aiter__(self) -> AsyncIterator[bytes]:
            async def gen() -> AsyncIterator[bytes]:
                yield data

            return gen()

        async def close(self) -> None:
            return None

    return _Handle()


def _track(track_id: str) -> Track:
    return Track(id=track_id, provider="mock", title="T", artist="A")


@pytest.mark.asyncio
async def test_download_creates_file_and_index_entry(env: Any) -> None:
    """Download writes file at rendered path, removes .part, indexes state='tmp'."""
    settings, storage, provider, service = env
    provider.get_track.return_value = _track("mock:123")
    provider.open_stream.return_value = _audio(b"audio" * 100)

    result = await service.download_track("mock:123", quality=Quality.LOSSLESS)

    assert result.state == "tmp"
    assert result.local_path is not None and result.local_path.endswith(".flac")
    path = Path(settings.download.downloads_dir) / result.local_path
    assert path.read_bytes() == b"audio" * 100
    assert not path.with_suffix(path.suffix + ".part").exists()
    indexed = await storage.get("mock", "123")
    assert indexed is not None
    assert indexed.state == "tmp"
    assert indexed.downloaded_quality == Quality.LOSSLESS


@pytest.mark.asyncio
async def test_download_persist_mode_sets_persisted_state(env: Any) -> None:
    """storage_mode='persist' stores state='persisted'."""
    settings, _, provider, service = env
    object.__setattr__(settings, "storage_mode", "persist")
    provider.get_track.return_value = _track("mock:456")
    provider.open_stream.return_value = _audio(b"data")

    result = await service.download_track("mock:456")

    assert result.state == "persisted"


@pytest.mark.asyncio
async def test_download_is_idempotent(env: Any) -> None:
    """Second call returns existing entry without hitting the provider."""
    _, _, provider, service = env
    provider.get_track.return_value = _track("mock:789")
    provider.open_stream.return_value = _audio(b"data")

    await service.download_track("mock:789", quality=Quality.LOSSLESS)
    provider.get_track.reset_mock()
    provider.open_stream.reset_mock()

    result = await service.download_track("mock:789")

    provider.get_track.assert_not_called()
    provider.open_stream.assert_not_called()
    assert result.external_id == "789"


@pytest.mark.asyncio
async def test_download_cleans_up_part_file_on_error(env: Any) -> None:
    """A failure mid-stream leaves no .part file behind."""
    settings, _, provider, service = env
    provider.get_track.return_value = _track("mock:err")

    async def failing() -> AsyncIterator[bytes]:
        raise RuntimeError("Stream error")
        yield b""  # pragma: no cover - unreachable after raise, kept for iterator shape

    class _Failing:
        def __aiter__(self) -> AsyncIterator[bytes]:
            return failing()

        async def close(self) -> None:
            return None

    provider.open_stream.return_value = _Failing()

    with pytest.raises(RuntimeError, match="Stream error"):
        await service.download_track("mock:err")

    assert not list(Path(settings.download.downloads_dir).glob("**/*.part"))
