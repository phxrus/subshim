"""Contract tests for the ADR-0026 default MusicProvider methods.

They prove the base ``search_page`` and ``get_album_list_by_year``
implementations delegate to the existing methods and never raise
``NotImplementedError``, so providers that do not declare the new capabilities
keep their current behaviour.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any, ClassVar

from subshim.core.models import Album, StreamHandle, Track
from subshim.core.provider import MusicProvider, ProviderFeature, SearchResult


class _RecordingProvider(MusicProvider):
    """Concrete provider recording the calls made by the default methods."""

    id = "test-recording"
    name = "Test Recording"
    capabilities: ClassVar[frozenset[ProviderFeature]] = frozenset()

    def __init__(self) -> None:
        self.search_all_calls: list[dict[str, Any]] = []
        self.album_list_calls: list[dict[str, Any]] = []
        self.search_all_result = SearchResult(
            tracks=[
                Track(
                    id="test-recording:t1",
                    provider="test-recording",
                    title="Track One",
                    artist="Test Artist",
                )
            ]
        )
        self.album_list_result = [
            Album(
                id="test-recording:a1",
                provider="test-recording",
                title="Album One",
            )
        ]

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Album | None:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        async def _aiter() -> AsyncIterator[bytes]:
            yield b""

        return StreamHandle(_aiter(), "audio/mpeg")

    async def search_all(
        self,
        query: str,
        *,
        limit: int = 20,
        artist_count: int = 10,
        album_count: int = 10,
    ) -> SearchResult:
        self.search_all_calls.append(
            {
                "query": query,
                "limit": limit,
                "artist_count": artist_count,
                "album_count": album_count,
            }
        )
        return self.search_all_result

    async def get_album_list(
        self, list_type: str, *, size: int = 10, offset: int = 0
    ) -> list[Album]:
        self.album_list_calls.append(
            {"list_type": list_type, "size": size, "offset": offset}
        )
        return self.album_list_result


class _MinimalProvider(MusicProvider):
    """Concrete provider that overrides neither search_all nor get_album_list."""

    id = "test-minimal"
    name = "Test Minimal"
    capabilities: ClassVar[frozenset[ProviderFeature]] = frozenset()

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return [
            Track(
                id="test-minimal:t1",
                provider="test-minimal",
                title="Track One",
                artist="Test Artist",
            )
        ]

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Album | None:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        async def _aiter() -> AsyncIterator[bytes]:
            yield b""

        return StreamHandle(_aiter(), "audio/mpeg")


def test_search_page_default_delegates_to_search_all() -> None:
    """The default forwards counts to search_all and ignores all offsets."""
    provider = _RecordingProvider()
    result = asyncio.run(
        provider.search_page(
            "query",
            song_count=5,
            song_offset=10,
            artist_count=3,
            artist_offset=7,
            album_count=2,
            album_offset=4,
        )
    )

    assert result is provider.search_all_result
    assert provider.search_all_calls == [
        {"query": "query", "limit": 5, "artist_count": 3, "album_count": 2}
    ]


def test_search_page_default_uses_contract_defaults() -> None:
    """Calling search_page with only a query uses the contract defaults."""
    provider = _RecordingProvider()
    asyncio.run(provider.search_page("query"))

    assert provider.search_all_calls == [
        {"query": "query", "limit": 20, "artist_count": 10, "album_count": 10}
    ]


def test_get_album_list_by_year_default_delegates_to_by_year() -> None:
    """The default forwards size/offset to byYear and ignores year bounds."""
    provider = _RecordingProvider()
    albums = asyncio.run(
        provider.get_album_list_by_year(from_year=1990, to_year=2000, size=7, offset=3)
    )

    assert albums is provider.album_list_result
    assert provider.album_list_calls == [
        {"list_type": "byYear", "size": 7, "offset": 3}
    ]


def test_get_album_list_by_year_default_uses_contract_defaults() -> None:
    """Calling get_album_list_by_year with no args uses the contract defaults."""
    provider = _RecordingProvider()
    asyncio.run(provider.get_album_list_by_year())

    assert provider.album_list_calls == [
        {"list_type": "byYear", "size": 10, "offset": 0}
    ]


def test_default_extensions_do_not_raise_not_implemented() -> None:
    """Undeclared providers keep the base fallback instead of raising."""
    provider = _MinimalProvider()

    result = asyncio.run(provider.search_page("q", song_count=3, song_offset=1))
    assert isinstance(result, SearchResult)
    assert [track.id for track in result.tracks] == ["test-minimal:t1"]
    assert result.artists == []
    assert result.albums == []

    albums = asyncio.run(provider.get_album_list_by_year(from_year=2000, to_year=2010))
    assert albums == []
