"""Tests for the on-disk cover cache in StreamService.get_cover."""

from __future__ import annotations

import hashlib
from collections.abc import AsyncGenerator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import subshim.core.config as config_module
from subshim.core.media import guess_image_content_type
from subshim.core.models import Album, Artist, Track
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


class _NotFoundCode(Exception):
    code = 70


class _NotFoundStatus(Exception):
    response = SimpleNamespace(status_code=404)


class _GoneStatus(Exception):
    response = SimpleNamespace(status_code=410)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("cover_id", "lookup_method", "raw_id", "entity", "expected_target"),
    [
        (
            "a:artist:ar-1",
            "get_artist",
            "ar-1",
            Artist(id="a:ar-1", provider="a", name="Artist", cover_url="ar-1_hash"),
            "ar-1_hash",
        ),
        (
            "a:album:al-1",
            "get_album",
            "al-1",
            Album(id="a:al-1", provider="a", title="Album", cover_url="a:al-1_hash"),
            "al-1_hash",
        ),
        (
            "a:song:tr-1",
            "get_track",
            "tr-1",
            Track(
                id="a:tr-1",
                provider="a",
                title="Track",
                artist="Artist",
                cover_url="mf-1",
            ),
            "mf-1",
        ),
        (
            "a:track:tr-2",
            "get_track",
            "tr-2",
            Track(
                id="a:tr-2",
                provider="a",
                title="Track",
                artist="Artist",
                cover_url="mf-2",
            ),
            "mf-2",
        ),
    ],
)
async def test_canonical_entity_id_resolves_to_cover_url(
    env_cover: tuple[
        config_module.Settings,
        SQLiteTrackIndex,
        dict[str, MagicMock],
        StreamService,
    ],
    cover_id: str,
    lookup_method: str,
    raw_id: str,
    entity: Artist | Album | Track,
    expected_target: str,
) -> None:
    _settings, _storage, providers, service = env_cover
    lookup = AsyncMock(return_value=entity)
    setattr(providers["a"], lookup_method, lookup)

    data = await service.get_cover(cover_id)

    assert data == JPEG
    lookup.assert_awaited_once_with(raw_id)
    providers["a"].get_cover.assert_awaited_once_with(expected_target)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("cover_id", "lookup_method", "entity"),
    [
        (
            "a:artist:ar-2",
            "get_artist",
            Artist(id="a:ar-2", provider="a", name="No Cover", cover_url=None),
        ),
        (
            "a:album:al-2",
            "get_album",
            Album(id="a:al-2", provider="a", title="No Cover", cover_url=None),
        ),
    ],
)
async def test_canonical_entity_without_cover_returns_none_and_skips_cache(
    env_cover: tuple[
        config_module.Settings,
        SQLiteTrackIndex,
        dict[str, MagicMock],
        StreamService,
    ],
    cover_id: str,
    lookup_method: str,
    entity: Artist | Album | Track,
) -> None:
    settings, storage, providers, service = env_cover
    setattr(providers["a"], lookup_method, AsyncMock(return_value=entity))

    assert await service.get_cover(cover_id) is None

    providers["a"].get_cover.assert_not_awaited()
    h = _hash(cover_id)
    assert await storage.cover_get(h) is None
    covers = Path(settings.storage.cover_cache_dir)
    assert not (covers / h[:2] / h).is_file()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("cover_id", "lookup_method"),
    [
        ("a:artist:missing", "get_artist"),
        ("a:album:missing", "get_album"),
    ],
)
async def test_canonical_entity_absent_returns_none(
    env_cover: tuple[
        config_module.Settings,
        SQLiteTrackIndex,
        dict[str, MagicMock],
        StreamService,
    ],
    cover_id: str,
    lookup_method: str,
) -> None:
    _settings, _storage, providers, service = env_cover
    setattr(providers["a"], lookup_method, AsyncMock(return_value=None))

    assert await service.get_cover(cover_id) is None
    providers["a"].get_cover.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("error_type", [_NotFoundCode, _NotFoundStatus, _GoneStatus])
