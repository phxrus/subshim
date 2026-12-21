"""Tests for playlist write endpoints: create/update/deletePlaylist."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from subshim.api.main import get_app
from subshim.core.models import Album, Artist, Playlist, Track
from subshim.core.provider import MusicProvider, SearchResult
from subshim.providers.subsonic.api import SubsonicError


class StubProvider(MusicProvider):
    """Stub provider for the playlist write tests."""

    id = "stub"
    name = "Stub Provider"

    def __init__(self) -> None:
        self.created_playlists: list[dict[str, Any]] = []
        self.updated_playlists: list[dict[str, Any]] = []
        self.deleted_playlists: list[str] = []
        self._playlists: dict[str, Playlist] = {}
        self._playlist_counter = 0

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def search_all(
        self,
        query: str,
        *,
        limit: int = 20,
        artist_count: int = 10,
        album_count: int = 10,
    ) -> SearchResult:
        return SearchResult(tracks=[], artists=[], albums=[])

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Album | None:
        return None

    async def get_artist(self, artist_id: str) -> Artist | None:
        return None

    async def get_playlists(self) -> list[Playlist]:
        return list(self._playlists.values())

    async def get_playlist(self, playlist_id: str) -> Playlist | None:
        return self._playlists.get(playlist_id)

    async def create_playlist(
        self, name: str, *, song_ids: list[str] | None = None
    ) -> Playlist:
        self._playlist_counter += 1
        playlist_id = f"playlist_{self._playlist_counter}"
        playlist = Playlist(
            id=f"stub:{playlist_id}",
            provider="stub",
            name=name,
            song_count=len(song_ids or []),
        )
        self._playlists[playlist_id] = playlist
        self.created_playlists.append(
            {"name": name, "song_ids": song_ids or [], "playlist_id": playlist_id}
        )
        return playlist

    async def update_playlist(
        self,
        playlist_id: str,
        *,
        name: str | None = None,
        comment: str | None = None,
        song_ids: list[str] | None = None,
    ) -> None:
        if playlist_id not in self._playlists:
            raise SubsonicError(70, "Playlist not found")
        self.updated_playlists.append(
            {
                "playlist_id": playlist_id,
                "name": name,
                "comment": comment,
                "song_ids": song_ids,
            }
        )
        playlist = self._playlists[playlist_id]
        if name is not None:
            playlist.name = name
        if comment is not None:
            playlist.comment = comment
        if song_ids is not None:
            playlist.song_count = len(song_ids)

    async def delete_playlist(self, playlist_id: str) -> None:
        if playlist_id not in self._playlists:
            raise SubsonicError(70, "Playlist not found")
        del self._playlists[playlist_id]
        self.deleted_playlists.append(playlist_id)

    async def open_stream(self, track_id: str, *, quality: Any = None) -> Any:
        raise NotImplementedError

    async def get_cover(self, cover_id: str) -> bytes:
        raise NotImplementedError

    async def close(self) -> None:
        pass


@pytest.fixture
def app() -> FastAPI:
    import subshim.api.main as main_module
    from subshim.api.auth import get_current_client

    main_module._provider_registry = None
    main_module._storage = None
    main_module._library_service = None
    main_module._stream_service = None

    app = get_app()
    app.dependency_overrides[get_current_client] = lambda: "testuser"
    return app


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


@pytest.fixture
def stub_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> StubProvider:
    """Replace the provider in the registry with the stub."""
    import subshim.api.main as main_module
    from subshim.core.provider import ProviderRegistry

    stub = StubProvider()
    registry = ProviderRegistry()
    registry.register(stub, default=True)
    monkeypatch.setattr(main_module, "get_provider_registry", lambda: registry)
    return stub


def test_create_playlist(client: TestClient, stub_provider: StubProvider) -> None:
    """createPlaylist passes the name and songId to the provider
    and returns the created playlist object."""
    resp = client.get(
        "/rest/createPlaylist?name=My%20Playlist&songId=track1&songId=track2"
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["subsonic-response"]["status"] == "ok"
    playlist = data["subsonic-response"]["playlist"]
    assert playlist["id"] == "stub:playlist_1"
    assert playlist["name"] == "My Playlist"
    assert playlist["songCount"] == 2

    assert len(stub_provider.created_playlists) == 1
    created = stub_provider.created_playlists[0]
    assert created["name"] == "My Playlist"
    assert created["song_ids"] == ["track1", "track2"]


def test_update_playlist_not_found(
    client: TestClient, stub_provider: StubProvider
) -> None:
    """updatePlaylist with an unknown playlistId returns error code 70."""
    resp = client.get("/rest/updatePlaylist?playlistId=stub:unknown&name=New%20Name")
    assert resp.status_code == 200
    data = resp.json()
    # Subsonic returns 200 with an error inside
    assert "error" in data["subsonic-response"]
    assert data["subsonic-response"]["error"]["code"] == 70


def test_delete_playlist(client: TestClient, stub_provider: StubProvider) -> None:
    """deletePlaylist calls the provider and returns ok."""
    # First create the playlist
    create_resp = client.get("/rest/createPlaylist?name=To%20Delete")
    assert create_resp.status_code == 200
    created_id = stub_provider.created_playlists[0]["playlist_id"]

    # Now delete it
    resp = client.get(f"/rest/deletePlaylist?id=stub:{created_id}")
    assert resp.status_code == 200
    data = resp.json()
    assert data["subsonic-response"]["status"] == "ok"

    assert len(stub_provider.deleted_playlists) == 1
    assert stub_provider.deleted_playlists[0] == created_id
