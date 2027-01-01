"""Tests for getIndexes: grouping in LibraryService and the router."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock
from xml.etree import ElementTree as ET

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from subshim.core.models import Album, Artist, Quality, StreamHandle, Track
from subshim.core.provider import MusicProvider, ProviderRegistry
from subshim.services.library import LibraryService, ProviderUnavailableError


class FakeProvider(MusicProvider):
    """Provider with a predefined list of artists."""

    id = "fake"
    name = "Fake"

    def __init__(
        self, artists: list[Artist] | None = None, error: Exception | None = None
    ) -> None:
        self._artists = artists or []
        self._error = error

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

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

    async def get_all_artists(self) -> list[Artist]:
        if self._error is not None:
            raise self._error
        return self._artists


class LastModifiedProvider(FakeProvider):
    """Provider exposing the internal optional last-modified hook."""

    id = "fake_last_modified"

    def __init__(
        self,
        artists: list[Artist] | None = None,
        *,
        last_modified: str | None = None,
        hook_error: Exception | None = None,
    ) -> None:
        super().__init__(artists)
        self._last_modified = last_modified
        self._hook_error = hook_error

    async def get_library_last_modified(self) -> str | None:
        if self._hook_error is not None:
            raise self._hook_error
        return self._last_modified


def _artist(name: str, artist_id: str | None = None) -> Artist:
    return Artist(
        id=artist_id or f"fake:{name}",
        provider="fake",
        name=name,
    )


def _artist_with_roles(name: str, roles: list[str] | None) -> Artist:
    return Artist(
        id=f"fake:{name}",
        provider="fake",
        name=name,
        roles=roles,
    )


def _metadata_artist() -> Artist:
    return Artist(
        id="fake:Aphex Twin",
        provider="fake",
        name="Aphex Twin",
        cover_url="ar-aphex",
        album_count=3,
        roles=["albumartist", "artist", "maincredit"],
        sort_name="Aphex Twin",
        musicbrainz_id="mbid-aphex",
        artist_image_url="https://img.example/aphex.jpg",
    )


_METADATA_ENTRY = {
    "id": "fake:artist:Aphex Twin",
    "name": "Aphex Twin",
    "coverArt": "ar-aphex",
    "albumCount": 3,
    "roles": ["albumartist", "artist", "maincredit"],
    "sortName": "Aphex Twin",
    "musicBrainzId": "mbid-aphex",
    "artistImageUrl": "https://img.example/aphex.jpg",
    "created": "1970-01-01T00:00:00Z",
}


def _library(provider: MusicProvider) -> LibraryService:
    registry = ProviderRegistry()
    registry.register(provider)
    return LibraryService(registry, _storage())


def _storage() -> MagicMock:
    storage = MagicMock()
    storage.cache_get = AsyncMock(return_value=None)
    storage.cache_set = AsyncMock()
    return storage


async def test_grouping_by_first_letter() -> None:
    """Aphex Twin, Björk, 2Pac, !!! → groups A, B, #."""
    library = _library(
        FakeProvider(
            [
                _artist("Aphex Twin"),
                _artist("Björk"),
                _artist("2Pac"),
                _artist("!!!"),
            ]
        )
    )

    indexes = await library.get_indexes()

    assert [idx.name for idx in indexes] == ["#", "A", "B"]
    assert [a.name for a in indexes[0].artists] == ["!!!", "2Pac"]
    assert [a.name for a in indexes[1].artists] == ["Aphex Twin"]
    assert [a.name for a in indexes[2].artists] == ["Björk"]


async def test_sorting_groups_and_artists() -> None:
    """Groups in alphabetical order, artists inside a group case-insensitively."""
    library = _library(
        FakeProvider(
            [
                _artist("beta"),
                _artist("Alpha"),
                _artist("apricot"),
                _artist("9 Lives"),
            ]
        )
    )

    indexes = await library.get_indexes()

    assert [idx.name for idx in indexes] == ["#", "A", "B"]
    assert [a.name for a in indexes[1].artists] == ["Alpha", "apricot"]
    assert [a.name for a in indexes[2].artists] == ["beta"]


async def test_duplicate_artists_collapsed() -> None:
    """Identical names collapse into one artist."""
    library = _library(
        FakeProvider(
            [
                _artist("Aphex Twin", "fake:1"),
                _artist("Aphex Twin", "fake:2"),
            ]
        )
    )

    indexes = await library.get_indexes()

    assert len(indexes) == 1
    assert len(indexes[0].artists) == 1


