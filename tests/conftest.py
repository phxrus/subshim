"""Pytest configuration and fixtures."""

from __future__ import annotations

import asyncio
import importlib
import os
from collections.abc import Generator
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

if TYPE_CHECKING:
    from subshim.core.models import Album, Artist, Track
    from subshim.core.provider import ProviderRegistry
    from subshim.core.storage import TrackIndex


@pytest.fixture
def app() -> FastAPI:
    """Create FastAPI app with mocked dependencies."""
    import subshim.api.main as main_module

    main_module._provider_registry = None
    main_module._storage = None
    main_module._library_service = None
    main_module._stream_service = None
    main_module._quality_upgrade_service = None

    from subshim.api.auth import get_current_client
    from subshim.api.main import get_app

    app = get_app()
    app.dependency_overrides[get_current_client] = lambda: "testuser"
    return app


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    """Create TestClient for the app."""
    return TestClient(app)


@pytest.fixture(scope="session", autouse=True)
def load_test_config(tmp_path_factory: pytest.TempPathFactory) -> None:
    """Load minimal valid config for testing.

    Creates a temporary config.yaml with required upstreams and clients,
    then calls load_config() with that path. Runs once per session.
    """
    # Create minimal valid config
    data_dir = tmp_path_factory.mktemp("data")
    config_data = {
        "upstreams": [
            {
                "name": "test",
                "type": "local",
                "default": True,
                "priority": 10,
            }
        ],
        "clients": [
            {
                "username": "testuser",
                "password": "testpass",
            }
        ],
        "storage": {
            "sqlite_path": str(data_dir / "library.db"),
        },
    }

    temp_dir = tmp_path_factory.mktemp("config")
    config_path = temp_dir / "config.yaml"
    with open(config_path, "w", encoding="utf-8") as f:
        yaml.safe_dump(config_data, f)

    from subshim.core.config import load_config

    load_config(config_path)


@pytest.fixture(scope="session", autouse=True)
def _cover_subshim_init() -> None:
    """Re-import subshim under coverage so __init__.py is measured.

    Test modules import subshim at collection time, which runs before
    pytest-cov starts coverage (at pytest_sessionstart). That means
    subshim/__init__.py executes before coverage begins and is never
    measured, so diff-cover flags its lines. Reloading here forces
    __init__.py to run again while coverage is active.
    """
    import subshim

    importlib.reload(subshim)


@pytest.fixture(scope="session")
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    """Create an instance of the default event loop for the test session."""
    loop = asyncio.get_event_loop_policy().new_event_loop()
    yield loop
    loop.close()


@pytest.fixture(autouse=True)
def _isolate_circuit_breakers() -> Generator[None, None, None]:
    """Reset the process-global circuit breaker registry between tests."""
    from subshim.core.circuit_breaker import reset_circuit_breakers

    reset_circuit_breakers(clear_hooks=True)
    yield
    reset_circuit_breakers(clear_hooks=True)


