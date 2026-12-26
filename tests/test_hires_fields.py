"""Tests for local/cached hi-res song fields (1.6.0 B1)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import mutagen
import pytest
from fastapi.testclient import TestClient
from smoke.make_fixture import flac_bytes

import subshim.api.main as main_module
import subshim.services.library as library_module
from subshim.api.auth import get_current_client
from subshim.api.main import get_app
from subshim.core.models import HiresInfo, Track
from subshim.core.provider import MusicProvider, ProviderRegistry
from subshim.core.storage import TrackMapping
from subshim.core.tagging import AudioFileInfo, read_audio_info
from subshim.providers.local.provider import LocalProvider
from subshim.services.library import LibraryService
from subshim.storage.sqlite import SQLiteTrackIndex


def _flac_audio(
    *,
    sample_rate: int = 44100,
    channels: int = 2,
    bits_per_sample: int = 16,
) -> bytes:
    data = bytearray(flac_bytes())
    data[8 + 10 : 8 + 12] = (sample_rate >> 4).to_bytes(2, "big")
    data[8 + 12] = (
        ((sample_rate & 0xF) << 4)
        | ((channels - 1) << 1)
        | (((bits_per_sample - 1) >> 4) & 1)
    )
    data[8 + 13] = ((bits_per_sample - 1) & 0xF) << 4
    data[8 + 14 : 8 + 18] = (0).to_bytes(4, "big")
    return bytes(data)


def _mp3_audio() -> bytes:
    """A minimal readable MPEG1 Layer III stream (128 kbps, 44.1 kHz, stereo)."""
    frame = bytes([0xFF, 0xFB, 0x90, 0x00]) + b"\x00" * 413
    return frame * 10


def test_read_audio_info_flac_hires_fields(tmp_path: Path) -> None:
    path = tmp_path / "hires.flac"
    path.write_bytes(_flac_audio(sample_rate=96000, channels=2, bits_per_sample=24))

    info = read_audio_info(path)

    assert info is not None
    assert info.bit_depth == 24
    assert info.sampling_rate == 96000
    assert info.channel_count == 2


def test_read_audio_info_mp3_stream_fields(tmp_path: Path) -> None:
    path = tmp_path / "song.mp3"
    path.write_bytes(_mp3_audio())

    info = read_audio_info(path)

    assert info is not None
    assert info.bit_depth is None
    assert info.sampling_rate == 44100
    assert info.channel_count == 2


def test_read_audio_info_rejects_invalid_stream_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = SimpleNamespace(
        info=SimpleNamespace(
            bitrate=128000,
            bits_per_sample=True,
            sample_rate=-44100,
            channels=0,
        )
    )
    monkeypatch.setattr(mutagen, "File", lambda _path: fake)

    info = read_audio_info(tmp_path / "song.xyz")

    assert info is not None
    assert info.bit_depth is None
    assert info.sampling_rate is None
    assert info.channel_count is None


def test_read_audio_info_accepts_alternative_field_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = SimpleNamespace(
        info=SimpleNamespace(
            bitrate=1000000,
            bit_depth=16,
            sampling_rate=48000,
            channel_count=2,
        )
    )
    monkeypatch.setattr(mutagen, "File", lambda _path: fake)

    info = read_audio_info(tmp_path / "song.xyz")

    assert info is not None
    assert (info.bit_depth, info.sampling_rate, info.channel_count) == (
        16,
        48000,
        2,
    )


async def test_library_hires_for_cached_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = SQLiteTrackIndex(str(tmp_path / "library.db"))
    await storage.initialize()
    downloads = tmp_path / "downloads"
    persisted = tmp_path / "persisted"
    downloads.mkdir()
    persisted.mkdir()
    cached = downloads / "Artist" / "cached.flac"
    cached.parent.mkdir(parents=True)
    cached.write_bytes(_flac_audio(sample_rate=96000, bits_per_sample=24))
    await storage.upsert(
        TrackMapping(
            provider="mock",
            external_id="123",
            local_path="Artist/cached.flac",
            title="Cached",
            artist="Artist",
            downloaded_quality="lossless",
            downloaded_at="2026-01-01T00:00:00Z",
        )
    )
    settings = SimpleNamespace(
        download=SimpleNamespace(
            persisted_dir=str(persisted), downloads_dir=str(downloads)
        )
    )
    monkeypatch.setattr(library_module, "get_settings", lambda: settings)
    library = LibraryService(ProviderRegistry(), storage)
    track = Track(id="mock:123", provider="mock", title="Cached", artist="Artist")

    result = await library.get_hires_info([track])

    assert result == {
        "mock:123": HiresInfo(bit_depth=24, sampling_rate=96000, channel_count=2)
    }
    await storage.close()


async def test_library_hires_for_track_local_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = SQLiteTrackIndex(str(tmp_path / "library.db"))
    await storage.initialize()
    downloads = tmp_path / "downloads"
    persisted = tmp_path / "persisted"
    downloads.mkdir()
    persisted.mkdir()
    persisted_file = persisted / "song.flac"
    persisted_file.write_bytes(_flac_audio(sample_rate=48000, bits_per_sample=24))
    settings = SimpleNamespace(
        download=SimpleNamespace(
            persisted_dir=str(persisted), downloads_dir=str(downloads)
        )
    )
    monkeypatch.setattr(library_module, "get_settings", lambda: settings)
    library = LibraryService(ProviderRegistry(), storage)
    track = Track(
        id="mock:1",
        provider="mock",
        title="Local",
        artist="Artist",
        local_path="song.flac",
    )

    result = await library.get_hires_info([track])

    assert result == {
        "mock:1": HiresInfo(bit_depth=24, sampling_rate=48000, channel_count=2)
    }
    await storage.close()


async def test_library_hires_omits_unknown_and_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = SQLiteTrackIndex(str(tmp_path / "library.db"))
    await storage.initialize()
    library = LibraryService(ProviderRegistry(), storage)
    settings = SimpleNamespace(
        download=SimpleNamespace(
            persisted_dir=str(tmp_path), downloads_dir=str(tmp_path)
        )
    )
    monkeypatch.setattr(library_module, "get_settings", lambda: settings)
    missing = Track(id="mock:missing", provider="mock", title="Missing", artist="A")
    nocolon = Track(id="nocolon", provider="mock", title="No colon", artist="A")
    assert await library.get_hires_info([]) == {}
    assert await library.get_hires_info([missing]) == {}
    assert await library.get_hires_info([nocolon]) == {}

    broken = tmp_path / "broken.flac"
    broken.write_bytes(b"not audio")
    broken_track = Track(
        id="mock:broken",
        provider="mock",
        title="Broken",
        artist="A",
        local_path="broken.flac",
    )
    assert await library.get_hires_info([broken_track]) == {}

    only_codec = tmp_path / "codec.flac"
    only_codec.write_bytes(b"x")
    monkeypatch.setattr(
        library_module,
        "read_audio_info",
        lambda _path: AudioFileInfo(bitrate=123, codec="flac"),
    )
    codec_track = Track(
        id="mock:codec",
        provider="mock",
        title="Codec",
        artist="A",
        local_path="codec.flac",
    )
    assert await library.get_hires_info([codec_track]) == {}
    await storage.close()


class _RaisingPathProvider(MusicProvider):
    id = "raising"
    name = "Raising"

    def resolve_audio_path(self, _track_id: str) -> Path | None:
        raise RuntimeError("bad path")

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> Any:
        raise NotImplementedError


async def test_library_hires_path_resolver_failure_omits_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = SQLiteTrackIndex(str(tmp_path / "library.db"))
    await storage.initialize()
    registry = ProviderRegistry()
    registry.register(_RaisingPathProvider())
    monkeypatch.setattr(
        library_module,
        "get_settings",
        lambda: SimpleNamespace(
            download=SimpleNamespace(
                persisted_dir=str(tmp_path), downloads_dir=str(tmp_path)
            )
        ),
    )
    library = LibraryService(registry, storage)
    track = Track(
        id="raising:1",
        provider="raising",
        title="Track",
        artist="Artist",
    )

    assert await library.get_hires_info([track]) == {}
    await storage.close()


def test_local_provider_resolve_audio_path_guard(tmp_path: Path) -> None:
    music = tmp_path / "music"
    music.mkdir()
    (music / "song.flac").write_bytes(b"x")
    provider = LocalProvider({"url": str(music)})
    assert provider.resolve_audio_path("local:song.flac") == music / "song.flac"
    assert provider.resolve_audio_path("local:missing.flac") is None
    assert provider.resolve_audio_path("local:../escape.flac") is None


@pytest.fixture
def local_music_root(tmp_path: Path) -> Path:
    root = tmp_path / "music"
    album = root / "Fake Artist" / "Fake Album"
    album.mkdir(parents=True)
    (album / "01 - Fake Song.flac").write_bytes(
        _flac_audio(sample_rate=96000, channels=2, bits_per_sample=24)
    )
    (album / "02 - MP3 Song.mp3").write_bytes(_mp3_audio())
    (album / "03 - Broken.flac").write_bytes(b"not audio")
    return root


@pytest.fixture
def local_client(local_music_root: Path, api_storage: SQLiteTrackIndex) -> Any:
    registry = ProviderRegistry()
    registry.register(LocalProvider({"url": str(local_music_root)}), default=True)
    old_values = (
        main_module._provider_registry,
        main_module._storage,
        main_module._library_service,
        main_module._stream_service,
    )
    main_module._provider_registry = registry
    main_module._storage = api_storage
    main_module._library_service = LibraryService(registry, api_storage)
    main_module._stream_service = None
    app = get_app()
    app.dependency_overrides[get_current_client] = lambda: "testuser"
    try:
        with TestClient(app) as client:
            yield client
    finally:
        app.dependency_overrides.pop(get_current_client, None)
        (
            main_module._provider_registry,
            main_module._storage,
            main_module._library_service,
            main_module._stream_service,
        ) = old_values


def test_api_song_responses_include_hires_fields(local_client: TestClient) -> None:
    flac_id = "local:Fake Artist/Fake Album/01 - Fake Song.flac"
    song = local_client.get("/rest/getSong", params={"id": flac_id}).json()
    song_payload = song["subsonic-response"]["song"]
    assert song_payload["bitDepth"] == 24
    assert song_payload["samplingRate"] == 96000
    assert song_payload["channelCount"] == 2

    search = local_client.get("/rest/search3", params={"query": "Fake Song"}).json()
    search_song = search["subsonic-response"]["searchResult3"]["song"][0]
    assert search_song["id"] == flac_id
    assert search_song["bitDepth"] == 24
    assert search_song["samplingRate"] == 96000
    assert search_song["channelCount"] == 2

    album_id = "local:album:Fake Artist/Fake Album"
    album = local_client.get("/rest/getAlbum", params={"id": album_id}).json()
    album_song = next(
        s for s in album["subsonic-response"]["album"]["song"] if s["id"] == flac_id
    )
    assert album_song["bitDepth"] == 24

    directory = local_client.get(
        "/rest/getMusicDirectory", params={"id": album_id}
    ).json()
    directory_song = next(
        s
        for s in directory["subsonic-response"]["directory"]["child"]
        if s["id"] == flac_id
    )
    assert directory_song["bitDepth"] == 24
    assert directory_song["samplingRate"] == 96000
    assert directory_song["channelCount"] == 2


def test_api_song_omits_unknown_hires_fields(local_client: TestClient) -> None:
    mp3_id = "local:Fake Artist/Fake Album/02 - MP3 Song.mp3"
    mp3 = local_client.get("/rest/getSong", params={"id": mp3_id}).json()
    mp3_song = mp3["subsonic-response"]["song"]
    assert mp3_song["samplingRate"] == 44100
    assert mp3_song["channelCount"] == 2
    assert "bitDepth" not in mp3_song

    broken_id = "local:Fake Artist/Fake Album/03 - Broken.flac"
    broken = local_client.get("/rest/getSong", params={"id": broken_id}).json()
    broken_song = broken["subsonic-response"]["song"]
    assert "bitDepth" not in broken_song
    assert "samplingRate" not in broken_song
    assert "channelCount" not in broken_song

    xml = local_client.get("/rest/getSong", params={"id": broken_id, "f": "xml"})
    assert xml.status_code == 200
    assert "bitDepth" not in xml.text
    assert "samplingRate" not in xml.text
    assert "channelCount" not in xml.text