async def test_empty_library() -> None:
    """Empty library → []."""
    assert await _library(FakeProvider()).get_indexes() == []


async def test_provider_error_returns_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Provider error → a warning and [] (not an exception)."""
    import subshim.services.library as library_module

    logger = MagicMock()
    monkeypatch.setattr(library_module, "logger", logger)

    library = _library(FakeProvider(error=RuntimeError("upstream down")))

    assert await library.get_indexes() == []
    logger.warning.assert_called_once()


async def test_get_indexes_aggregates_all_artist_providers() -> None:
    first = FakeProvider([_artist("Alpha")])
    first.id = "first"  # type: ignore[misc]
    second = FakeProvider([_artist("Beta")])
    second.id = "second"  # type: ignore[misc]
    registry = ProviderRegistry()
    registry.register(first, default=True)
    registry.register(second, default=False)
    library = LibraryService(registry, MagicMock())

    indexes = await library.get_indexes()

    assert sorted(a.name for idx in indexes for a in idx.artists) == ["Alpha", "Beta"]
    single = await library.get_indexes(first)
    assert [a.name for idx in single for a in idx.artists] == ["Alpha"]


async def test_get_indexes_keeps_working_provider_on_error() -> None:
    failing = FakeProvider([], error=RuntimeError("upstream down"))
    failing.id = "failing"  # type: ignore[misc]
    healthy = FakeProvider([_artist("Beta")])
    healthy.id = "healthy"  # type: ignore[misc]
    registry = ProviderRegistry()
    registry.register(failing, default=True)
    registry.register(healthy, default=False)
    library = LibraryService(registry, MagicMock())

    indexes = await library.get_indexes()

    assert [a.name for idx in indexes for a in idx.artists] == ["Beta"]


async def test_album_artists_filters_role_case_insensitively() -> None:
    """Keeps artists whose roles contain albumartist, grouped like indexes."""
    library = _library(
        FakeProvider(
            [
                _artist_with_roles("Aphex Twin", ["albumartist", "artist"]),
                _artist_with_roles("Björk", ["AlbumArtist"]),
                _artist_with_roles("2Pac", ["artist", "maincredit"]),
                _artist_with_roles("Other", ["arranger"]),
            ]
        )
    )

    indexes = await library.get_album_artists()

    assert [idx.name for idx in indexes] == ["A", "B"]
    assert [a.name for a in indexes[0].artists] == ["Aphex Twin"]
    assert [a.name for a in indexes[1].artists] == ["Björk"]


@pytest.mark.parametrize("roles", [None, []])
async def test_album_artists_without_roles_matches_indexes(
    roles: list[str] | None,
) -> None:
    """No roles metadata → the same list as getIndexes (ADR-0033 deviation)."""
    library = _library(
        FakeProvider(
            [
                _artist_with_roles("Aphex Twin", roles),
                _artist_with_roles("Björk", roles),
            ]
        )
    )

    assert await library.get_album_artists() == await library.get_indexes()


async def test_album_artists_keeps_no_role_artists_alongside_roles() -> None:
    library = _library(
        FakeProvider(
            [
                _artist_with_roles("No Roles", None),
                _artist_with_roles("Empty Roles", []),
                _artist_with_roles("Album Artist", ["albumartist"]),
                _artist_with_roles("Track Artist", ["artist"]),
            ]
        )
    )

    indexes = await library.get_album_artists()

    names = [a.name for idx in indexes for a in idx.artists]
    assert names == ["Album Artist", "Empty Roles", "No Roles"]


async def test_album_artists_aggregates_all_participants() -> None:
    """Album artists are aggregated across search-target providers."""

    class FallbackProvider(FakeProvider):
        id = "fake_fallback"

    fallback = FallbackProvider(
        [
            Artist(
                id="fake_fallback:Fallback Album Artist",
                provider="fake_fallback",
                name="Fallback Album Artist",
                roles=["albumartist"],
            )
        ]
    )
    default = FakeProvider(
        [_artist_with_roles("Default Album Artist", ["albumartist"])]
    )
    registry = ProviderRegistry()
    registry.register(fallback)
    registry.register(default, default=True)
    library = LibraryService(registry, _storage())

    indexes = await library.get_album_artists()

    assert [a.name for idx in indexes for a in idx.artists] == [
        "Default Album Artist",
        "Fallback Album Artist",
    ]
    assert [a.id for idx in indexes for a in idx.artists] == [
        "fake:Default Album Artist",
        "fake_fallback:Fallback Album Artist",
    ]


async def test_album_artists_empty_library() -> None:
    assert await _library(FakeProvider()).get_album_artists() == []


async def test_album_artists_without_provider_returns_empty() -> None:
    library = LibraryService(ProviderRegistry(), MagicMock())

    assert await library.get_album_artists() == []


async def test_album_artists_all_providers_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subshim.services.library as library_module

    logger = MagicMock()
    monkeypatch.setattr(library_module, "logger", logger)

    library = _library(FakeProvider(error=RuntimeError("upstream down")))

    with pytest.raises(ProviderUnavailableError):
        await library.get_album_artists()
    logger.warning.assert_called_once()


async def test_library_last_modified_uses_default_provider_hook() -> None:
    """The default provider's internal optional hook supplies the timestamp."""
    fallback = FakeProvider([_artist("Aphex Twin")])
    default = LastModifiedProvider(
        [_artist("Björk")], last_modified="2026-12-20T18:45:00Z"
    )
    registry = ProviderRegistry()
    registry.register(fallback)
    registry.register(default, default=True)
    library = LibraryService(registry, MagicMock())

    assert await library.get_library_last_modified() == "2026-12-20T18:45:00Z"


