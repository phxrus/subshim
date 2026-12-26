"""Tests for the album cover sidecar (1.6.0 B2).

Covers download and promotion flows: JPEG/PNG magic-byte detection, unknown
format skip, atomic temp+replace writes, no-overwrite of existing sidecars,
best-effort error isolation, default-off config, and size-limit semantics.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from structlog.testing import capture_logs

import subshim.core.config as config_module
from subshim.core.config import ClientConfig, DownloadConfig, Settings, UpstreamConfig
from subshim.core.models import Track
from subshim.core.provider import MusicProvider, ProviderRegistry
from subshim.core.storage import TrackIndex, TrackMapping
from subshim.services.cover_sidecar import write_cover_sidecar
from subshim.services.library import LibraryService
from subshim.services.stream import StreamService
from subshim.storage.sqlite import SQLiteTrackIndex

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 24
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24
GIF = b"GIF89a" + b"\x00" * 24
UNKNOWN = b"not-an-image-at-all"


def _audio(data: bytes) -> object:
    class _Handle:
        def __aiter__(self) -> AsyncIterator[bytes]:
            async def gen() -> AsyncIterator[bytes]:
                yield data

            return gen()

        async def close(self) -> None:
            return None

    return _Handle()


def _clear_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("SUBSHIM_"):
            monkeypatch.delenv(key, raising=False)


def test_write_cover_sidecar_config_default_off_and_env_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_env(monkeypatch)
    upstreams = [UpstreamConfig(name="test", type="local", default=True, priority=10)]
    clients = [ClientConfig(username="u", password="p")]
    default = Settings(upstreams=upstreams, clients=clients)
    assert default.tagging.write_cover_sidecar is False
    monkeypatch.setenv("SUBSHIM_TAGGING__WRITE_COVER_SIDECAR", "true")
    enabled = Settings(upstreams=upstreams, clients=clients)
    assert enabled.tagging.write_cover_sidecar is True


@pytest.fixture
async def env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[Settings, MagicMock, StreamService, SQLiteTrackIndex]]:
    _clear_env(monkeypatch)
    settings = config_module.Settings(
        upstreams=[{"name": "test", "type": "local", "default": True}],  # type: ignore[list-item]
        clients=[{"username": "u", "password": "p"}],  # type: ignore[list-item]
        storage={
            "sqlite_path": str(tmp_path / "library.db"),
            "cover_cache_dir": "",
        },  # type: ignore[arg-type]
        download={
            "downloads_dir": str(tmp_path / "downloads"),
            "persisted_dir": str(tmp_path / "persisted"),
            "enabled": False,
        },  # type: ignore[arg-type]
        path_template="{artist}/{title}",
        tagging={
            "enabled": False,
            "embed_cover": False,
            "write_cover_sidecar": True,
            "cover_max_size": 1048576,
        },  # type: ignore[arg-type]
        storage_mode="cache",
    )
    monkeypatch.setattr(config_module, "settings", settings)
    storage = SQLiteTrackIndex(settings.storage.sqlite_path)
    await storage.initialize()
    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"
    provider.get_track = AsyncMock(
        return_value=Track(
            id="mock:1",
            provider="mock",
            title="Title",
            artist="Artist",
            album="Album",
            cover_url="cov1",
        )
    )
    provider.open_stream = AsyncMock(return_value=_audio(b"audio"))
    provider.get_cover = AsyncMock(return_value=JPEG)
    provider.close = AsyncMock()
    registry = ProviderRegistry()
    registry.register(provider)
    yield settings, provider, StreamService(registry, storage), storage
    await storage.close()


async def _download(
    env: tuple[Settings, MagicMock, StreamService, SQLiteTrackIndex],
) -> Path:
    settings, _provider, service, _storage = env
    result = await service.download_track("mock:1")
    return Path(settings.download.downloads_dir) / (result.local_path or "")


def _tmp_files(directory: Path) -> list[Path]:
    return [p for p in directory.iterdir() if p.name.endswith(".tmp")]


async def test_download_writes_jpeg_cover_sidecar_atomically(
    env: tuple[Settings, MagicMock, StreamService, SQLiteTrackIndex],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    audio = await _download(env)
    sidecar = audio.parent / "cover.jpg"
    assert sidecar.read_bytes() == JPEG
    assert not (audio.parent / "cover.png").exists()
    assert _tmp_files(audio.parent) == []


async def test_cover_sidecar_written_from_magic_bytes_not_extension(
    env: tuple[Settings, MagicMock, StreamService, SQLiteTrackIndex],
) -> None:
    _settings, provider, _service, _storage = env
    provider.get_cover = AsyncMock(return_value=PNG)
    audio = await _download(env)
    assert (audio.parent / "cover.png").read_bytes() == PNG
    assert not (audio.parent / "cover.jpg").exists()


@pytest.mark.parametrize("payload", [GIF, UNKNOWN])
async def test_unsupported_cover_format_is_skipped(
    env: tuple[Settings, MagicMock, StreamService, SQLiteTrackIndex],
    payload: bytes,
) -> None:
    _settings, provider, _service, _storage = env
    provider.get_cover = AsyncMock(return_value=payload)
    audio = await _download(env)
    assert audio.is_file()
    assert not (audio.parent / "cover.jpg").exists()
    assert not (audio.parent / "cover.png").exists()
    assert _tmp_files(audio.parent) == []


async def test_default_off_writes_no_sidecar(
    env: tuple[Settings, MagicMock, StreamService, SQLiteTrackIndex],
) -> None:
    settings, provider, _service, _storage = env
    settings.tagging.write_cover_sidecar = False
    audio = await _download(env)
    assert audio.is_file()
    assert not (audio.parent / "cover.jpg").exists()
    assert not (audio.parent / "cover.png").exists()
    provider.get_cover.assert_not_called()


async def test_existing_different_cover_is_not_overwritten(
    env: tuple[Settings, MagicMock, StreamService, SQLiteTrackIndex],
) -> None:
    settings, _provider, _service, _storage = env
    album_dir = Path(settings.download.downloads_dir) / "Artist"
    album_dir.mkdir(parents=True)
    existing = album_dir / "cover.jpg"
    existing.write_bytes(b"OLD-COVER")
    audio = await _download(env)
    assert audio.is_file()
    assert existing.read_bytes() == b"OLD-COVER"
    assert _tmp_files(album_dir) == []


async def test_existing_png_sidecar_blocks_new_jpeg_sidecar(
    env: tuple[Settings, MagicMock, StreamService, SQLiteTrackIndex],
) -> None:
    settings, _provider, _service, _storage = env
    album_dir = Path(settings.download.downloads_dir) / "Artist"
    album_dir.mkdir(parents=True)
    existing = album_dir / "cover.png"
    existing.write_bytes(b"OLD-PNG")
    await _download(env)
    assert existing.read_bytes() == b"OLD-PNG"
    assert not (album_dir / "cover.jpg").exists()


async def test_cover_sidecar_write_error_does_not_fail_download(
    env: tuple[Settings, MagicMock, StreamService, SQLiteTrackIndex],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, _provider, service, storage = env
    real_replace = os.replace

    def failing_replace(
        src: str | os.PathLike[str], dst: str | os.PathLike[str]
    ) -> None:
        if Path(src).name.startswith(".cover."):
            raise OSError("disk full")
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", failing_replace)
    with capture_logs() as events:
        audio = await _download(env)
    assert audio.is_file()
    assert not (audio.parent / "cover.jpg").exists()
    assert _tmp_files(audio.parent) == []
    assert any(event["event"] == "cover_sidecar_write_failed" for event in events)
    stored = await storage.get("mock", "1")
    assert stored is not None
    assert Path(settings.download.downloads_dir, stored.local_path or "").is_file()


async def test_cover_fetch_error_does_not_fail_download(
    env: tuple[Settings, MagicMock, StreamService, SQLiteTrackIndex],
) -> None:
    _settings, provider, _service, _storage = env
    provider.get_cover = AsyncMock(side_effect=RuntimeError("cover down"))
    with capture_logs() as events:
        audio = await _download(env)
    assert audio.is_file()
    assert not (audio.parent / "cover.jpg").exists()
    assert any(event["event"] == "cover_fetch_failed" for event in events)


@pytest.mark.parametrize("limit", [0, -1])
async def test_zero_or_negative_cover_max_size_skips_sidecar_safely(
    env: tuple[Settings, MagicMock, StreamService, SQLiteTrackIndex],
    limit: int,
) -> None:
    settings, _provider, _service, _storage = env
    settings.tagging.cover_max_size = limit
    audio = await _download(env)
    assert audio.is_file()
    assert not (audio.parent / "cover.jpg").exists()


async def test_oversized_cover_is_skipped_for_sidecar(
    env: tuple[Settings, MagicMock, StreamService, SQLiteTrackIndex],
) -> None:
    settings, _provider, _service, _storage = env
    settings.tagging.cover_max_size = len(JPEG) - 1
    audio = await _download(env)
    assert audio.is_file()
    assert not (audio.parent / "cover.jpg").exists()


async def test_cover_sidecar_uses_same_directory_temp_then_replace(
    env: tuple[Settings, MagicMock, StreamService, SQLiteTrackIndex],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_replace = os.replace
    seen: list[tuple[Path, Path, bytes]] = []

    def spy_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        src_path = Path(src)
        if src_path.name.startswith(".cover."):
            seen.append((src_path, Path(dst), src_path.read_bytes()))
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", spy_replace)
    audio = await _download(env)
    assert len(seen) == 1
    tmp_path, target, data = seen[0]
    assert tmp_path.parent == audio.parent
    assert target == audio.parent / "cover.jpg"
    assert data == JPEG
    assert not tmp_path.exists()


async def test_write_cover_sidecar_ignores_none_payload(tmp_path: Path) -> None:
    audio = tmp_path / "track.mp3"
    audio.write_bytes(b"audio")
    assert (
        await write_cover_sidecar(
            audio, None, cover_max_size=100, provider="mock", external_id="1"
        )
        is None
    )
    assert not (tmp_path / "cover.jpg").exists()


def _mapping(
    *,
    local_path: str = "a/b.flac",
    cover_url: str | None = "cov1",
    external_id: str = "1",
) -> TrackMapping:
    return TrackMapping(
        provider="mock",
        external_id=external_id,
        local_path=local_path,
        state="tmp",
        starred=True,
        rating=0,
        cover_url=cover_url,
        downloaded_at="2026-01-01T00:00:00Z",
    )


def _promote_settings(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    write_sidecar: bool,
    cover_max_size: int = 1048576,
) -> Settings:
    _clear_env(monkeypatch)
    settings = Settings(
        download=DownloadConfig(
            downloads_dir=str(tmp_path / "downloads"),
            persisted_dir=str(tmp_path / "persisted"),
        ),
        upstreams=[
            UpstreamConfig(name="test", type="local", default=True, priority=10)
        ],
        clients=[ClientConfig(username="u", password="p")],
        tagging={
            "enabled": False,
            "write_cover_sidecar": write_sidecar,
            "cover_max_size": cover_max_size,
        },  # type: ignore[arg-type]
    )
    monkeypatch.setattr(config_module, "settings", settings)
    return settings


def _promote_storage(mapping: TrackMapping) -> AsyncMock:
    storage = AsyncMock(spec=TrackIndex)
    storage.get = AsyncMock(return_value=mapping)
    storage.upsert = AsyncMock()
    return storage


def _promote_service(
    storage: AsyncMock, provider: MagicMock | None = None
) -> LibraryService:
    if provider is None:
        registry: Any = MagicMock()
        registry.get = MagicMock(return_value=None)
    else:
        registry = ProviderRegistry()
        registry.register(provider)
    return LibraryService(provider_registry=registry, storage=storage)


async def _promote_source(tmp_path: Path, *, sidecar_name: str | None = None) -> Path:
    src = tmp_path / "downloads" / "a" / "b.flac"
    src.parent.mkdir(parents=True)
    src.write_bytes(b"audio")
    if sidecar_name is not None:
        (src.parent / sidecar_name).write_bytes(JPEG)
    return src


@pytest.mark.asyncio
async def test_promotion_copies_existing_sidecar_next_to_persisted_audio(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _promote_settings(monkeypatch, tmp_path, write_sidecar=True)
    mapping = _mapping()
    storage = _promote_storage(mapping)
    await _promote_source(tmp_path, sidecar_name="cover.jpg")

    await _promote_service(storage).promote_if_needed("mock", "1")

    dst = tmp_path / "persisted" / "a" / "b.flac"
    assert dst.is_file()
    assert (dst.parent / "cover.jpg").read_bytes() == JPEG
    assert (tmp_path / "downloads" / "a" / "cover.jpg").is_file()
    assert mapping.state == "persisted"


@pytest.mark.asyncio
async def test_promotion_fetches_cover_from_provider_with_png_magic(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _promote_settings(monkeypatch, tmp_path, write_sidecar=True)
    mapping = _mapping(cover_url="cov1")
    storage = _promote_storage(mapping)
    await _promote_source(tmp_path)
    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"
    provider.get_cover = AsyncMock(return_value=PNG)
    provider.close = AsyncMock()

    await _promote_service(storage, provider).promote_if_needed("mock", "1")

    sidecar = tmp_path / "persisted" / "a" / "cover.png"
    assert sidecar.read_bytes() == PNG
    assert not (sidecar.parent / "cover.jpg").exists()
    provider.get_cover.assert_awaited_once_with("cov1")


@pytest.mark.asyncio
async def test_promotion_resolves_canonical_cover_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _promote_settings(monkeypatch, tmp_path, write_sidecar=True)
    mapping = _mapping(cover_url=None, external_id="song:abc")
    storage = _promote_storage(mapping)
    await _promote_source(tmp_path)
    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"
    provider.get_track = AsyncMock(return_value=SimpleNamespace(cover_url="mock:cov9"))
    provider.get_cover = AsyncMock(return_value=JPEG)
    provider.close = AsyncMock()

    await _promote_service(storage, provider).promote_if_needed("mock", "song:abc")

    assert (tmp_path / "persisted" / "a" / "cover.jpg").read_bytes() == JPEG
    provider.get_track.assert_awaited_once_with("abc")
    provider.get_cover.assert_awaited_once_with("cov9")


@pytest.mark.asyncio
async def test_promotion_existing_cover_not_overwritten(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _promote_settings(monkeypatch, tmp_path, write_sidecar=True)
    mapping = _mapping()
    storage = _promote_storage(mapping)
    await _promote_source(tmp_path, sidecar_name="cover.jpg")
    persisted_album = tmp_path / "persisted" / "a"
    persisted_album.mkdir(parents=True)
    existing = persisted_album / "cover.jpg"
    existing.write_bytes(b"OLD")

    await _promote_service(storage).promote_if_needed("mock", "1")

    assert existing.read_bytes() == b"OLD"


@pytest.mark.asyncio
async def test_promotion_write_error_does_not_fail_promotion(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _promote_settings(monkeypatch, tmp_path, write_sidecar=True)
    mapping = _mapping()
    storage = _promote_storage(mapping)
    await _promote_source(tmp_path, sidecar_name="cover.jpg")
    real_replace = os.replace

    def failing_replace(
        src: str | os.PathLike[str], dst: str | os.PathLike[str]
    ) -> None:
        if Path(src).name.startswith(".cover."):
            raise OSError("disk full")
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", failing_replace)
    with capture_logs() as events:
        await _promote_service(storage).promote_if_needed("mock", "1")

    dst = tmp_path / "persisted" / "a" / "b.flac"
    assert dst.is_file()
    assert not (dst.parent / "cover.jpg").exists()
    assert mapping.state == "persisted"
    storage.upsert.assert_awaited_once_with(mapping)
    assert any(event["event"] == "cover_sidecar_write_failed" for event in events)


@pytest.mark.asyncio
async def test_promotion_fetch_error_does_not_fail_promotion(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _promote_settings(monkeypatch, tmp_path, write_sidecar=True)
    mapping = _mapping()
    storage = _promote_storage(mapping)
    await _promote_source(tmp_path)
    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"
    provider.get_cover = AsyncMock(side_effect=RuntimeError("cover down"))
    provider.close = AsyncMock()

    with capture_logs() as events:
        await _promote_service(storage, provider).promote_if_needed("mock", "1")

    dst = tmp_path / "persisted" / "a" / "b.flac"
    assert dst.is_file()
    assert not (dst.parent / "cover.jpg").exists()
    assert mapping.state == "persisted"
    assert any(event["event"] == "cover_sidecar_write_failed" for event in events)


@pytest.mark.asyncio
async def test_promotion_default_off_writes_no_sidecar(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _promote_settings(monkeypatch, tmp_path, write_sidecar=False)
    mapping = _mapping()
    storage = _promote_storage(mapping)
    await _promote_source(tmp_path, sidecar_name="cover.jpg")

    await _promote_service(storage).promote_if_needed("mock", "1")

    dst = tmp_path / "persisted" / "a" / "b.flac"
    assert dst.is_file()
    assert not (dst.parent / "cover.jpg").exists()


@pytest.mark.asyncio
async def test_promotion_without_provider_or_source_sidecar_is_noop(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _promote_settings(monkeypatch, tmp_path, write_sidecar=True)
    mapping = _mapping()
    storage = _promote_storage(mapping)
    await _promote_source(tmp_path)

    await _promote_service(storage).promote_if_needed("mock", "1")

    dst = tmp_path / "persisted" / "a" / "b.flac"
    assert dst.is_file()
    assert not (dst.parent / "cover.jpg").exists()


@pytest.mark.asyncio
async def test_promotion_zero_size_limit_is_safe(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _promote_settings(monkeypatch, tmp_path, write_sidecar=True, cover_max_size=0)
    mapping = _mapping()
    storage = _promote_storage(mapping)
    await _promote_source(tmp_path, sidecar_name="cover.jpg")

    await _promote_service(storage).promote_if_needed("mock", "1")

    dst = tmp_path / "persisted" / "a" / "b.flac"
    assert dst.is_file()
    assert not (dst.parent / "cover.jpg").exists()
