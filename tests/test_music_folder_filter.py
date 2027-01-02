"""musicFolderId filtering for browse, search and album-list endpoints."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock
from xml.etree import ElementTree as ET

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from subshim.core.models import Album, Artist, Quality, StreamHandle, Track
from subshim.core.provider import (
    MusicProvider,
    ProviderRegistry,
    SearchResult,
    UnsupportedOperation,
)
from subshim.services.library import LibraryService


class FolderProvider(MusicProvider):
    """Provider with a fixed artist list."""

    name = "FolderFake"

    def __init__(self, provider_id: str, artists: list[Artist]) -> None:
        self.id = provider_id  # type: ignore[misc]
        self._artists = artists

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
        return list(self._artists)


def _artist(name: str, provider: str, roles: list[str] | None = None) -> Artist:
    return Artist(id=f"{provider}:{name}", provider=provider, name=name, roles=roles)


def _library() -> LibraryService:
    registry = ProviderRegistry()
    registry.register(
        FolderProvider(
            "p1",
            [
                _artist("Alpha", "p1", roles=["albumartist"]),
                _artist("TrackOnly", "p1", roles=["artist"]),
            ],
        )
    )
    registry.register(
        FolderProvider(
            "p2",
            [
                _artist("Beta", "p2", roles=["albumartist"]),
                _artist("Gamma", "p2", roles=["artist"]),
            ],
        )
    )
    return LibraryService(registry, _storage())


def _names(indexes: list[Any]) -> list[str]:
    return [artist.name for idx in indexes for artist in idx.artists]


@pytest.mark.parametrize(
    ("method", "single", "multiple", "absent"),
    [
        (
            "get_indexes",
            ["Beta", "Gamma"],
            ["Alpha", "Beta", "Gamma", "TrackOnly"],
            ["Alpha", "Beta", "Gamma", "TrackOnly"],
        ),
        (
            "get_artists",
            ["Beta", "Gamma"],
            ["Alpha", "Beta", "Gamma", "TrackOnly"],
            ["Alpha", "Beta", "Gamma", "TrackOnly"],
        ),
        (
            "get_album_artists",
            ["Beta"],
            ["Alpha", "Beta"],
            ["Alpha", "Beta"],
        ),
    ],
)
async def test_service_music_folder_filter(
    method: str,
    single: list[str],
    multiple: list[str],
    absent: list[str],
) -> None:
    call = getattr(_library(), method)

    assert sorted(_names(await call(music_folder_ids=["p2"]))) == single
    assert sorted(_names(await call(music_folder_ids=["p1", "p2"]))) == multiple
    assert await call(music_folder_ids=["missing"]) == []
    assert sorted(_names(await call())) == absent
    assert sorted(_names(await call(music_folder_ids=[]))) == absent


def _response_names(response: Any, container: str, response_format: str) -> list[str]:
    if response_format == "xml":
        root = ET.fromstring(response.content)  # noqa: S314 - server XML
        assert root.findtext("status") == "ok"
        assert root.find(container) is not None
        return [
            node.text or "" for node in root.findall(f"{container}/index/artist/name")
        ]
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    return [
        entry["name"]
        for index in data[container]["index"]
        for entry in index.get("artist", [])
    ]


@pytest.mark.parametrize(
    ("path", "container", "single", "repeated", "absent"),
    [
        (
            "/rest/getIndexes.view",
            "indexes",
            ["Beta", "Gamma"],
            ["Alpha", "Beta", "Gamma", "TrackOnly"],
            ["Alpha", "Beta", "Gamma", "TrackOnly"],
        ),
        (
            "/rest/getArtists.view",
            "artists",
            ["Beta", "Gamma"],
            ["Alpha", "Beta", "Gamma", "TrackOnly"],
            ["Alpha", "Beta", "Gamma", "TrackOnly"],
        ),
        (
            "/rest/getAlbumArtists.view",
            "albumArtists",
            ["Beta"],
            ["Alpha", "Beta"],
            ["Alpha", "Beta"],
        ),
    ],
)
@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_router_music_folder_filter_repeated_and_unknown(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    container: str,
    single: list[str],
    repeated: list[str],
    absent: list[str],
    response_format: str,
) -> None:
    import subshim.api.routes as routes_module

    library = _library()
    monkeypatch.setattr(routes_module, "get_library", lambda: library)
    client = TestClient(app)
    extra = {"f": response_format}

    response = client.get(path, params=[("musicFolderId", "p2"), *extra.items()])
    assert sorted(_response_names(response, container, response_format)) == sorted(
        single
    )

    response = client.get(
        path,
        params=[
            ("musicFolderId", "p1"),
            ("musicFolderId", "p2"),
            *extra.items(),
        ],
    )
    assert sorted(_response_names(response, container, response_format)) == sorted(
        repeated
    )

    response = client.get(path, params=[("musicFolderId", "missing"), *extra.items()])
    assert _response_names(response, container, response_format) == []

    response = client.get(path, params=[("musicFolderId", ""), *extra.items()])
    assert sorted(_response_names(response, container, response_format)) == sorted(
        absent
    )


class SearchAlbumProvider(MusicProvider):
    """Provider serving one fixed track/album list, with call counters."""

    name = "SearchAlbumFake"

    def __init__(
        self,
        provider_id: str,
        *,
        tracks: list[Track] | None = None,
        albums: list[Album] | None = None,
        supported: bool = True,
    ) -> None:
        self.id = provider_id  # type: ignore[misc]
        self._tracks = list(tracks or [])
        self._albums = list(albums or [])
        self._supported = supported
        self.search_calls = 0
        self.album_list_calls = 0

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return await self._search(limit)

    async def search_all(
        self,
        query: str,
        *,
        limit: int = 20,
        artist_count: int = 10,
        album_count: int = 10,
    ) -> SearchResult:
        return SearchResult(tracks=await self._search(limit))

    async def _search(self, limit: int) -> list[Track]:
        self.search_calls += 1
        if not self._supported:
            raise UnsupportedOperation(f"{self.id}: search not supported")
        return self._tracks[:limit]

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

    async def get_album_list(
        self, list_type: str, *, size: int = 10, offset: int = 0
    ) -> list[Album]:
        self.album_list_calls += 1
        if not self._supported:
            raise UnsupportedOperation(f"{self.id}: album list not supported")
        return self._albums[offset : offset + size]


def _track(title: str, provider: str) -> Track:
    return Track(
        id=f"{provider}:{title}", provider=provider, title=title, artist=provider
    )


def _album(title: str, provider: str) -> Album:
    return Album(
        id=f"{provider}:{title}", provider=provider, title=title, artist=provider
    )


def _storage() -> MagicMock:
    storage = MagicMock()
    storage.get = AsyncMock(return_value=None)
    storage.cache_get = AsyncMock(return_value=None)
    storage.cache_set = AsyncMock()
    return storage


def _search_album_library() -> tuple[
    LibraryService, SearchAlbumProvider, SearchAlbumProvider
]:
    p1 = SearchAlbumProvider(
        "p1",
        tracks=[_track("One", "p1"), _track("Two", "p1")],
        albums=[_album("Album1a", "p1"), _album("Album1b", "p1")],
    )
    p2 = SearchAlbumProvider(
        "p2",
        tracks=[_track("Three", "p2")],
        albums=[_album("Album2", "p2")],
    )
    registry = ProviderRegistry()
    registry.register(p1, default=True)
    registry.register(p2)
    return LibraryService(registry, _storage()), p1, p2


async def test_service_search_all_music_folder_filter() -> None:
    library, p1, p2 = _search_album_library()

    result = await library.search_all("q", music_folder_ids=["p2"])
    assert [track.title for track in result.tracks] == ["Three"]
    assert (p1.search_calls, p2.search_calls) == (0, 1)

    result = await library.search_all("q", music_folder_ids=["p1"])
    assert [track.title for track in result.tracks] == ["One", "Two"]
    assert (p1.search_calls, p2.search_calls) == (1, 1)

    result = await library.search_all("q", music_folder_ids=["p1", "p2"])
    assert [track.title for track in result.tracks] == ["One", "Three", "Two"]
    assert (p1.search_calls, p2.search_calls) == (2, 2)

    missing = await library.search_all("q", music_folder_ids=["missing"])
    assert missing.tracks == []
    assert missing.artists == []
    assert missing.albums == []
    assert (p1.search_calls, p2.search_calls) == (2, 2)

    result = await library.search_all("q", music_folder_ids=[])
    assert [track.title for track in result.tracks] == ["One", "Three", "Two"]
    assert (p1.search_calls, p2.search_calls) == (3, 3)


async def test_service_get_album_list_music_folder_filter() -> None:
    library, p1, p2 = _search_album_library()

    albums = await library.get_album_list("newest", music_folder_ids=["p2"])
    assert [album.title for album in albums] == ["Album2"]
    assert (p1.album_list_calls, p2.album_list_calls) == (0, 1)

    albums = await library.get_album_list("newest", music_folder_ids=["p1"])
    assert [album.title for album in albums] == ["Album1a", "Album1b"]
    assert (p1.album_list_calls, p2.album_list_calls) == (1, 1)

    albums = await library.get_album_list("newest", music_folder_ids=["p1", "p2"])
    assert [album.title for album in albums] == ["Album1a", "Album2", "Album1b"]
    assert (p1.album_list_calls, p2.album_list_calls) == (2, 2)

    assert await library.get_album_list("newest", music_folder_ids=["missing"]) == []
    assert (p1.album_list_calls, p2.album_list_calls) == (2, 2)

    albums = await library.get_album_list("newest", music_folder_ids=[])
    assert [album.title for album in albums] == ["Album1a", "Album2", "Album1b"]
    assert (p1.album_list_calls, p2.album_list_calls) == (3, 3)


async def test_service_music_folder_filter_skips_unsupported_provider() -> None:
    registry = ProviderRegistry()
    ok = SearchAlbumProvider(
        "ok",
        tracks=[_track("Ok", "ok")],
        albums=[_album("OkAlbum", "ok")],
    )
    broken = SearchAlbumProvider("broken", supported=False)
    registry.register(ok, default=True)
    registry.register(broken, search_target=False)
    library = LibraryService(registry, _storage())

    result = await library.search_all("q", music_folder_ids=["broken"])
    assert result.tracks == []
    assert result.artists == []
    assert result.albums == []
    assert await library.get_album_list("newest", music_folder_ids=["broken"]) == []
    assert broken.search_calls == 1
    assert broken.album_list_calls == 1

    result = await library.search_all("q", music_folder_ids=["broken", "ok"])
    assert [track.title for track in result.tracks] == ["Ok"]
    albums = await library.get_album_list("newest", music_folder_ids=["broken", "ok"])
    assert [album.title for album in albums] == ["OkAlbum"]


def _search_titles(response: Any, container: str, response_format: str) -> list[str]:
    if response_format == "xml":
        root = ET.fromstring(response.content)  # noqa: S314 - server XML
        assert root.findtext("status") == "ok"
        assert root.find(container) is not None
        return [
            node.findtext("title") or "" for node in root.findall(f"{container}/song")
        ]
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    return [entry["title"] for entry in data[container].get("song", [])]


def _album_titles(response: Any, container: str, response_format: str) -> list[str]:
    if response_format == "xml":
        root = ET.fromstring(response.content)  # noqa: S314 - server XML
        assert root.findtext("status") == "ok"
        assert root.find(container) is not None
        return [
            node.findtext("name") or "" for node in root.findall(f"{container}/album")
        ]
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    return [entry["name"] for entry in data[container].get("album", [])]


@pytest.mark.parametrize(
    ("path", "container"),
    [
        ("/rest/search3.view", "searchResult3"),
        ("/rest/search2.view", "searchResult2"),
    ],
)
@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_router_search_music_folder_filter(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    container: str,
    response_format: str,
) -> None:
    import subshim.api.routes as routes_module

    library, _, _ = _search_album_library()
    monkeypatch.setattr(routes_module, "get_library", lambda: library)
    client = TestClient(app)
    extra = {"query": "q", "f": response_format}

    response = client.get(path, params=[("musicFolderId", "p2"), *extra.items()])
    assert sorted(_search_titles(response, container, response_format)) == ["Three"]

    response = client.get(
        path,
        params=[
            ("musicFolderId", "p1"),
            ("musicFolderId", "p2"),
            *extra.items(),
        ],
    )
    assert sorted(_search_titles(response, container, response_format)) == [
        "One",
        "Three",
        "Two",
    ]

    response = client.get(path, params=[("musicFolderId", "missing"), *extra.items()])
    assert _search_titles(response, container, response_format) == []

    response = client.get(path, params=[("musicFolderId", ""), *extra.items()])
    assert sorted(_search_titles(response, container, response_format)) == [
        "One",
        "Three",
        "Two",
    ]


@pytest.mark.parametrize(
    ("path", "container"),
    [
        ("/rest/getAlbumList.view", "albumList"),
        ("/rest/getAlbumList2.view", "albumList2"),
    ],
)
@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_router_album_list_music_folder_filter(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    container: str,
    response_format: str,
) -> None:
    import subshim.api.routes as routes_module

    library, _, _ = _search_album_library()
    monkeypatch.setattr(routes_module, "get_library", lambda: library)
    client = TestClient(app)
    extra = {"f": response_format}

    response = client.get(path, params=[("musicFolderId", "p2"), *extra.items()])
    assert sorted(_album_titles(response, container, response_format)) == ["Album2"]

    response = client.get(
        path,
        params=[
            ("musicFolderId", "p1"),
            ("musicFolderId", "p2"),
            *extra.items(),
        ],
    )
    assert sorted(_album_titles(response, container, response_format)) == [
        "Album1a",
        "Album1b",
        "Album2",
    ]

    response = client.get(path, params=[("musicFolderId", "missing"), *extra.items()])
    assert _album_titles(response, container, response_format) == []

    response = client.get(path, params=[("musicFolderId", ""), *extra.items()])
    assert sorted(_album_titles(response, container, response_format)) == [
        "Album1a",
        "Album1b",
        "Album2",
    ]