async def test_library_last_modified_uses_explicit_provider() -> None:
    provider = LastModifiedProvider(
        [_artist("Björk")], last_modified="2026-12-20T18:45:00Z"
    )
    library = _library(FakeProvider())

    assert await library.get_library_last_modified(provider) == "2026-12-20T18:45:00Z"


async def test_library_last_modified_without_hook_returns_none() -> None:
    assert await _library(FakeProvider()).get_library_last_modified() is None


async def test_library_last_modified_without_provider_returns_none() -> None:
    library = LibraryService(ProviderRegistry(), MagicMock())

    assert await library.get_library_last_modified() is None


@pytest.mark.parametrize("value", [None, ""])
async def test_library_last_modified_ignores_empty_hook_values(
    value: str | None,
) -> None:
    library = _library(LastModifiedProvider(last_modified=value))

    assert await library.get_library_last_modified() is None


async def test_library_last_modified_hook_error_returns_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subshim.services.library as library_module

    logger = MagicMock()
    monkeypatch.setattr(library_module, "logger", logger)
    library = _library(
        LastModifiedProvider(hook_error=RuntimeError("scan status unavailable"))
    )

    assert await library.get_library_last_modified() is None
    logger.warning.assert_called_once()


@pytest.fixture
def app() -> FastAPI:
    """App with authentication disabled."""
    import subshim.api.main as main_module

    main_module._provider_registry = None
    main_module._storage = None
    main_module._library_service = None
    main_module._stream_service = None

    from subshim.api.auth import get_current_client

    app = main_module.get_app()
    app.dependency_overrides[get_current_client] = lambda: "testuser"
    return app


