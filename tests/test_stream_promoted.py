"""Tests for StreamService with promoted (persisted) tracks."""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

import subshim.core.config as config_module
from subshim.core.models import StreamHandle, Track
from subshim.core.provider import MusicProvider, ProviderRegistry
from subshim.services.stream import RangeNotSatisfiableError, StreamService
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
async def env_promoted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[
    tuple[config_module.Settings, SQLiteTrackIndex, MagicMock, StreamService], None
]:
    """Isolated settings + storage + StreamService with both dirs."""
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


def _track(track_id: str) -> Track:
    return Track(id=track_id, provider="mock", title="T", artist="A")


@pytest.mark.asyncio
async def test_stream_promoted_track_opens_file_from_persisted_dir(
    env_promoted: tuple[
        config_module.Settings, SQLiteTrackIndex, MagicMock, StreamService
    ],
) -> None:
    """Promoted track (state=persisted, file only in persisted_dir)
    streams correctly."""
    settings, storage, _provider, service = env_promoted

    # Create a fake promoted file in persisted_dir
    rel_path = "Artist/Track.flac"
    persisted_file = Path(settings.download.persisted_dir) / rel_path
    persisted_file.parent.mkdir(parents=True)
    persisted_file.write_bytes(b"PROMOTED_AUDIO_DATA")

    # Insert record with state=persisted and local_path
    from datetime import UTC, datetime

    from subshim.core.storage import TrackMapping

    now = datetime.now(UTC).isoformat()
    mapping = TrackMapping(
        provider="mock",
        external_id="1",
        local_path=rel_path,
        state="persisted",
        title="Track",
        artist="Artist",
        downloaded_at=now,
        downloaded_quality="unknown",
    )
    await storage.upsert(mapping)

    # Stream should work from persisted_dir
    handle = await service.open_stream("mock:1")

    assert isinstance(handle, StreamHandle)
    assert handle.content_length == len(b"PROMOTED_AUDIO_DATA")
    # Consume the stream
    chunks = []
    async for chunk in handle:
        chunks.append(chunk)
    assert b"".join(chunks) == b"PROMOTED_AUDIO_DATA"


@pytest.mark.asyncio
async def test_download_track_promoted_returns_existing_without_provider_call(
    env_promoted: tuple[
        config_module.Settings, SQLiteTrackIndex, MagicMock, StreamService
    ],
) -> None:
    """download_track on promoted track returns existing entry, no provider call."""
    settings, storage, provider, service = env_promoted

    # Create a fake promoted file in persisted_dir
    rel_path = "Artist/Track2.flac"
    persisted_file = Path(settings.download.persisted_dir) / rel_path
    persisted_file.parent.mkdir(parents=True)
    persisted_file.write_bytes(b"EXISTING")

    # Insert record with state=persisted
    from datetime import UTC, datetime

    from subshim.core.storage import TrackMapping

    now = datetime.now(UTC).isoformat()
    mapping = TrackMapping(
        provider="mock",
        external_id="2",
        local_path=rel_path,
        state="persisted",
        title="Track2",
        artist="Artist",
        downloaded_at=now,
        downloaded_quality="unknown",
    )
    await storage.upsert(mapping)

    # Make provider fail if called - should NOT be called
    provider.get_track.side_effect = RuntimeError("Provider should not be called")
    provider.open_stream.side_effect = RuntimeError("Provider should not be called")

    # Should return existing mapping without hitting provider
    result = await service.download_track("mock:2")

    assert result.external_id == "2"
    assert result.state == "persisted"
    assert result.local_path == rel_path
    provider.get_track.assert_not_called()
    provider.open_stream.assert_not_called()


