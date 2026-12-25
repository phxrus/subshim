"""Tests for metadata accuracy: file_size, bitrate/codec, backfill, overlay."""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import mutagen
import pytest
from smoke.make_fixture import flac_bytes
from test_search_fanout import FakeProvider

import subshim.core.config as config_module
from subshim.core.models import Quality, Track
from subshim.core.provider import MusicProvider, ProviderRegistry
from subshim.core.storage import TrackMapping
from subshim.core.tagging import read_audio_info
from subshim.services.library import LibraryService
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


def _valid_flac(total_samples: int = 44100 * 3) -> bytes:
    """A FLAC that mutagen can read (bitrate and duration are non-zero)."""
    data = bytearray(flac_bytes())
    data[8 + 13] = (data[8 + 13] & 0xF0) | ((total_samples >> 32) & 0x0F)
    data[8 + 14 : 8 + 18] = (total_samples & 0xFFFFFFFF).to_bytes(4, "big")
    return bytes(data)


def _mapping(
    external_id: str,
    *,
    local_path: str,
    file_size: int | None = None,
    bitrate: int | None = None,
    codec: str | None = None,
) -> TrackMapping:
    return TrackMapping(
        provider="mock",
        external_id=external_id,
        local_path=local_path,
        file_size=file_size,
        title="Song",
        artist="Artist",
        downloaded_quality="lossless",
        bitrate=bitrate,
        codec=codec,
        downloaded_at="2026-01-01T00:00:00Z",
    )


def test_read_audio_info_reads_real_bitrate_and_codec(tmp_path: Path) -> None:
    path = tmp_path / "song.flac"
    path.write_bytes(_valid_flac())

    info = read_audio_info(path)

    assert info is not None
    assert info.bitrate is not None and info.bitrate > 0
    assert info.codec == "flac"


def test_read_audio_info_returns_none_for_unreadable_file(tmp_path: Path) -> None:
    path = tmp_path / "not-audio.flac"
    path.write_bytes(b"not audio at all")

    assert read_audio_info(path) is None


def test_read_audio_info_returns_none_when_mutagen_returns_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mutagen, "File", lambda _path: None)

    assert read_audio_info(tmp_path / "song.xyz") is None


def test_read_audio_info_handles_invalid_bitrate_and_unknown_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class UnknownAudio:
        info = SimpleNamespace(bitrate=True)

    monkeypatch.setattr(mutagen, "File", lambda _path: UnknownAudio())

    info = read_audio_info(tmp_path / "song.xyz")

    assert info is not None
    assert info.bitrate is None
    assert info.codec == "xyz"


def test_read_audio_info_maps_mp4_codecs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class MP4:
        info = SimpleNamespace(bitrate=128000.5, codec="alac")

    monkeypatch.setattr(mutagen, "File", lambda _path: MP4())

    info = read_audio_info(tmp_path / "song.m4a")

    assert info is not None
    assert info.bitrate == 128000
    assert info.codec == "alac"


class _Handle:
    def __init__(self, data: bytes) -> None:
        self._data = data

    def __aiter__(self) -> AsyncIterator[bytes]:
        async def gen() -> AsyncIterator[bytes]:
            yield self._data

        return gen()

    async def close(self) -> None:
        return None


@pytest.fixture
async def download_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[
    tuple[config_module.Settings, SQLiteTrackIndex, StreamService, MagicMock], None
]:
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
        tagging={"enabled": True, "embed_cover": False, "cover_max_size": 1048576},  # type: ignore[arg-type]
        storage_mode="cache",
    )
    monkeypatch.setattr(config_module, "settings", settings)
    storage = SQLiteTrackIndex(settings.storage.sqlite_path)
    await storage.initialize()
    audio = _valid_flac()
    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"
    provider.get_track = AsyncMock(
        return_value=Track(
            id="mock:1",
            provider="mock",
            title="Title",
            artist="Artist",
            album="Album",
            bitrate=192000,
            codec="mp3",
        )
    )
    provider.open_stream = AsyncMock(return_value=_Handle(audio))
    provider.get_cover = AsyncMock(return_value=None)
    provider.close = AsyncMock()
    registry = ProviderRegistry()
    registry.register(provider)
    yield settings, storage, StreamService(registry, storage), provider
    await storage.close()