def test_router_getindexes_returns_artists(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GET /rest/getIndexes.view returns a non-empty index[0].artist[]."""
    import subshim.api.routes as routes_module

    library = _library(FakeProvider([_artist("Aphex Twin"), _artist("Björk")]))
    monkeypatch.setattr(routes_module, "get_library", lambda: library)

    client = TestClient(app)
    response = client.get("/rest/getIndexes.view")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    assert data["indexes"]["ignoredArticles"] == ""
    index = data["indexes"]["index"]
    assert index[0]["name"] == "A"
    assert index[0]["artist"] == [
        {
            "id": "fake:artist:Aphex Twin",
            "name": "Aphex Twin",
            "albumCount": 0,
            "created": "1970-01-01T00:00:00Z",
        }
    ]
    assert [entry["name"] for entry in index] == ["A", "B"]
    assert data["indexes"]["lastModified"] == "2026-01-01T00:00:00Z"


@pytest.mark.parametrize(
    ("path", "container"),
    [("getIndexes", "indexes"), ("getArtists", "artists")],
)
@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_router_indexes_use_provider_last_modified(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    container: str,
    response_format: str,
) -> None:
    import subshim.api.routes as routes_module

    timestamp = "2026-12-20T18:45:00Z"
    library = _library(
        LastModifiedProvider([_artist("Aphex Twin")], last_modified=timestamp)
    )
    monkeypatch.setattr(routes_module, "get_library", lambda: library)

    response = TestClient(app).get(f"/rest/{path}", params={"f": response_format})

    assert response.status_code == 200
    if response_format == "xml":
        root = ET.fromstring(response.content)  # noqa: S314 - server XML
        assert root.findtext(f"{container}/lastModified") == timestamp
    else:
        data = response.json()["subsonic-response"]
        assert data[container]["lastModified"] == timestamp


@pytest.mark.parametrize(
    ("path", "container"),
    [("getIndexes", "indexes"), ("getArtists", "artists")],
)
@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_router_indexes_fall_back_when_last_modified_unavailable(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    container: str,
    response_format: str,
) -> None:
    import subshim.api.routes as routes_module

    library = _library(
        LastModifiedProvider([_artist("Aphex Twin")], last_modified=None)
    )
    monkeypatch.setattr(routes_module, "get_library", lambda: library)

    response = TestClient(app).get(f"/rest/{path}", params={"f": response_format})

    assert response.status_code == 200
    if response_format == "xml":
        root = ET.fromstring(response.content)  # noqa: S314 - server XML
        assert root.findtext(f"{container}/lastModified") == "2026-01-01T00:00:00Z"
    else:
        data = response.json()["subsonic-response"]
        assert data[container]["lastModified"] == "2026-01-01T00:00:00Z"


def test_router_indexes_keep_artists_when_last_modified_hook_fails(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subshim.api.routes as routes_module

    library = _library(
        LastModifiedProvider(
            [_artist("Aphex Twin")],
            hook_error=RuntimeError("scan status unavailable"),
        )
    )
    monkeypatch.setattr(routes_module, "get_library", lambda: library)

    response = TestClient(app).get("/rest/getIndexes")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    assert data["indexes"]["lastModified"] == "2026-01-01T00:00:00Z"
    assert data["indexes"]["index"][0]["artist"][0]["name"] == "Aphex Twin"


def test_artist_entry_mapping_present_and_absent_fields() -> None:
    """Artist entry mapping carries the list metadata and omits absent fields."""
    from subshim.api.models import artist_entry_from_artist

    rich = artist_entry_from_artist(_metadata_artist()).model_dump(
        mode="json", exclude_none=True
    )
    assert rich == _METADATA_ENTRY

    minimal = artist_entry_from_artist(_artist("Minimal")).model_dump(
        mode="json", exclude_none=True
    )
    assert minimal == {
        "id": "fake:artist:Minimal",
        "name": "Minimal",
        "albumCount": 0,
        "created": "1970-01-01T00:00:00Z",
    }


@pytest.mark.parametrize(
    ("path", "container"),
    [
        ("/rest/getIndexes.view", "indexes"),
        ("/rest/getArtists.view", "artists"),
    ],
)
def test_router_artist_lists_include_metadata(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    container: str,
) -> None:
    """getIndexes and getArtists map the artist list metadata fields."""
    import subshim.api.routes as routes_module

    library = _library(FakeProvider([_metadata_artist(), _artist("Minimal")]))
    monkeypatch.setattr(routes_module, "get_library", lambda: library)

    client = TestClient(app)
    response = client.get(path)

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    artists = {
        entry["name"]: entry
        for index in data[container]["index"]
        for entry in index["artist"]
    }
    assert artists["Aphex Twin"] == _METADATA_ENTRY
    assert artists["Minimal"] == {
        "id": "fake:artist:Minimal",
        "name": "Minimal",
        "albumCount": 0,
        "created": "1970-01-01T00:00:00Z",
    }


def test_default_get_all_artists_uses_search_all() -> None:
    """The default implementation takes artists from search_all."""
    from subshim.core.provider import SearchResult

    class SearchOnlyProvider(FakeProvider):
        async def get_all_artists(self) -> list[Artist]:
            return await MusicProvider.get_all_artists(self)

        async def search_all(
            self,
            query: str,
            *,
            limit: int = 20,
            artist_count: int = 10,
            album_count: int = 10,
        ) -> SearchResult:
            assert query == ""
            return SearchResult(artists=[_artist("Aphex Twin")])

    artists = asyncio.run(MusicProvider.get_all_artists(SearchOnlyProvider()))
    assert [a.name for a in artists] == ["Aphex Twin"]


@pytest.mark.parametrize(
    "path",
    ["/rest/getAlbumArtists", "/rest/getAlbumArtists.view"],
)
def test_router_get_album_artists_filters_and_groups(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """GET /rest/getAlbumArtists returns album artists in the albumArtists shape."""
    import subshim.api.routes as routes_module

    library = _library(
        FakeProvider(
            [
                _metadata_artist(),
                _artist("Minimal"),
                _artist_with_roles("Only Track Artist", ["artist"]),
                _artist_with_roles("Case Album Artist", ["AlbumArtist"]),
            ]
        )
    )
    monkeypatch.setattr(routes_module, "get_library", lambda: library)

    response = TestClient(app).get(path)

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    album_artists = data["albumArtists"]
    assert set(album_artists) == {"ignoredArticles", "index"}
    assert album_artists["ignoredArticles"] == ""
    entries = {
        entry["name"]: entry
        for index in album_artists["index"]
        for entry in index["artist"]
    }
    assert entries["Aphex Twin"] == _METADATA_ENTRY
    assert entries["Minimal"] == {
        "id": "fake:artist:Minimal",
        "name": "Minimal",
        "albumCount": 0,
        "created": "1970-01-01T00:00:00Z",
    }
    assert entries["Case Album Artist"]["roles"] == ["AlbumArtist"]
    assert "Only Track Artist" not in entries
    assert [index["name"] for index in album_artists["index"]] == ["A", "C", "M"]


def test_router_get_album_artists_returns_same_list_as_get_artists_without_roles(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No roles metadata → getAlbumArtists mirrors getArtists."""
    import subshim.api.routes as routes_module

    library = _library(FakeProvider([_artist("Aphex Twin"), _artist("Björk")]))
    monkeypatch.setattr(routes_module, "get_library", lambda: library)

    client = TestClient(app)
    artists = client.get("/rest/getArtists").json()["subsonic-response"]["artists"]
    album_artists = client.get("/rest/getAlbumArtists").json()["subsonic-response"][
        "albumArtists"
    ]

    assert artists["ignoredArticles"] == ""
    assert album_artists["ignoredArticles"] == ""
    assert album_artists["index"] == artists["index"]


@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_router_get_album_artists_formats(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, response_format: str
) -> None:
    import subshim.api.routes as routes_module

    library = _library(FakeProvider([_metadata_artist()]))
    monkeypatch.setattr(routes_module, "get_library", lambda: library)

    response = TestClient(app).get(
        "/rest/getAlbumArtists.view", params={"f": response_format}
    )

    assert response.status_code == 200
    if response_format == "xml":
        root = ET.fromstring(response.content)  # noqa: S314 - server XML
        assert root.find("albumArtists") is not None
        assert (root.findtext("albumArtists/ignoredArticles") or "") == ""
        assert root.findtext("albumArtists/index/artist/id") == (
            "fake:artist:Aphex Twin"
        )
        assert root.findtext("albumArtists/index/artist/name") == "Aphex Twin"
        assert root.findtext("albumArtists/index/artist/roles") == "albumartist"
    else:
        data = response.json()["subsonic-response"]
        assert data["albumArtists"]["ignoredArticles"] == ""
        assert data["albumArtists"]["index"][0]["artist"][0] == _METADATA_ENTRY


@pytest.mark.parametrize("path", ["getIndexes", "getArtists"])
@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_router_indexes_formats_include_ignored_articles(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    response_format: str,
) -> None:
    import subshim.api.routes as routes_module

    library = _library(FakeProvider([_artist("Aphex Twin")]))
    monkeypatch.setattr(routes_module, "get_library", lambda: library)

    response = TestClient(app).get(f"/rest/{path}.view", params={"f": response_format})

    assert response.status_code == 200
    container = "indexes" if path == "getIndexes" else "artists"
    if response_format == "xml":
        root = ET.fromstring(response.content)  # noqa: S314 - server XML
        assert root.find(container) is not None
        assert (root.findtext(f"{container}/ignoredArticles") or "") == ""
    else:
        data = response.json()["subsonic-response"]
        assert data[container]["ignoredArticles"] == ""