async def test_canonical_lookup_not_found_error_returns_none(
    env_cover: tuple[
        config_module.Settings,
        SQLiteTrackIndex,
        dict[str, MagicMock],
        StreamService,
    ],
    error_type: type[Exception],
) -> None:
    _settings, _storage, providers, service = env_cover
    providers["a"].get_album = AsyncMock(side_effect=error_type())

    assert await service.get_cover("a:album:missing") is None
    providers["a"].get_cover.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("cover_id", ["a:song:tr-2", "a:track:tr-2"])
async def test_canonical_song_without_cover_falls_back_to_raw_artwork(
    env_cover: tuple[
        config_module.Settings,
        SQLiteTrackIndex,
        dict[str, MagicMock],
        StreamService,
    ],
    cover_id: str,
) -> None:
    _settings, _storage, providers, service = env_cover
    providers["a"].get_track = AsyncMock(
        return_value=Track(
            id="a:tr-2",
            provider="a",
            title="No Cover",
            artist="Artist",
            cover_url=None,
        )
    )

    assert await service.get_cover(cover_id) == JPEG
    providers["a"].get_cover.assert_awaited_once_with("tr-2")


@pytest.mark.asyncio
@pytest.mark.parametrize("cover_id", ["a:song:tr-2", "a:track:tr-2"])
async def test_canonical_song_absent_falls_back_to_raw_artwork(
    env_cover: tuple[
        config_module.Settings,
        SQLiteTrackIndex,
        dict[str, MagicMock],
        StreamService,
    ],
    cover_id: str,
) -> None:
    _settings, _storage, providers, service = env_cover
    providers["a"].get_track = AsyncMock(return_value=None)

    assert await service.get_cover(cover_id) == JPEG
    providers["a"].get_cover.assert_awaited_once_with("tr-2")


@pytest.mark.asyncio
@pytest.mark.parametrize("error_type", [_NotFoundCode, _NotFoundStatus, _GoneStatus])
@pytest.mark.parametrize("cover_id", ["a:song:tr-2", "a:track:tr-2"])
async def test_canonical_song_lookup_not_found_falls_back_to_raw_artwork(
    env_cover: tuple[
        config_module.Settings,
        SQLiteTrackIndex,
        dict[str, MagicMock],
        StreamService,
    ],
    error_type: type[Exception],
    cover_id: str,
) -> None:
    _settings, _storage, providers, service = env_cover
    providers["a"].get_track = AsyncMock(side_effect=error_type())

    assert await service.get_cover(cover_id) == JPEG
    providers["a"].get_cover.assert_awaited_once_with("tr-2")


@pytest.mark.asyncio
async def test_canonical_song_fallback_without_raw_artwork_returns_none(
    env_cover: tuple[
        config_module.Settings,
        SQLiteTrackIndex,
        dict[str, MagicMock],
        StreamService,
    ],
) -> None:
    settings, storage, providers, service = env_cover
    providers["a"].get_track = AsyncMock(return_value=None)
    providers["a"].get_cover = AsyncMock(return_value=None)

    assert await service.get_cover("a:song:tr-2") is None
    providers["a"].get_cover.assert_awaited_once_with("tr-2")
    h = _hash("a:song:tr-2")
    assert await storage.cover_get(h) is None
    covers = Path(settings.storage.cover_cache_dir)
    assert not (covers / h[:2] / h).is_file()


@pytest.mark.asyncio
async def test_canonical_entity_keeps_colons_in_external_id(
    env_cover: tuple[
        config_module.Settings,
        SQLiteTrackIndex,
        dict[str, MagicMock],
        StreamService,
    ],
) -> None:
    _settings, _storage, providers, service = env_cover
    lookup = AsyncMock(
        return_value=Artist(
            id="a:a:ar-1",
            provider="a",
            name="Artist",
            cover_url="a:a:ar-1_hash",
        )
    )
    providers["a"].get_artist = lookup

    assert await service.get_cover("a:artist:a:ar-1") == JPEG
    lookup.assert_awaited_once_with("a:ar-1")
    providers["a"].get_cover.assert_awaited_once_with("a:ar-1_hash")


