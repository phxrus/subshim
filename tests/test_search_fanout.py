"""Search fan-out across all search-target providers (item 52)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest

from subshim.core.models import Album, Artist, Quality, StreamHandle, Track
from subshim.core.provider import MusicProvider, ProviderRegistry, SearchResult
from subshim.services.library import LibraryService, ProviderUnavailableError
from subshim.storage.sqlite import SQLiteTrackIndex


class FakeProvider(MusicProvider):
    """Provider with configurable search behaviour."""

    name = "Fake"

    def __init__(
        self,
        provider_id: str,
        *,
        tracks: list[Track] | None = None,
        delay: float = 0.0,
        error: Exception | None = None,
    ) -> None:
        self.id = provider_id  # type: ignore[misc]
        self._tracks = tracks or []
        self._delay = delay
        self._error = error

    async def _respond(self) -> None:
        if self._delay:
            await asyncio.sleep(self._delay)
        if self._error is not None:
            raise self._error

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        await self._respond()
        return list(self._tracks)

    async def search_all(
        self,
        query: str,
        *,
        limit: int = 20,
        artist_count: int = 10,
        album_count: int = 10,
    ) -> SearchResult:
        await self._respond()
        return SearchResult(
            tracks=list(self._tracks),
            artists=[_artist(self.id)],
            albums=[_album(self.id)],
        )

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Album | None:
        return None

    async def get_artist(self, artist_id: str) -> Artist | None:
        return None

    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        raise NotImplementedError


def _track(provider_id: str, n: int) -> Track:
    return Track(
        id=f"{provider_id}:{n}",
        provider=provider_id,
        title=f"{provider_id} track {n}",
        artist=f"{provider_id} artist",
    )


def _artist(provider_id: str) -> Artist:
    return Artist(id=f"{provider_id}:artist", provider=provider_id, name=provider_id)


def _album(provider_id: str) -> Album:
    return Album(id=f"{provider_id}:album", provider=provider_id, title="album")


@pytest.fixture
async def library() -> AsyncIterator[LibraryService]:
    storage = SQLiteTrackIndex(":memory:")
    await storage.initialize()
    yield LibraryService(ProviderRegistry(), storage)
    await storage.close()


def _registry(*specs: tuple[MusicProvider, bool, float | None]) -> ProviderRegistry:
    registry = ProviderRegistry()
    for provider, search_target, timeout in specs:
        registry.register(provider, search_target=search_target, timeout=timeout)
    return registry


async def test_search_fans_out_in_priority_order(library: LibraryService) -> None:
    library._registry = _registry(
        (FakeProvider("high", tracks=[_track("high", 1)]), True, None),
        (FakeProvider("low", tracks=[_track("low", 1)]), True, None),
    )

    tracks = await library.search("q")

    assert [t.id for t in tracks] == ["high:1", "low:1"]


async def test_search_respects_shared_limit(library: LibraryService) -> None:
    library._registry = _registry(
        (FakeProvider("a", tracks=[_track("a", i) for i in range(3)]), True, None),
        (FakeProvider("b", tracks=[_track("b", i) for i in range(3)]), True, None),
    )

    tracks = await library.search("q", limit=4)

    assert [t.id for t in tracks] == ["a:0", "a:1", "a:2", "b:0"]


async def test_search_skips_timeout_failure(library: LibraryService) -> None:
    library._registry = _registry(
        (FakeProvider("slow", tracks=[_track("slow", 1)], delay=0.2), True, 0.01),
        (FakeProvider("fast", tracks=[_track("fast", 1)]), True, 1.0),
    )

    tracks = await library.search("q")

    assert [t.id for t in tracks] == ["fast:1"]


async def test_search_skips_error_and_keeps_results(library: LibraryService) -> None:
    library._registry = _registry(
        (FakeProvider("broken", error=RuntimeError("boom")), True, None),
        (FakeProvider("ok", tracks=[_track("ok", 1)]), True, None),
    )

    tracks = await library.search("q")

    assert [t.id for t in tracks] == ["ok:1"]


async def test_search_raises_when_all_providers_fail(library: LibraryService) -> None:
    library._registry = _registry(
        (FakeProvider("one", error=RuntimeError("a")), True, None),
        (FakeProvider("two", delay=0.2, tracks=[_track("two", 1)]), True, 0.01),
    )

    with pytest.raises(ProviderUnavailableError) as exc_info:
        await library.search("q")

    assert exc_info.value.provider_ids == ["one", "two"]


async def test_search_ignores_non_search_targets(library: LibraryService) -> None:
    library._registry = _registry(
        (FakeProvider("on", tracks=[_track("on", 1)]), True, None),
        (FakeProvider("off", tracks=[_track("off", 1)]), False, None),
    )

    tracks = await library.search("q")

    assert [t.id for t in tracks] == ["on:1"]


async def test_search_with_no_targets_returns_empty(library: LibraryService) -> None:
    library._registry = _registry(
        (FakeProvider("off", tracks=[_track("off", 1)]), False, None),
    )

    assert await library.search("q") == []


async def test_search_all_merges_with_limits(library: LibraryService) -> None:
    library._registry = _registry(
        (FakeProvider("a", tracks=[_track("a", i) for i in range(3)]), True, None),
        (FakeProvider("b", tracks=[_track("b", i) for i in range(3)]), True, None),
    )

    result = await library.search_all("q", limit=2, artist_count=1, album_count=1)

    assert [t.id for t in result.tracks] == ["a:0", "a:1"]
    assert [a.id for a in result.artists] == ["a:artist"]
    assert [a.id for a in result.albums] == ["a:album"]


async def test_search_all_partial_failure(library: LibraryService) -> None:
    library._registry = _registry(
        (FakeProvider("broken", error=RuntimeError("boom")), True, None),
        (FakeProvider("ok", tracks=[_track("ok", 1)]), True, None),
    )

    result = await library.search_all("q")

    assert [t.id for t in result.tracks] == ["ok:1"]


async def test_search_all_raises_when_all_fail(library: LibraryService) -> None:
    library._registry = _registry(
        (FakeProvider("one", error=RuntimeError("a")), True, None),
    )

    with pytest.raises(ProviderUnavailableError):
        await library.search_all("q")


async def test_search_all_no_targets_returns_empty(library: LibraryService) -> None:
    result = await library.search_all("q")

    assert result.tracks == []
    assert result.artists == []
    assert result.albums == []


def test_search_targets_default_true_without_config() -> None:
    registry = ProviderRegistry()
    registry.register(FakeProvider("plain"))

    assert [p.id for p in registry.search_targets()] == ["plain"]
