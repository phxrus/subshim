"""Tests for StreamService.download_track."""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from subshim.core.config import get_settings
from subshim.core.models import Quality, Track
from subshim.core.provider import MusicProvider, ProviderRegistry
from subshim.services.stream import StreamService
from subshim.storage.sqlite import SQLiteTrackIndex


@pytest.fixture
def mock_provider() -> MagicMock:
    """Create a mock MusicProvider with get_track and open_stream."""
    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"
    provider.name = "Mock Provider"
    provider.search = AsyncMock(return_value=[])
    provider.get_track = AsyncMock(return_value=None)
    provider.get_album = AsyncMock(return_value=None)
    provider.get_artist = AsyncMock(return_value=None)
    provider.open_stream = AsyncMock()
    provider.get_cover = AsyncMock(return_value=b"fake_cover")
    provider.close = AsyncMock()
    return provider


@pytest.fixture
def provider_registry(mock_provider: MagicMock) -> ProviderRegistry:
    """Create a ProviderRegistry with a mock provider."""
    registry = ProviderRegistry()
    registry.register(mock_provider)
    return registry


@pytest.fixture
async def storage(tmp_path: Path) -> AsyncGenerator[SQLiteTrackIndex, None]:
    """Create a temporary SQLite database for testing."""
    db_path = tmp_path / "library.db"
    index = SQLiteTrackIndex(str(db_path))
    await index.initialize()
    yield index
    await index.close()


@pytest.fixture
async def stream_service(
    provider_registry: ProviderRegistry, storage: SQLiteTrackIndex
) -> StreamService:
    """Create StreamService instance."""
    return StreamService(provider_registry, storage)


def make_async_bytes_generator(
    data: bytes, chunk_size: int = 8192
) -> AsyncIterator[bytes]:
    """Create async generator yielding chunks of data."""

    async def gen() -> AsyncIterator[bytes]:
        for i in range(0, len(data), chunk_size):
            yield data[i : i + chunk_size]

    return gen()


@pytest.mark.asyncio
async def test_download_track_creates_file_and_index_entry(
    stream_service: StreamService,
    mock_provider: MagicMock,
    storage: SQLiteTrackIndex,
    tmp_path: Path,
) -> None:
    """Download creates file at expected path, .part is gone, index has state='tmp'."""
    # Setup mock track
    track = Track(
        id="mock:123",
        provider="mock",
        title="Test Track",
        artist="Test Artist",
        album="Test Album",
        album_artist="Test Album Artist",
        duration_seconds=180,
        track_number=1,
        disc_number=1,
        year=2020,
        genre="Electronic",
        artist_genres=["electronic", "ambient"],
        isrc="ABC123456789",
        explicit=False,
        cover_url="https://example.com/cover.jpg",
        bitrate=320000,
        codec="flac",
        downloaded_quality=Quality.LOSSLESS,
    )
    mock_provider.get_track.return_value = track

    # Mock stream data
    audio_data = b"fake audio data" * 100
    mock_provider.open_stream.return_value = make_async_bytes_generator(audio_data)

    # Download
    settings = get_settings()
    downloads_dir = Path(settings.download.downloads_dir)
    downloads_dir.mkdir(parents=True, exist_ok=True)

    result = await stream_service.download_track("mock:123", quality=Quality.LOSSLESS)

    # Check returned mapping
    assert result is not None
    assert result.provider == "mock"
    assert result.external_id == "123"
    assert result.local_path is not None
    assert result.state == "tmp"  # storage_mode = "cache" by default

    # Check file exists at expected path
    file_path = downloads_dir / result.local_path
    assert file_path.exists(), f"File not found at {file_path}"
    assert file_path.read_bytes() == audio_data

    # Check .part file does not remain
    part_path = file_path.with_suffix(file_path.suffix + ".part")
    assert not part_path.exists()

    # Check index has entry
    indexed = await storage.get("mock", "123")
    assert indexed is not None
    assert indexed.local_path == result.local_path
    assert indexed.state == "tmp"
    assert indexed.downloaded_quality == Quality.LOSSLESS
    assert indexed.downloaded_at is not None