@pytest.mark.asyncio
async def test_stream_missing_file_raises_with_both_paths(
    env_promoted: tuple[
        config_module.Settings, SQLiteTrackIndex, MagicMock, StreamService
    ],
) -> None:
    """Streaming missing file raises FileNotFoundError mentioning both dirs."""
    _settings, storage, _provider, service = env_promoted

    from datetime import UTC, datetime

    from subshim.core.storage import TrackMapping

    now = datetime.now(UTC).isoformat()
    mapping = TrackMapping(
        provider="mock",
        external_id="3",
        local_path="Artist/Missing.flac",
        state="persisted",
        title="Missing",
        artist="Artist",
        downloaded_at=now,
        downloaded_quality="unknown",
    )
    await storage.upsert(mapping)

    with pytest.raises(FileNotFoundError) as exc:
        await service.open_stream("mock:3")

    msg = str(exc.value)
    assert "persisted_dir" in msg
    assert "downloads_dir" in msg
    # On Windows paths use backslash, so check for either separator
    assert "Artist" in msg and "Missing.flac" in msg


@pytest.mark.asyncio
async def test_stream_prefers_persisted_over_downloads_when_both_exist(
    env_promoted: tuple[
        config_module.Settings, SQLiteTrackIndex, MagicMock, StreamService
    ],
) -> None:
    """If file exists in both dirs, persisted_dir takes precedence."""
    settings, storage, _provider, service = env_promoted

    rel_path = "Artist/Track3.flac"

    # Create file in BOTH dirs with different content
    persisted_file = Path(settings.download.persisted_dir) / rel_path
    persisted_file.parent.mkdir(parents=True)
    persisted_file.write_bytes(b"PERSISTED_CONTENT")

    downloads_file = Path(settings.download.downloads_dir) / rel_path
    downloads_file.parent.mkdir(parents=True)
    downloads_file.write_bytes(b"DOWNLOADS_CONTENT")

    from datetime import UTC, datetime

    from subshim.core.storage import TrackMapping

    now = datetime.now(UTC).isoformat()
    mapping = TrackMapping(
        provider="mock",
        external_id="4",
        local_path=rel_path,
        state="persisted",
        title="Track3",
        artist="Artist",
        downloaded_at=now,
        downloaded_quality="unknown",
    )
    await storage.upsert(mapping)

    handle = await service.open_stream("mock:4")
    chunks = []
    async for chunk in handle:
        chunks.append(chunk)
    content = b"".join(chunks)

    assert content == b"PERSISTED_CONTENT"  # persisted wins


@pytest.mark.asyncio
async def test_local_file_range_is_sliced(
    env_promoted: tuple[
        config_module.Settings, SQLiteTrackIndex, MagicMock, StreamService
    ],
) -> None:
    """A Range request on a local/promoted file returns a 206 slice."""
    settings, storage, _provider, service = env_promoted
    rel_path = "Artist/Range.flac"
    payload = bytes(range(256)) * 80
    persisted_file = Path(settings.download.persisted_dir) / rel_path
    persisted_file.parent.mkdir(parents=True)
    persisted_file.write_bytes(payload)

    from datetime import UTC, datetime

    from subshim.core.storage import TrackMapping

    await storage.upsert(
        TrackMapping(
            provider="mock",
            external_id="5",
            local_path=rel_path,
            state="persisted",
            title="Range",
            artist="Artist",
            downloaded_at=datetime.now(UTC).isoformat(),
            downloaded_quality="unknown",
        )
    )

    handle = await service.open_stream("mock:5", range_header="bytes=2-5")
    assert handle.content_length == 4
    assert getattr(handle, "status_code", None) == 206
    assert getattr(handle, "content_range", None) == f"bytes 2-5/{len(payload)}"
    assert b"".join([chunk async for chunk in handle]) == payload[2:6]

    # Exercises skipping a whole chunk and stopping before the next one.
    handle = await service.open_stream("mock:5", range_header="bytes=10000-10009")
    assert handle.content_length == 10
    assert getattr(handle, "content_range", None) == f"bytes 10000-10009/{len(payload)}"
    assert b"".join([chunk async for chunk in handle]) == payload[10000:10010]

    with pytest.raises(RangeNotSatisfiableError) as exc_info:
        await service.open_stream("mock:5", range_header="bytes=999999-")
    assert exc_info.value.total == len(payload)
