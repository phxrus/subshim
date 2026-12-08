"""Тесты LocalProvider: скан папки, поиск, треки, альбомы, стрим, обложки."""

from __future__ import annotations

from pathlib import Path

import pytest

from subshim.providers.local.provider import LocalProvider


@pytest.fixture
def music_root(tmp_path: Path) -> Path:
    """Двухуровневая структура: Artist/Album с треками и обложкой."""
    root = tmp_path / "music"
    (root / "Artist" / "Album").mkdir(parents=True)
    (root / "Artist" / "Album2").mkdir(parents=True)

    # Треки — мусорные байты (mutagen не сможет прочитать теги -> fallback)
    (root / "Artist" / "Album" / "01 Track A.mp3").write_bytes(b"\x00" * 1024)
    (root / "Artist" / "Album" / "02 Track B.mp3").write_bytes(b"\x01" * 512)
    (root / "Artist" / "Album2" / "03 Track C.flac").write_bytes(b"\x02" * 256)

    # Обложка только в Album
    (root / "Artist" / "Album" / "cover.jpg").write_bytes(b"cover-bytes")

    return root


@pytest.fixture
def provider(music_root: Path) -> LocalProvider:
    return LocalProvider({"url": str(music_root)})


async def test_scan_and_search(provider: LocalProvider) -> None:
    """search по подстроке возвращает трек с fallback-тегами."""
    results = await provider.search("Track A")
    assert len(results) == 1
    track = results[0]
    assert track.id == "local:Artist/Album/01 Track A.mp3"
    assert track.title == "01 Track A"
    assert track.artist == "Artist"
    assert track.album == "Album"
    assert track.cover_url == "local:Artist/Album"


async def test_get_track_and_album(provider: LocalProvider) -> None:
    """get_track и get_album работают с относительным путём."""
    track = await provider.get_track("Artist/Album/02 Track B.mp3")
    assert track is not None
    assert track.title == "02 Track B"

    album = await provider.get_album("Artist/Album")
    assert album is not None
    assert album.title == "Album"
    assert album.artist == "Artist"
    assert len(album.tracks) == 2

    # Несуществующий альбом
    assert await provider.get_album("No/Such/Album") is None


async def test_open_stream(provider: LocalProvider) -> None:
    """open_stream отдаёт первые 64 байта файла с правильным content-type."""
    handle = await provider.open_stream("Artist/Album/01 Track A.mp3")
    chunks = []
    async for chunk in handle:
        chunks.append(chunk)
    data = b"".join(chunks)
    assert data == b"\x00" * 1024
    assert handle.content_type == "audio/mpeg"
    assert handle.content_length == 1024


async def test_get_cover(provider: LocalProvider) -> None:
    """get_cover возвращает байты cover.jpg; для альбома без обложки — исключение."""
    cover = await provider.get_cover("local:Artist/Album")
    assert cover == b"cover-bytes"

    with pytest.raises(FileNotFoundError):
        await provider.get_cover("local:Artist/Album2")


async def test_get_album_list_newest(provider: LocalProvider) -> None:
    """get_album_list('newest') возвращает альбомы с id."""
    albums = await provider.get_album_list("newest", size=10, offset=0)
    assert len(albums) == 2
    ids = {a.id for a in albums}
    assert ids == {"local:Artist/Album", "local:Artist/Album2"}


async def test_lazy_index_once(provider: LocalProvider) -> None:
    """Скан происходит один раз (второй вызов не пересканирует)."""
    await provider.search("Track")
    first_cache = provider._cache
    await provider.search("Track")
    second_cache = provider._cache
    assert first_cache is second_cache
