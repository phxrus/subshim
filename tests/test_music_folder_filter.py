"""musicFolderId filtering for getIndexes/getArtists/getAlbumArtists."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock
from xml.etree import ElementTree as ET

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from subshim.core.models import Album, Artist, Quality, StreamHandle, Track
from subshim.core.provider import MusicProvider, ProviderRegistry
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
    return LibraryService(registry, MagicMock())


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
