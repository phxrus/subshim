"""Tests for canonical kind handling in ids and cover resolution."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import subshim.services.stream as stream_module
from subshim.api.deps import _resolve_track_id
from subshim.core.models import Playlist, Track
from subshim.core.provider import MusicProvider, ProviderRegistry
from subshim.services.library import LibraryService
from subshim.services.stream import StreamService

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 12
_CASES = [
    ("a:song:tr-1", "tr-1"),
    ("a:track:tr-2", "tr-2"),
    ("a:raw-1", "raw-1"),
    ("a:album:al-1", "album:al-1"),
]


def _make_provider() -> MagicMock:
    provider = MagicMock(spec=MusicProvider)
    provider.id = "a"
    provider.get_cover = AsyncMock(return_value=JPEG)
    provider.get_playlist = AsyncMock(return_value=None)
    provider.get_track = AsyncMock(return_value=None)
    provider.close = AsyncMock()
    return provider


def _make_service() -> tuple[MagicMock, StreamService]:
    provider = _make_provider()
    registry = ProviderRegistry()
    registry.register(provider)
    return provider, StreamService(registry, MagicMock())


@pytest.mark.parametrize(("raw_id", "expected"), _CASES)
def test_deps_resolve_track_id_strips_song_and_track_kind(
    raw_id: str, expected: str
) -> None:
    assert _resolve_track_id(raw_id, MagicMock()) == ("a", expected)


@pytest.mark.parametrize("service_cls", [LibraryService, StreamService])
@pytest.mark.parametrize(("raw_id", "expected"), _CASES)
def test_resolve_provider_strips_song_and_track_kind(
    service_cls: type[LibraryService] | type[StreamService],
    raw_id: str,
    expected: str,
) -> None:
    provider = _make_provider()
    registry = ProviderRegistry()
    registry.register(provider)
    service = service_cls(registry, MagicMock())

    resolved, external_id = service._resolve_provider(raw_id)

    assert resolved is provider
    assert external_id == expected


@pytest.mark.asyncio
async def test_library_get_track_sends_raw_id_to_storage_and_provider() -> None:
    provider = _make_provider()
    storage = MagicMock()
    storage.get = AsyncMock(return_value=None)
    registry = ProviderRegistry()
    registry.register(provider)
    service = LibraryService(registry, storage)

    assert await service.get_track("a:song:tr-1") is None
    storage.get.assert_awaited_once_with("a", "tr-1")
    provider.get_track.assert_awaited_once_with("tr-1")


@pytest.fixture
def cover_service(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[MagicMock, StreamService]:
    settings = SimpleNamespace(storage=SimpleNamespace(cover_cache_dir=""))
    monkeypatch.setattr(stream_module, "get_settings", lambda: settings)
    return _make_service()


@pytest.mark.asyncio
@pytest.mark.parametrize("cover_url", ["pl-1_hash", "a:pl-1_hash"])
async def test_cover_playlist_kind_resolves_via_get_playlist(
    cover_service: tuple[MagicMock, StreamService], cover_url: str
) -> None:
    provider, service = cover_service
    provider.get_playlist.return_value = Playlist(
        id="a:pl-1", provider="a", name="Playlist", cover_url=cover_url
    )

    assert await service.get_cover("a:playlist:pl-1") == JPEG
    provider.get_playlist.assert_awaited_once_with("pl-1")
    provider.get_cover.assert_awaited_once_with("pl-1_hash")


@pytest.mark.asyncio
async def test_cover_playlist_missing_or_no_cover_returns_none(
    cover_service: tuple[MagicMock, StreamService],
) -> None:
    provider, service = cover_service

    assert await service.get_cover("a:playlist:pl-1") is None
    provider.get_playlist.return_value = Playlist(
        id="a:pl-1", provider="a", name="Playlist", cover_url=None
    )
    assert await service.get_cover("a:playlist:pl-1") is None
    assert provider.get_playlist.await_count == 2
    provider.get_cover.assert_not_awaited()


@pytest.mark.asyncio
async def test_cover_song_kind_resolves_track_and_keeps_raw_fallback(
    cover_service: tuple[MagicMock, StreamService],
) -> None:
    provider, service = cover_service
    provider.get_track.return_value = Track(
        id="a:tr-1", provider="a", title="Track", artist="Artist", cover_url="mf-1"
    )

    assert await service.get_cover("a:song:tr-1") == JPEG
    provider.get_track.assert_awaited_once_with("tr-1")
    provider.get_cover.assert_awaited_once_with("mf-1")

    provider.get_track.reset_mock()
    provider.get_cover.reset_mock()
    provider.get_track.return_value = None

    assert await service.get_cover("a:track:tr-2") == JPEG
    provider.get_track.assert_awaited_once_with("tr-2")
    provider.get_cover.assert_awaited_once_with("tr-2")
