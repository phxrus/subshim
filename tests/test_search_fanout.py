"""Search fan-out across all search-target providers (item 52)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import httpx
import pytest

from subshim.core.models import Album, Artist, Quality, StreamHandle, Track
from subshim.core.provider import (
    MusicProvider,
    ProviderFeature,
    ProviderRegistry,
    SearchResult,
    UnsupportedOperation,
)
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
        artists: list[Artist] | None = None,
        albums: list[Album] | None = None,
        delay: float = 0.0,
        error: Exception | None = None,
    ) -> None:
        self.id = provider_id  # type: ignore[misc]
        self._tracks = tracks or []
        self._artists = artists
        self._albums = albums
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
            artists=(
                list(self._artists) if self._artists is not None else [_artist(self.id)]
            ),
            albums=(
                list(self._albums) if self._albums is not None else [_album(self.id)]
            ),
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


class FlakyProvider(FakeProvider):
    """Fake provider that fails a configurable number of calls first."""

    def __init__(
        self,
        provider_id: str,
        *,
        failures: int = 1,
        error: Exception | None = None,
        **kwargs: object,
    ) -> None:
        super().__init__(provider_id, **kwargs)  # type: ignore[arg-type]
        self.failures = failures
        self.error = error or httpx.ConnectError("Name or service not known")
        self.calls = 0

    def _maybe_fail(self) -> None:
        self.calls += 1
        if self.calls <= self.failures:
            raise self.error

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        self._maybe_fail()
        return await super().search(query, limit=limit)

    async def search_all(
        self,
        query: str,
        *,
        limit: int = 20,
        artist_count: int = 10,
        album_count: int = 10,
    ) -> SearchResult:
        self._maybe_fail()
        return await super().search_all(
            query, limit=limit, artist_count=artist_count, album_count=album_count
        )


class PagedFakeProvider(FakeProvider):
    """Provider declaring SEARCH_OFFSETS and recording search_page calls."""

    capabilities = frozenset({ProviderFeature.SEARCH_OFFSETS})

    def __init__(
        self,
        provider_id: str,
        *,
        tracks: list[Track] | None = None,
        delay: float = 0.0,
        error: Exception | None = None,
    ) -> None:
        super().__init__(provider_id, tracks=tracks, delay=delay, error=error)
        self.page_calls: list[dict[str, object]] = []
        self.search_all_calls: list[dict[str, object]] = []

    async def search_page(
        self,
        query: str,
        *,
        song_count: int = 20,
        song_offset: int = 0,
        artist_count: int = 10,
        artist_offset: int = 0,
        album_count: int = 10,
        album_offset: int = 0,
    ) -> SearchResult:
        await self._respond()
        self.page_calls.append(
            {
                "query": query,
                "song_count": song_count,
                "song_offset": song_offset,
                "artist_count": artist_count,
                "artist_offset": artist_offset,
                "album_count": album_count,
                "album_offset": album_offset,
            }
        )
        return SearchResult(
            tracks=list(self._tracks)[song_offset : song_offset + song_count],
            artists=[_artist(self.id)][artist_offset : artist_offset + artist_count],
            albums=[_album(self.id)][album_offset : album_offset + album_count],
        )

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
        return await super().search_all(
            query, limit=limit, artist_count=artist_count, album_count=album_count
        )


class LegacyFakeProvider(FakeProvider):
    """Provider without a capabilities attribute, recording search_all calls."""

    def __init__(self, provider_id: str, *, tracks: list[Track] | None = None) -> None:
        super().__init__(provider_id, tracks=tracks)
        self.search_all_calls: list[dict[str, object]] = []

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
        return await super().search_all(
            query, limit=limit, artist_count=artist_count, album_count=album_count
        )


class InheritedPagedProvider(LegacyFakeProvider):
    """Declares SEARCH_OFFSETS but only inherits the base search_page."""

    capabilities = frozenset({ProviderFeature.SEARCH_OFFSETS})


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


def _named_artist(provider_id: str, n: int) -> Artist:
    return Artist(
        id=f"{provider_id}:artist-{n}",
        provider=provider_id,
        name=f"{provider_id} artist {n}",
    )


def _named_album(provider_id: str, n: int) -> Album:
    return Album(
        id=f"{provider_id}:album-{n}",
        provider=provider_id,
        title=f"{provider_id} album {n}",
    )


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


async def test_search_fans_out_in_participant_order(library: LibraryService) -> None:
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

    assert [t.id for t in tracks] == ["a:0", "b:0", "a:1", "b:1"]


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


async def test_search_with_no_search_target_uses_default(
    library: LibraryService,
) -> None:
    library._registry = _registry(
        (FakeProvider("off", tracks=[_track("off", 1)]), False, None),
    )

    assert [t.id for t in await library.search("q")] == ["off:1"]


async def test_search_includes_default_when_not_search_target(
    library: LibraryService,
) -> None:
    default = FakeProvider("default", tracks=[_track("default", 1)])
    other = FakeProvider("other", tracks=[_track("other", 1)])
    registry = ProviderRegistry()
    registry.register(default, default=True, search_target=False)
    registry.register(other, search_target=True)
    library._registry = registry

    tracks = await library.search("q")

    assert [t.id for t in tracks] == ["default:1", "other:1"]


@pytest.mark.parametrize(
    "error",
    [NotImplementedError("no search"), UnsupportedOperation("no search")],
)
async def test_search_unsupported_provider_counts_as_empty(
    library: LibraryService, error: Exception
) -> None:
    library._registry = _registry(
        (FakeProvider("unsupported", error=error), True, None),
        (FakeProvider("ok", tracks=[_track("ok", 1)]), True, None),
    )

    assert [t.id for t in await library.search("q")] == ["ok:1"]


async def test_search_all_with_no_search_target_uses_default(
    library: LibraryService,
) -> None:
    library._registry = _registry(
        (FakeProvider("off", tracks=[_track("off", 1)]), False, None),
    )

    result = await library.search_all("q")

    assert [t.id for t in result.tracks] == ["off:1"]


async def test_search_all_includes_default_when_not_search_target(
    library: LibraryService,
) -> None:
    default = FakeProvider("default", tracks=[_track("default", 1)])
    other = FakeProvider("other", tracks=[_track("other", 1)])
    registry = ProviderRegistry()
    registry.register(default, default=True, search_target=False)
    registry.register(other, search_target=True)
    library._registry = registry

    result = await library.search_all("q")

    assert [t.id for t in result.tracks] == ["default:1", "other:1"]


@pytest.mark.parametrize(
    "error",
    [NotImplementedError("no search"), UnsupportedOperation("no search")],
)
async def test_search_all_unsupported_provider_counts_as_empty(
    library: LibraryService, error: Exception
) -> None:
    library._registry = _registry(
        (FakeProvider("unsupported", error=error), True, None),
        (FakeProvider("ok", tracks=[_track("ok", 1)]), True, None),
    )

    result = await library.search_all("q")

    assert [t.id for t in result.tracks] == ["ok:1"]


async def test_only_unsupported_providers_return_empty_not_error(
    library: LibraryService,
) -> None:
    library._registry = _registry(
        (
            FakeProvider("unsupported", error=NotImplementedError("no search")),
            True,
            None,
        ),
    )

    assert await library.search("q") == []
    result = await library.search_all("q")
    assert result.tracks == []
    assert result.artists == []
    assert result.albums == []


async def test_search_all_merges_with_limits(library: LibraryService) -> None:
    library._registry = _registry(
        (FakeProvider("a", tracks=[_track("a", i) for i in range(3)]), True, None),
        (FakeProvider("b", tracks=[_track("b", i) for i in range(3)]), True, None),
    )

    result = await library.search_all("q", limit=2, artist_count=1, album_count=1)

    assert [t.id for t in result.tracks] == ["a:0", "b:0"]
    assert [a.id for a in result.artists] == ["a:artist"]
    assert [a.id for a in result.albums] == ["a:album"]


async def test_search_all_interleaves_full_quota_providers(
    library: LibraryService,
) -> None:
    library._registry = _registry(
        (
            FakeProvider(
                "a",
                tracks=[_track("a", i) for i in range(4)],
                artists=[_named_artist("a", i) for i in range(4)],
                albums=[_named_album("a", i) for i in range(4)],
            ),
            True,
            None,
        ),
        (
            FakeProvider(
                "b",
                tracks=[_track("b", i) for i in range(4)],
                artists=[_named_artist("b", i) for i in range(4)],
                albums=[_named_album("b", i) for i in range(4)],
            ),
            True,
            None,
        ),
    )

    result = await library.search_all("q", limit=4, artist_count=4, album_count=4)

    assert [t.id for t in result.tracks] == ["a:0", "b:0", "a:1", "b:1"]
    assert [a.id for a in result.artists] == [
        "a:artist-0",
        "b:artist-0",
        "a:artist-1",
        "b:artist-1",
    ]
    assert [a.id for a in result.albums] == [
        "a:album-0",
        "b:album-0",
        "a:album-1",
        "b:album-1",
    ]


async def test_search_all_interleave_keeps_first_duplicate_track(
    library: LibraryService,
) -> None:
    duplicate_a = Track(
        id="a:dup",
        provider="a",
        title="Same Song",
        artist="Artist",
        duration_seconds=200,
    )
    duplicate_b = Track(
        id="b:dup",
        provider="b",
        title="Same Song",
        artist="Artist",
        duration_seconds=200,
    )
    library._registry = _registry(
        (FakeProvider("a", tracks=[_track("a", 1), duplicate_a]), True, None),
        (FakeProvider("b", tracks=[duplicate_b, _track("b", 1)]), True, None),
    )

    result = await library.search_all("q")

    assert [t.id for t in result.tracks] == ["a:1", "b:1", "a:dup"]


async def test_search_all_single_participant_keeps_provider_order(
    library: LibraryService,
) -> None:
    provider = FakeProvider(
        "only",
        tracks=[_track("only", 2), _track("only", 2), _track("only", 0)],
        artists=[
            _named_artist("only", 2),
            _named_artist("only", 0),
            _named_artist("only", 1),
        ],
        albums=[
            _named_album("only", 2),
            _named_album("only", 0),
            _named_album("only", 1),
        ],
    )
    library._registry = _registry((provider, True, None))

    result = await library.search_all("q", limit=2, artist_count=2, album_count=2)

    assert [t.id for t in result.tracks] == ["only:2", "only:2"]
    assert [a.id for a in result.artists] == ["only:artist-2", "only:artist-0"]
    assert [a.id for a in result.albums] == ["only:album-2", "only:album-0"]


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


async def test_search_all_forwards_offsets_to_paged_provider(
    library: LibraryService,
) -> None:
    provider = PagedFakeProvider(
        "paged", tracks=[_track("paged", i) for i in range(10)]
    )
    library._registry = _registry((provider, True, None))

    result = await library.search_all(
        "q",
        limit=3,
        artist_count=2,
        album_count=4,
        song_offset=5,
        artist_offset=1,
        album_offset=2,
    )

    assert provider.page_calls == [
        {
            "query": "q",
            "song_count": 3,
            "song_offset": 5,
            "artist_count": 2,
            "artist_offset": 1,
            "album_count": 4,
            "album_offset": 2,
        }
    ]
    assert provider.search_all_calls == []
    assert [t.id for t in result.tracks] == ["paged:5", "paged:6", "paged:7"]


async def test_search_all_page_zero_matches_legacy_counts(
    library: LibraryService,
) -> None:
    provider = PagedFakeProvider("paged", tracks=[_track("paged", i) for i in range(3)])
    library._registry = _registry((provider, True, None))

    await library.search_all("q", limit=2, artist_count=1, album_count=1)

    assert provider.page_calls == [
        {
            "query": "q",
            "song_count": 2,
            "song_offset": 0,
            "artist_count": 1,
            "artist_offset": 0,
            "album_count": 1,
            "album_offset": 0,
        }
    ]


async def test_search_all_falls_back_without_search_offsets(
    library: LibraryService,
) -> None:
    provider = LegacyFakeProvider("legacy", tracks=[_track("legacy", 1)])
    library._registry = _registry((provider, True, None))

    result = await library.search_all(
        "q",
        limit=2,
        artist_count=3,
        album_count=4,
        song_offset=5,
        artist_offset=6,
        album_offset=7,
    )

    assert provider.search_all_calls == [
        {"query": "q", "limit": 2, "artist_count": 3, "album_count": 4}
    ]
    assert [t.id for t in result.tracks] == ["legacy:1"]


async def test_search_all_requires_class_defined_search_page(
    library: LibraryService,
) -> None:
    provider = InheritedPagedProvider("inherited", tracks=[_track("inherited", 1)])
    library._registry = _registry((provider, True, None))

    result = await library.search_all("q", limit=1, song_offset=4)

    assert provider.search_all_calls == [
        {"query": "q", "limit": 1, "artist_count": 10, "album_count": 10}
    ]
    assert [t.id for t in result.tracks] == ["inherited:1"]


async def test_search_all_mixed_capabilities_forwards_per_target(
    library: LibraryService,
) -> None:
    paged = PagedFakeProvider("paged", tracks=[_track("paged", i) for i in range(3)])
    legacy = LegacyFakeProvider("legacy", tracks=[_track("legacy", 1)])
    library._registry = _registry((paged, True, None), (legacy, True, None))

    result = await library.search_all("q", limit=2, song_offset=1)

    assert paged.page_calls[0]["song_offset"] == 1
    assert legacy.search_all_calls == [
        {"query": "q", "limit": 2, "artist_count": 10, "album_count": 10}
    ]
    assert [t.id for t in result.tracks] == ["paged:1", "legacy:1"]


async def test_search_page_failure_is_isolated(library: LibraryService) -> None:
    broken = PagedFakeProvider("broken", error=RuntimeError("boom"))
    ok = FakeProvider("ok", tracks=[_track("ok", 1)])
    library._registry = _registry((broken, True, None), (ok, True, None))

    result = await library.search_all("q", song_offset=1)

    assert broken.page_calls == []
    assert [t.id for t in result.tracks] == ["ok:1"]


async def test_search_page_timeout_is_isolated(library: LibraryService) -> None:
    slow = PagedFakeProvider("slow", tracks=[_track("slow", 1)], delay=0.2)
    fast = PagedFakeProvider("fast", tracks=[_track("fast", 0), _track("fast", 1)])
    library._registry = _registry((slow, True, 0.01), (fast, True, 1.0))

    result = await library.search_all("q", song_offset=1)

    assert slow.page_calls == []
    assert [t.id for t in result.tracks] == ["fast:1"]


def test_search_targets_default_true_without_config() -> None:
    registry = ProviderRegistry()
    registry.register(FakeProvider("plain"))

    assert [p.id for p in registry.search_targets()] == ["plain"]


async def test_search_retries_transient_connect_error_once(
    library: LibraryService,
) -> None:
    flaky = FlakyProvider("flaky", failures=1, tracks=[_track("flaky", 1)])
    library._registry = _registry((flaky, True, None))

    tracks = await library.search("q")

    assert [t.id for t in tracks] == ["flaky:1"]
    assert flaky.calls == 2


async def test_search_skips_provider_that_keeps_failing_connect(
    library: LibraryService,
) -> None:
    broken = FlakyProvider("broken", failures=99)
    ok = FakeProvider("ok", tracks=[_track("ok", 1)])
    library._registry = _registry((broken, True, None), (ok, True, None))

    tracks = await library.search("q")

    assert [t.id for t in tracks] == ["ok:1"]
    assert broken.calls == 2


async def test_search_does_not_retry_timeout(library: LibraryService) -> None:
    slow = FlakyProvider("slow", failures=0, delay=0.2, tracks=[_track("slow", 1)])
    fast = FakeProvider("fast", tracks=[_track("fast", 1)])
    library._registry = _registry((slow, True, 0.01), (fast, True, 1.0))

    tracks = await library.search("q")

    assert [t.id for t in tracks] == ["fast:1"]
    assert slow.calls == 1


async def test_search_all_retries_transient_connect_error_once(
    library: LibraryService,
) -> None:
    flaky = FlakyProvider("flaky", failures=1, tracks=[_track("flaky", 1)])
    library._registry = _registry((flaky, True, None))

    result = await library.search_all("q")

    assert [t.id for t in result.tracks] == ["flaky:1"]
    assert flaky.calls == 2


async def test_search_all_raises_when_retry_also_fails(
    library: LibraryService,
) -> None:
    broken = FlakyProvider("broken", failures=99)
    library._registry = _registry((broken, True, None))

    with pytest.raises(ProviderUnavailableError) as exc_info:
        await library.search_all("q")

    assert exc_info.value.provider_ids == ["broken"]
    assert broken.calls == 2