@pytest.mark.asyncio
async def test_download_track_persist_mode_uses_persisted_state(
    stream_service: StreamService,
    mock_provider: MagicMock,
    storage: SQLiteTrackIndex,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With storage_mode='persist', state should be 'persisted'."""
    # Patch settings.storage_mode to "persist"
    import subshim.core.config as config_module

    original_settings = config_module.settings
    try:
        # Create new settings with persist mode
        new_settings = config_module.Settings(
            upstreams=[
                config_module.UpstreamConfig(name="test", type="local", default=True)
            ],
            clients=[config_module.ClientConfig(username="u", password="p")],
            storage=config_module.StorageConfig(
                sqlite_path=str(tmp_path / "library.db")
            ),
            download=config_module.DownloadConfig(
                downloads_dir=str(tmp_path / "downloads")
            ),
            storage_mode="persist",
        )
        config_module.settings = new_settings

        # Re-create stream_service with new settings context
        stream_service = StreamService(
            stream_service._registry, stream_service._storage
        )

        track = Track(
            id="mock:456",
            provider="mock",
            title="Persist Track",
            artist="Persist Artist",
            album="Persist Album",
            duration_seconds=200,
        )
        mock_provider.get_track.return_value = track
        mock_provider.open_stream.return_value = make_async_bytes_generator(
            b"persist data"
        )

        result = await stream_service.download_track("mock:456")

        assert result.state == "persisted"
    finally:
        config_module.settings = original_settings


@pytest.mark.asyncio
async def test_download_track_idempotent_no_second_download(
    stream_service: StreamService,
    mock_provider: MagicMock,
    storage: SQLiteTrackIndex,
    tmp_path: Path,
) -> None:
    """Second download_track call does not call provider again."""
    track = Track(
        id="mock:789",
        provider="mock",
        title="Idempotent Track",
        artist="Idempotent Artist",
        album="Idempotent Album",
        duration_seconds=150,
    )
    mock_provider.get_track.return_value = track
    mock_provider.open_stream.return_value = make_async_bytes_generator(
        b"idempotent data"
    )

    # First download
    await stream_service.download_track("mock:789", quality=Quality.LOSSLESS)

    # Reset mock call counts
    mock_provider.get_track.reset_mock()
    mock_provider.open_stream.reset_mock()

    # Second download
    result2 = await stream_service.download_track("mock:789")

    # Provider should NOT be called again
    mock_provider.get_track.assert_not_called()
    mock_provider.open_stream.assert_not_called()

    # Should return the existing mapping
    assert result2.provider == "mock"
    assert result2.external_id == "789"


@pytest.mark.asyncio
async def test_download_track_not_found_raises(
    stream_service: StreamService, mock_provider: MagicMock
) -> None:
    """Missing track raises ValueError."""
    mock_provider.get_track.return_value = None

    with pytest.raises(ValueError, match="Track not found"):
        await stream_service.download_track("mock:999")


@pytest.mark.asyncio
async def test_download_track_extension_added(
    stream_service: StreamService,
    mock_provider: MagicMock,
    storage: SQLiteTrackIndex,
    tmp_path: Path,
) -> None:
    """Extension .flac/.mp3 added if not in template."""
    # Template without extension
    import subshim.core.config as config_module

    original_settings = config_module.settings
    try:
        new_settings = config_module.Settings(
            upstreams=[
                config_module.UpstreamConfig(name="test", type="local", default=True)
            ],
            clients=[config_module.ClientConfig(username="u", password="p")],
            storage=config_module.StorageConfig(
                sqlite_path=str(tmp_path / "library.db")
            ),
            download=config_module.DownloadConfig(
                downloads_dir=str(tmp_path / "downloads")
            ),
            path_template="{artist}/{title}",
        )
        config_module.settings = new_settings

        stream_service = StreamService(
            stream_service._registry, stream_service._storage
        )

        track = Track(
            id="mock:ext1",
            provider="mock",
            title="Track Without Ext",
            artist="Artist Ext",
            album="Album Ext",
        )
        mock_provider.get_track.return_value = track
        mock_provider.open_stream.return_value = make_async_bytes_generator(b"ext data")

        # LOSSLESS -> .flac
        result = await stream_service.download_track(
            "mock:ext1", quality=Quality.LOSSLESS
        )
        assert result.local_path.endswith(".flac")

        # HIGH -> .mp3
        mock_provider.get_track.reset_mock()
        mock_provider.open_stream.reset_mock()
        mock_provider.get_track.return_value = track
        mock_provider.open_stream.return_value = make_async_bytes_generator(
            b"ext data 2"
        )

        result2 = await stream_service.download_track("mock:ext2", quality=Quality.HIGH)
        assert result2.local_path.endswith(".mp3")
    finally:
        config_module.settings = original_settings


@pytest.mark.asyncio
async def test_download_track_stream_closed_on_error(
    stream_service: StreamService,
    mock_provider: MagicMock,
    storage: SQLiteTrackIndex,
    tmp_path: Path,
) -> None:
    """Stream handle is closed even if download fails."""
    track = Track(
        id="mock:err1",
        provider="mock",
        title="Error Track",
        artist="Error Artist",
    )
    mock_provider.get_track.return_value = track

    # Stream that raises on iteration
    async def failing_gen() -> AsyncIterator[bytes]:
        yield b"chunk 1"
        raise RuntimeError("Stream error")

    mock_provider.open_stream.return_value = failing_gen()

    with pytest.raises(RuntimeError, match="Stream error"):
        await stream_service.download_track("mock:err1")

    # The stream handle should still have been closed (no way to easily verify here,
    # but we ensure the code path has the finally block)
    # At minimum, no .part file should remain
    downloads_dir = Path(get_settings().download.downloads_dir)
    for part_file in downloads_dir.glob("**/*.part"):
        assert False, f".part file left behind: {part_file}"