@pytest.mark.asyncio
@pytest.mark.parametrize("cover_id", ["a:artist:ar-1", "a:song:tr-1"])
async def test_canonical_lookup_not_implemented_propagates(
    env_cover: tuple[
        config_module.Settings,
        SQLiteTrackIndex,
        dict[str, MagicMock],
        StreamService,
    ],
    cover_id: str,
) -> None:
    _settings, _storage, providers, service = env_cover
    providers["a"].get_artist = AsyncMock(side_effect=NotImplementedError("no"))
    providers["a"].get_track = AsyncMock(side_effect=NotImplementedError("no"))

    with pytest.raises(NotImplementedError):
        await service.get_cover(cover_id)
    providers["a"].get_cover.assert_not_awaited()


@pytest.mark.asyncio
async def test_canonical_lookup_other_error_propagates(
    env_cover: tuple[
        config_module.Settings,
        SQLiteTrackIndex,
        dict[str, MagicMock],
        StreamService,
    ],
) -> None:
    _settings, _storage, providers, service = env_cover
    providers["a"].get_album = AsyncMock(side_effect=RuntimeError("upstream down"))

    with pytest.raises(RuntimeError, match="upstream down"):
        await service.get_cover("a:album:al-1")


@pytest.mark.asyncio
async def test_unknown_provider_cover_returns_none(
    env_cover: tuple[
        config_module.Settings,
        SQLiteTrackIndex,
        dict[str, MagicMock],
        StreamService,
    ],
) -> None:
    _settings, _storage, providers, service = env_cover

    assert await service.get_cover("missing:cover-1") is None
    providers["a"].get_cover.assert_not_awaited()
    providers["b"].get_cover.assert_not_awaited()


@pytest.mark.asyncio
async def test_canonical_id_resolves_when_cache_disabled(
    env_cover: tuple[
        config_module.Settings,
        SQLiteTrackIndex,
        dict[str, MagicMock],
        StreamService,
    ],
) -> None:
    settings, _storage, providers, service = env_cover
    settings.storage.cover_cache_dir = ""
    providers["a"].get_album = AsyncMock(
        return_value=Album(
            id="a:al-1", provider="a", title="Album", cover_url="a:al-1_hash"
        )
    )

    assert await service.get_cover("a:album:al-1") == JPEG
    providers["a"].get_cover.assert_awaited_once_with("al-1_hash")

    providers["a"].get_cover.reset_mock()
    providers["a"].get_album.return_value = Album(
        id="a:al-2", provider="a", title="No Cover", cover_url=None
    )
    assert await service.get_cover("a:album:al-2") is None
    providers["a"].get_cover.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw_id",
    [
        "ar-1",
        "al-1",
        "al-1_hash",
        "mf-1",
        "mf-1_hash",
        "pl-1",
        "pl-1_hash",
        "mf-1:extra",
        "ar-1_hash:part:2",
    ],
)
async def test_raw_cover_ids_pass_through_unchanged(
    env_cover: tuple[
        config_module.Settings,
        SQLiteTrackIndex,
        dict[str, MagicMock],
        StreamService,
    ],
    raw_id: str,
) -> None:
    _settings, _storage, providers, service = env_cover

    assert await service.get_cover(f"a:{raw_id}") == JPEG
    providers["a"].get_cover.assert_awaited_once_with(raw_id)


@pytest.mark.asyncio
async def test_unqualified_raw_cover_id_routes_to_default_provider(
    env_cover: tuple[
        config_module.Settings,
        SQLiteTrackIndex,
        dict[str, MagicMock],
        StreamService,
    ],
) -> None:
    _settings, _storage, providers, service = env_cover

    assert await service.get_cover("mf-1_hash") == JPEG
    providers["a"].get_cover.assert_awaited_once_with("mf-1_hash")
    providers["b"].get_cover.assert_not_awaited()


def test_guess_image_content_type() -> None:
    assert guess_image_content_type(b"\xff\xd8\xff") == "image/jpeg"
    assert guess_image_content_type(b"\x89PNG\r\n") == "image/png"
    assert guess_image_content_type(b"GIF89a") == "image/gif"
    webp = b"RIFF\x00\x00\x00\x00WEBPVP8 "
    assert guess_image_content_type(webp) == "image/webp"
    assert guess_image_content_type(b"unknown") == "application/octet-stream"
