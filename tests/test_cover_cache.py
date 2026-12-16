"""Tests for the on-disk cover cache in StreamService.get_cover."""

from __future__ import annotations

import hashlib
from collections.abc import AsyncGenerator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

import subshim.core.config as config_module
from subshim.core.media import guess_image_content_type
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

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 12
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


def _make_provider(provider_id: str, cover: bytes) -> MagicMock:
    provider = MagicMock(spec=MusicProvider)
    provider.id = provider_id
    provider.get_cover = AsyncMock(return_value=cover)
    provider.close = AsyncMock()
    return provider


@pytest.fixture
async def env_cover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[
    tuple[
        config_module.Settings,
        SQLiteTrackIndex,
        dict[str, MagicMock],
        StreamService,
    ],
    None,
]:
    """Isolated settings/storage/service with two fake providers."""
    for name in _NO_ENV:
        monkeypatch.delenv(name, raising=False)
    settings = config_module.Settings(
        upstreams=[{"name": "a", "type": "local", "default": True}],  # type: ignore[list-item]
        clients=[{"username": "u", "password": "p"}],  # type: ignore[list-item]
        storage={
            "sqlite_path": str(tmp_path / "library.db"),
            "cover_cache_dir": str(tmp_path / "covers"),
        },  # type: ignore[arg-type]
        download={
            "downloads_dir": str(tmp_path / "downloads"),
            "persisted_dir": str(tmp_path / "persisted"),
        },  # type: ignore[arg-type]
        path_template="{artist}/{title}",
    )
    monkeypatch.setattr(config_module, "settings", settings)

    storage = SQLiteTrackIndex(settings.storage.sqlite_path)
    await storage.initialize()

    providers = {
        "a": _make_provider("a", JPEG),
        "b": _make_provider("b", PNG),
    }
    registry = ProviderRegistry()
    for provider in providers.values():
        registry.register(provider)

    yield settings, storage, providers, StreamService(registry, storage)
    await storage.close()


def _hash(cover_id: str) -> str:
    return hashlib.sha256(cover_id.encode()).hexdigest()[:32]


@pytest.mark.asyncio
async def test_miss_fetches_and_writes_file_and_row(
    env_cover: tuple[
        config_module.Settings,
        SQLiteTrackIndex,
        dict[str, MagicMock],
        StreamService,
    ],
) -> None:
    settings, storage, providers, service = env_cover
    data = await service.get_cover("a:1")
    assert data == JPEG
    providers["a"].get_cover.assert_awaited_once_with("1")

    h = _hash("a:1")
    expected = Path(settings.storage.cover_cache_dir) / h[:2] / h
    assert expected.is_file()
    assert expected.read_bytes() == JPEG
    assert await storage.cover_get(h) == str(expected.resolve())
    assert await storage.cover_total_size() == len(JPEG)


@pytest.mark.asyncio
async def test_miss_provider_returns_none_skips_cache(
    env_cover: tuple[
        config_module.Settings,
        SQLiteTrackIndex,
        dict[str, MagicMock],
        StreamService,
    ],
) -> None:
    """get_cover returns None when the provider reports no cover; nothing cached."""
    settings, storage, providers, service = env_cover
    providers["a"].get_cover.return_value = None
    data = await service.get_cover("a:no-cover")
    assert data is None
    providers["a"].get_cover.assert_awaited_once_with("no-cover")
    # Nothing written to disk or storage for a missing cover
    h = _hash("a:no-cover")
    assert not (Path(settings.storage.cover_cache_dir) / h[:2] / h).is_file()
    assert await storage.cover_get(h) is None


@pytest.mark.asyncio
async def test_hit_does_not_call_provider(
    env_cover: tuple[
        config_module.Settings,
        SQLiteTrackIndex,
        dict[str, MagicMock],
        StreamService,
    ],
) -> None:
    _settings, _storage, providers, service = env_cover
    first = await service.get_cover("a:1")
    second = await service.get_cover("a:1")
    assert first == second == JPEG
    assert providers["a"].get_cover.await_count == 1


@pytest.mark.asyncio
async def test_missing_file_invalidates_row(
    env_cover: tuple[
        config_module.Settings,
        SQLiteTrackIndex,
        dict[str, MagicMock],
        StreamService,
    ],
) -> None:
    settings, storage, providers, service = env_cover
    await service.get_cover("a:1")
    h = _hash("a:1")
    path = Path(settings.storage.cover_cache_dir) / h[:2] / h
    path.unlink()

    data = await service.get_cover("a:1")
    assert data == JPEG
    assert providers["a"].get_cover.await_count == 2
    # The entry was recreated by a fresh miss, the file is back in place
    assert await storage.cover_get(h) == str(path.resolve())
    assert path.is_file()