@pytest.mark.asyncio
async def test_download_records_file_size_and_real_bitrate_codec(
    download_env: tuple[
        config_module.Settings, SQLiteTrackIndex, StreamService, MagicMock
    ],
) -> None:
    settings, storage, service, _provider = download_env

    mapping = await service.download_track("mock:1", quality=Quality.LOSSLESS)

    final_path = Path(settings.download.downloads_dir) / "Artist" / "Title.flac"
    assert final_path.exists()
    info = read_audio_info(final_path)
    assert info is not None and info.bitrate is not None
    assert mapping.file_size == final_path.stat().st_size
    assert mapping.bitrate == info.bitrate
    assert mapping.bitrate != 192000
    assert mapping.codec == "flac"
    stored = await storage.get("mock", "1")
    assert stored is not None
    assert stored.file_size == mapping.file_size
    assert stored.bitrate == mapping.bitrate
    assert stored.codec == "flac"


@pytest.mark.asyncio
async def test_download_tolerates_stat_error_on_final_file(
    download_env: tuple[
        config_module.Settings, SQLiteTrackIndex, StreamService, MagicMock
    ],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, _storage, service, _provider = download_env
    final_path = Path(settings.download.downloads_dir) / "Artist" / "Title.flac"
    original_stat = Path.stat
    calls = {"failed": False}

    def flaky_stat(self: Path, *args: object, **kwargs: object) -> object:
        if self == final_path and not calls["failed"]:
            calls["failed"] = True
            raise OSError("file disappeared")
        return original_stat(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "stat", flaky_stat)

    mapping = await service.download_track("mock:1", quality=Quality.LOSSLESS)

    assert mapping.file_size is None
    assert mapping.codec == "flac"


@pytest.mark.asyncio
async def test_backfill_file_sizes_fills_null_and_stale_rows(tmp_path: Path) -> None:
    storage = SQLiteTrackIndex(str(tmp_path / "library.db"))
    await storage.initialize()
    persisted = tmp_path / "persisted"
    downloads = tmp_path / "downloads"
    (persisted / "Artist").mkdir(parents=True)
    (downloads / "Artist").mkdir(parents=True)
    persisted_file = persisted / "Artist" / "a.flac"
    persisted_file.write_bytes(b"a" * 100)
    downloads_file = downloads / "Artist" / "b.flac"
    downloads_file.write_bytes(b"b" * 200)
    await storage.upsert(_mapping("a", local_path="Artist/a.flac"))
    await storage.upsert(_mapping("b", local_path="Artist/b.flac", file_size=5))
    await storage.upsert(_mapping("missing", local_path="Artist/gone.flac"))
    await storage.upsert(_mapping("nolocal", local_path=""))

    updated, missing = await storage.backfill_file_sizes(persisted, downloads)

    assert (updated, missing) == (2, 2)
    row_a = await storage.get("mock", "a")
    row_b = await storage.get("mock", "b")
    row_missing = await storage.get("mock", "missing")
    row_nolocal = await storage.get("mock", "nolocal")
    assert row_a is not None and row_a.file_size == 100
    assert row_b is not None and row_b.file_size == 200
    assert row_missing is not None and row_missing.file_size is None
    assert row_nolocal is not None and row_nolocal.file_size is None
    assert await storage.backfill_file_sizes(persisted, downloads) == (0, 2)
    await storage.close()


@pytest.mark.asyncio
async def test_search_overlays_stored_file_facts(tmp_path: Path) -> None:
    storage = SQLiteTrackIndex(str(tmp_path / "library.db"))
    await storage.initialize()
    await storage.upsert(
        _mapping(
            "1",
            local_path="Artist/Song.flac",
            file_size=4242,
            bitrate=320000,
            codec="flac",
        )
    )
    claimed = Track(
        id="mock:1",
        provider="mock",
        title="Song",
        artist="Artist",
        bitrate=192000,
        codec="mp3",
        file_size=99999,
    )
    registry = ProviderRegistry()
    registry.register(FakeProvider("mock", tracks=[claimed]), search_target=True)
    library = LibraryService(registry, storage)

    results = await library.search("Song")
    assert len(results) == 1
    assert results[0].file_size == 4242
    assert results[0].bitrate == 320000
    assert results[0].codec == "flac"

    merged = await library.search_all("Song")
    assert len(merged.tracks) == 1
    assert merged.tracks[0].file_size == 4242
    assert merged.tracks[0].bitrate == 320000
    assert merged.tracks[0].codec == "flac"

    unmatched = await library._overlay_stored_facts(
        [Track(id="nocolon", provider="mock", title="x", artist="y")]
    )
    assert unmatched[0].id == "nocolon"
    await storage.close()