@pytest.fixture(autouse=True)
def _isolate_subshim_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove SUBSHIM_* from the environment so tests do not depend on the machine.

    A test that needs particular settings sets them itself via monkeypatch.setenv.
    """
    for key in list(os.environ):
        if key.startswith("SUBSHIM_"):
            monkeypatch.delenv(key, raising=False)


@pytest.fixture(autouse=True)
def _isolate_negative_cache() -> Generator[None, None, None]:
    """Reset the process-global negative cache between tests so module-level
    state does not leak across test modules.
    """
    from subshim.core import singleflight as sf

    sf._negative_cache = None
    yield
    sf._negative_cache = None


@pytest.fixture(autouse=True)
def _isolate_logging() -> Generator[None, None, None]:
    """Restore stdlib and structlog configuration after every test."""
    import logging

    import structlog

    root = logging.getLogger()
    old_handlers = list(root.handlers)
    old_root_level = root.level
    subshim_logger = logging.getLogger("subshim")
    old_subshim_level = subshim_logger.level
    old_config = structlog.get_config()
    old_processors = list(old_config["processors"])
    yield
    for handler in list(root.handlers):
        if handler not in old_handlers:
            root.removeHandler(handler)
    for handler in old_handlers:
        if handler not in root.handlers:
            root.addHandler(handler)
    root.setLevel(old_root_level)
    subshim_logger.setLevel(old_subshim_level)
    structlog.configure(
        processors=old_processors,
        context_class=old_config["context_class"],
        wrapper_class=old_config["wrapper_class"],
        logger_factory=old_config["logger_factory"],
        cache_logger_on_first_use=old_config["cache_logger_on_first_use"],
    )


@pytest.fixture
def mock_provider() -> MagicMock:
    """Create a mock MusicProvider."""
    from subshim.core.provider import MusicProvider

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
    from subshim.core.provider import ProviderRegistry

    registry = ProviderRegistry()
    registry.register(mock_provider)
    return registry


@pytest.fixture(autouse=True)
def api_storage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Generator[TrackIndex, None, None]:
    """Give API tests an initialized SQLite index unless a test replaces storage."""
    from subshim.storage.sqlite import SQLiteTrackIndex

    index = SQLiteTrackIndex(str(tmp_path / "api-library.db"))
    asyncio.run(index.initialize())

    import subshim.api.main as main_module

    monkeypatch.setattr(main_module, "get_storage", lambda: index)
    yield index
    asyncio.run(index.close())


@pytest.fixture
def sample_track() -> Track:
    """Create a sample Track for testing."""
    from subshim.core.models import Quality, Track

    return Track(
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
        local_path="Artist/Album/01 - Test Track.flac",
        content_hash="sha256:abcdef123456",
        file_size=45234123,
        downloaded_at="2026-01-15T10:30:00Z",
    )


@pytest.fixture
def sample_album(sample_track: Track) -> Album:
    """Create a sample Album for testing."""
    from subshim.core.models import Album

    return Album(
        id="mock:album:456",
        provider="mock",
        title="Test Album",
        artist="Test Artist",
        year=2020,
        genre="Electronic",
        cover_url="https://example.com/cover.jpg",
        track_count=1,
        duration_seconds=180,
        tracks=[sample_track],
    )


@pytest.fixture
def sample_artist() -> Artist:
    """Create a sample Artist for testing."""
    from subshim.core.models import Artist

    return Artist(
        id="mock:artist:789",
        provider="mock",
        name="Test Artist",
        genres=["electronic", "ambient"],
        cover_url="https://example.com/artist.jpg",
        album_count=5,
        track_count=50,
    )


@pytest.fixture(scope="session")
def subsonic_responses() -> dict[str, dict[str, Any]]:
    """Realistic nested ``subsonic-response`` payloads (Navidrome 0.65.0)."""
    song: dict[str, Any] = {
        "id": "tr-1",
        "title": "Naima",
        "artist": "John Coltrane",
        "album": "Giant Steps",
        "albumArtist": "John Coltrane",
        "albumId": "al-2",
        "artistId": "ar-1",
        "track": 3,
        "year": 1960,
        "genre": "Jazz",
        "duration": 267,
        "bitRate": 320,
        "suffix": "mp3",
    }
    album: dict[str, Any] = {
        "id": "al-1",
        "name": "Blue Train",
        "artist": "John Coltrane",
        "artistId": "ar-1",
        "coverArt": "al-1",
        "songCount": 5,
        "duration": 2571,
        "year": 1957,
        "genre": "Jazz",
    }
    artist: dict[str, Any] = {"id": "ar-1", "name": "John Coltrane", "coverArt": "ar-1"}

    def response(container: str, body: dict[str, Any]) -> dict[str, Any]:
        payload = {"status": "ok", "version": "1.16.1", container: body}
        return {"subsonic-response": payload}

    responses = {
        "albumList2": response("albumList2", {"album": [album]}),
        "albumList": response("albumList", {"album": [album]}),
        "randomSongs": response("randomSongs", {"song": [song]}),
        "songsByGenre": response("songsByGenre", {"song": [song]}),
    }
    search_body = {"song": [song], "artist": [artist], "album": [album]}
    for key in ("searchResult3", "searchResult2", "searchResult"):
        responses[key] = response(key, search_body)
    return responses