@pytest.mark.asyncio
async def test_two_providers_same_external_id_do_not_share_entry(
    env_cover: tuple[
        config_module.Settings,
        SQLiteTrackIndex,
        dict[str, MagicMock],
        StreamService,
    ],
) -> None:
    settings, storage, _providers, service = env_cover
    a = await service.get_cover("a:1")
    b = await service.get_cover("b:1")
    assert a == JPEG
    assert b == PNG
    assert _hash("a:1") != _hash("b:1")

    covers = Path(settings.storage.cover_cache_dir)
    ha, hb = _hash("a:1"), _hash("b:1")
    assert (covers / ha[:2] / ha).read_bytes() == JPEG
    assert (covers / hb[:2] / hb).read_bytes() == PNG
    assert await storage.cover_total_size() == len(JPEG) + len(PNG)


@pytest.mark.asyncio
async def test_limit_evicts_oldest_file(
    env_cover: tuple[
        config_module.Settings,
        SQLiteTrackIndex,
        dict[str, MagicMock],
        StreamService,
    ],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, storage, providers, service = env_cover
    monkeypatch.setattr(settings.storage, "cover_cache_max_size", 1000)

    blobs = {i: bytes([i]) * 500 for i in range(1, 4)}
    providers["a"].get_cover.side_effect = lambda ext: blobs[int(ext)]

    for i in (1, 2, 3):
        await service.get_cover(f"a:{i}")

    covers = Path(settings.storage.cover_cache_dir)
    h1, h2, h3 = (_hash(f"a:{i}") for i in (1, 2, 3))
    assert not (covers / h1[:2] / h1).exists()
    assert (covers / h2[:2] / h2).is_file()
    assert (covers / h3[:2] / h3).is_file()
    assert await storage.cover_total_size() == 1000
    assert await storage.cover_get(h1) is None


@pytest.mark.asyncio
async def test_hit_updates_accessed_and_protects_from_eviction(
    env_cover: tuple[
        config_module.Settings,
        SQLiteTrackIndex,
        dict[str, MagicMock],
        StreamService,
    ],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, _storage, providers, service = env_cover
    monkeypatch.setattr(settings.storage, "cover_cache_max_size", 1000)
    blobs = {i: bytes([i]) * 500 for i in range(1, 4)}
    providers["a"].get_cover.side_effect = lambda ext: blobs[int(ext)]

    await service.get_cover("a:1")
    await service.get_cover("a:2")
    await service.get_cover("a:1")  # hit: 1 becomes the newest
    await service.get_cover("a:3")  # evicts LRU = 2

    covers = Path(settings.storage.cover_cache_dir)
    h1, h2, h3 = (_hash(f"a:{i}") for i in (1, 2, 3))
    assert (covers / h1[:2] / h1).is_file()
    assert not (covers / h2[:2] / h2).exists()
    assert (covers / h3[:2] / h3).is_file()


@pytest.mark.asyncio
async def test_cover_larger_than_limit_not_cached(
    env_cover: tuple[
        config_module.Settings,
        SQLiteTrackIndex,
        dict[str, MagicMock],
        StreamService,
    ],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, storage, providers, service = env_cover
    monkeypatch.setattr(settings.storage, "cover_cache_max_size", 100)
    big = b"\xff\xd8" + b"\x00" * 500
    providers["a"].get_cover.return_value = big

    data = await service.get_cover("a:big")
    assert data == big
    assert await storage.cover_total_size() == 0
    assert await storage.cover_get(_hash("a:big")) is None
    covers = Path(settings.storage.cover_cache_dir)
    assert not covers.exists() or not any(p.is_file() for p in covers.rglob("*"))


@pytest.mark.asyncio
async def test_empty_cache_dir_proxies_without_caching(
    env_cover: tuple[
        config_module.Settings,
        SQLiteTrackIndex,
        dict[str, MagicMock],
        StreamService,
    ],
) -> None:
    settings, storage, providers, service = env_cover
    settings.storage.cover_cache_dir = ""

    first = await service.get_cover("a:1")
    second = await service.get_cover("a:1")
    assert first == second == JPEG
    assert providers["a"].get_cover.await_count == 2
    assert await storage.cover_get(_hash("a:1")) is None


def test_guess_image_content_type() -> None:
    assert guess_image_content_type(b"\xff\xd8\xff") == "image/jpeg"
    assert guess_image_content_type(b"\x89PNG\r\n") == "image/png"
    assert guess_image_content_type(b"GIF89a") == "image/gif"
    webp = b"RIFF\x00\x00\x00\x00WEBPVP8 "
    assert guess_image_content_type(webp) == "image/webp"
    assert guess_image_content_type(b"unknown") == "application/octet-stream"
