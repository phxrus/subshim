"""Tests for playlist write endpoints: create/update/deletePlaylist."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from subshim.api.main import get_app
from subshim.core.models import Album, Artist, Playlist, Track
from subshim.core.provider import (
    MusicProvider,
    ProviderFeature,
    SearchResult,
    UnsupportedOperation,
)
from subshim.providers.subsonic.api import SubsonicError
from subshim.providers.subsonic.provider import SubsonicUpstreamProvider


class StubProvider(MusicProvider):
    """Stub provider for the playlist write tests."""

    id = "stub"
    name = "Stub Provider"
    capabilities = frozenset({ProviderFeature.PLAYLISTS})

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
            id=f"{self.id}:{playlist_id}",
            provider=self.id,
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
        song_indexes_to_add: list[int] | None = None,
        remove_song_ids: list[str] | None = None,
        remove_song_indexes: list[int] | None = None,
    ) -> None:
        if playlist_id not in self._playlists:
            raise SubsonicError(70, "Playlist not found")
        self.updated_playlists.append(
            {
                "playlist_id": playlist_id,
                "name": name,
                "comment": comment,
                "song_ids": song_ids,
                "song_indexes_to_add": song_indexes_to_add,
                "remove_song_ids": remove_song_ids,
                "remove_song_indexes": remove_song_indexes,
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
    assert playlist["id"] == "stub:playlist:playlist_1"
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


def _create_playlist_id(client: TestClient) -> str:
    resp = client.get("/rest/createPlaylist?name=Playlist&songId=s1")
    assert resp.status_code == 200
    data = resp.json()
    return str(data["subsonic-response"]["playlist"]["id"])


def test_update_playlist_remove_by_id_and_index(
    client: TestClient, stub_provider: StubProvider
) -> None:
    """Standard remove params accept multiple ids/indexes in request order."""
    playlist_id = _create_playlist_id(client)
    resp = client.get(
        "/rest/updatePlaylist"
        f"?playlistId={playlist_id}"
        "&songIdToRemove=s1&songIdToRemove=s2"
        "&songIndexToRemove=2&songIndexToRemove=0"
    )
    assert resp.status_code == 200
    assert resp.json()["subsonic-response"]["status"] == "ok"
    assert stub_provider.updated_playlists[-1] == {
        "playlist_id": "playlist_1",
        "name": None,
        "comment": None,
        "song_ids": None,
        "song_indexes_to_add": None,
        "remove_song_ids": ["s1", "s2"],
        "remove_song_indexes": [2, 0],
    }


def test_update_playlist_combined_remove_and_add(
    client: TestClient, stub_provider: StubProvider
) -> None:
    """Removals and additions share one deterministic provider call."""
    playlist_id = _create_playlist_id(client)
    resp = client.get(
        "/rest/updatePlaylist"
        f"?playlistId={playlist_id}"
        "&songIdToAdd=n1&songIdToAdd=n2"
        "&songIndexToAdd=0&songIndexToAdd=2"
        "&songIdToRemove=old1&songIdToRemove=old2"
        "&songIndexToRemove=3&songIndexToRemove=1"
    )
    assert resp.status_code == 200
    assert resp.json()["subsonic-response"]["status"] == "ok"
    assert stub_provider.updated_playlists[-1] == {
        "playlist_id": "playlist_1",
        "name": None,
        "comment": None,
        "song_ids": ["n1", "n2"],
        "song_indexes_to_add": [0, 2],
        "remove_song_ids": ["old1", "old2"],
        "remove_song_indexes": [3, 1],
    }


def test_update_playlist_legacy_songid_still_adds(
    client: TestClient, stub_provider: StubProvider
) -> None:
    """Legacy songId remains an alias for songIdToAdd."""
    playlist_id = _create_playlist_id(client)
    resp = client.get(
        f"/rest/updatePlaylist?playlistId={playlist_id}&songId=t1&songId=t2"
    )
    assert resp.status_code == 200
    recorded = stub_provider.updated_playlists[-1]
    assert recorded["song_ids"] == ["t1", "t2"]
    assert recorded["remove_song_ids"] is None
    assert recorded["remove_song_indexes"] is None


def test_update_playlist_standard_add_wins_over_legacy_songid(
    client: TestClient, stub_provider: StubProvider
) -> None:
    """songIdToAdd takes precedence when both add aliases are supplied."""
    playlist_id = _create_playlist_id(client)
    resp = client.get(
        f"/rest/updatePlaylist?playlistId={playlist_id}"
        "&songId=legacy&songIdToAdd=standard"
    )
    assert resp.status_code == 200
    recorded = stub_provider.updated_playlists[-1]
    assert recorded["song_ids"] == ["standard"]


def test_create_playlist_accepts_both_song_id_forms(
    client: TestClient, stub_provider: StubProvider
) -> None:
    """Legacy and canonical song ids resolve to the same provider-qualified id."""
    resp = client.get(
        "/rest/createPlaylist?name=Ids"
        "&songId=stub:raw-1"
        "&songId=stub:song:raw-2"
        "&songId=stub:track:raw-3"
        "&songId=stub:album:raw-4"
    )
    assert resp.status_code == 200
    assert resp.json()["subsonic-response"]["status"] == "ok"
    assert stub_provider.created_playlists[-1]["song_ids"] == [
        "stub:raw-1",
        "stub:raw-2",
        "stub:raw-3",
        "stub:album:raw-4",
    ]


def test_update_playlist_add_and_remove_normalize_song_ids(
    client: TestClient, stub_provider: StubProvider
) -> None:
    """Add and remove lists accept canonical and legacy song ids alike."""
    playlist_id = _create_playlist_id(client)
    resp = client.get(
        "/rest/updatePlaylist"
        f"?playlistId={playlist_id}"
        "&songIdToAdd=stub:song:new-1&songIdToAdd=stub:track:new-2"
        "&songIdToRemove=stub:song:old-1&songIdToRemove=stub:track:old-2"
    )
    assert resp.status_code == 200
    assert resp.json()["subsonic-response"]["status"] == "ok"
    recorded = stub_provider.updated_playlists[-1]
    assert recorded["song_ids"] == ["stub:new-1", "stub:new-2"]
    assert recorded["remove_song_ids"] == ["stub:old-1", "stub:old-2"]


@pytest.mark.asyncio
async def test_create_playlist_provider_strips_song_kind_for_upstream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The provider sends raw upstream ids for both legacy and canonical ids."""
    provider = SubsonicUpstreamProvider({"url": "http://subsonic.example.com"})
    captured: dict[str, Any] = {}

    async def fake_create_playlist(name: str, song_ids: list[str]) -> dict[str, Any]:
        captured["song_ids"] = song_ids
        return {"playlist": {"id": "pl-1", "name": name}}

    monkeypatch.setattr(provider._api, "create_playlist", fake_create_playlist)

    playlist = await provider.create_playlist(
        "New",
        song_ids=[
            "subsonic_upstream:raw-1",
            "subsonic_upstream:song:raw-2",
            "subsonic_upstream:track:raw-3",
        ],
    )

    assert captured["song_ids"] == ["raw-1", "raw-2", "raw-3"]
    assert playlist.id == "subsonic_upstream:pl-1"


@pytest.mark.asyncio
async def test_update_playlist_provider_accepts_both_forms_for_add_and_remove(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Provider add and id-removal accept canonical and legacy song ids."""
    provider = SubsonicUpstreamProvider({"url": "http://subsonic.example.com"})
    captured: dict[str, Any] = {}

    async def fake_get_playlist(playlist_id: str) -> dict[str, Any]:
        assert playlist_id == "pl1"
        return {
            "playlist": {
                "id": "pl1",
                "name": "P",
                "entry": [
                    {"id": "old-1", "title": "One"},
                    {"id": "old-2", "title": "Two"},
                ],
            }
        }

    async def fake_update_playlist(playlist_id: str, **kwargs: Any) -> dict[str, Any]:
        captured.update(kwargs)
        return {"status": "ok"}

    monkeypatch.setattr(provider._api, "get_playlist", fake_get_playlist)
    monkeypatch.setattr(provider._api, "update_playlist", fake_update_playlist)

    await provider.update_playlist(
        "pl1",
        song_ids=["subsonic_upstream:song:new-1", "subsonic_upstream:new-2"],
        remove_song_ids=[
            "subsonic_upstream:track:old-1",
            "subsonic_upstream:old-2",
        ],
    )

    assert captured["song_ids"] == ["new-1", "new-2"]
    assert captured["remove_song_indexes"] == [1, 0]
    assert "remove_song_ids" not in captured


@pytest.mark.parametrize("param", ["songIndexToAdd", "songIndexToRemove"])
@pytest.mark.parametrize("value", ["-1", "abc", ""])
def test_update_playlist_invalid_index_returns_code_10(
    client: TestClient,
    stub_provider: StubProvider,
    param: str,
    value: str,
) -> None:
    playlist_id = _create_playlist_id(client)
    resp = client.get(f"/rest/updatePlaylist?playlistId={playlist_id}&{param}={value}")
    assert resp.status_code == 200
    error = resp.json()["subsonic-response"]["error"]
    assert error["code"] == 10
    assert param in error["message"]
    assert len(stub_provider.updated_playlists) == 0


def test_delete_playlist(client: TestClient, stub_provider: StubProvider) -> None:
    """deletePlaylist calls the provider and returns ok."""
    # First create the playlist
    create_resp = client.get("/rest/createPlaylist?name=To%20Delete")
    assert create_resp.status_code == 200
    created_id = create_resp.json()["subsonic-response"]["playlist"]["id"]

    # Now delete it
    resp = client.get(f"/rest/deletePlaylist?id={created_id}")
    assert resp.status_code == 200
    data = resp.json()
    assert data["subsonic-response"]["status"] == "ok"

    assert len(stub_provider.deleted_playlists) == 1
    assert stub_provider.deleted_playlists[0] == "playlist_1"


class OtherStubProvider(StubProvider):
    """Second capable provider for routing tests."""

    id = "other"
    name = "Other Stub Provider"


class NoCapabilityProvider(StubProvider):
    """Provider that implements playlist methods without PLAYLISTS."""

    id = "nopl"
    name = "No Playlists Provider"
    capabilities = frozenset()


class ReadOnlyPlaylistsProvider(MusicProvider):
    """Provider that declares PLAYLISTS but only implements reads."""

    id = "readonly"
    name = "Read Only Playlists Provider"
    capabilities = frozenset({ProviderFeature.PLAYLISTS})

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Album | None:
        return None

    async def get_artist(self, artist_id: str) -> Artist | None:
        return None

    async def get_playlists(self) -> list[Playlist]:
        return []

    async def get_playlist(self, playlist_id: str) -> Playlist | None:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> Any:
        raise NotImplementedError

    async def get_cover(self, cover_id: str) -> bytes:
        raise NotImplementedError

    async def close(self) -> None:
        pass


class UnsupportedWritesProvider(StubProvider):
    """Provider whose write overrides raise UnsupportedOperation."""

    id = "unsupported"
    name = "Unsupported Writes Provider"

    async def create_playlist(
        self, name: str, *, song_ids: list[str] | None = None
    ) -> Playlist:
        raise UnsupportedOperation("writes unsupported")

    async def update_playlist(
        self,
        playlist_id: str,
        *,
        name: str | None = None,
        comment: str | None = None,
        song_ids: list[str] | None = None,
        song_indexes_to_add: list[int] | None = None,
        remove_song_ids: list[str] | None = None,
        remove_song_indexes: list[int] | None = None,
    ) -> None:
        raise UnsupportedOperation("writes unsupported")

    async def delete_playlist(self, playlist_id: str) -> None:
        raise UnsupportedOperation("writes unsupported")


def _use_registry(
    monkeypatch: pytest.MonkeyPatch,
    *providers: StubProvider | ReadOnlyPlaylistsProvider,
) -> None:
    from subshim.core.provider import ProviderRegistry

    registry = ProviderRegistry()
    for index, provider in enumerate(providers):
        registry.register(provider, default=index == 0)
    import subshim.api.routes as routes_module

    monkeypatch.setattr(routes_module, "get_provider_registry", lambda: registry)


def test_create_playlist_falls_back_to_capable_provider(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    incapable = NoCapabilityProvider()
    other = OtherStubProvider()
    _use_registry(monkeypatch, incapable, other)

    resp = client.get("/rest/createPlaylist?name=New")

    data = resp.json()["subsonic-response"]
    assert data["status"] == "ok"
    assert data["playlist"]["id"].startswith("other:")
    assert incapable.created_playlists == []
    assert other.created_playlists == [
        {"name": "New", "song_ids": [], "playlist_id": "playlist_1"}
    ]


def test_create_playlist_falls_back_when_default_has_no_write_method(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    readonly = ReadOnlyPlaylistsProvider()
    other = OtherStubProvider()
    _use_registry(monkeypatch, readonly, other)

    resp = client.get("/rest/createPlaylist?name=New&songId=other:t1")

    data = resp.json()["subsonic-response"]
    assert data["status"] == "ok"
    assert data["playlist"]["id"].startswith("other:")
    assert other.created_playlists == [
        {"name": "New", "song_ids": ["other:t1"], "playlist_id": "playlist_1"}
    ]


def test_create_playlist_rejects_read_only_provider(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_registry(monkeypatch, ReadOnlyPlaylistsProvider())

    resp = client.get("/rest/createPlaylist?name=New")

    data = resp.json()["subsonic-response"]
    assert data["status"] == "failed"
    assert data["error"]["code"] == 0
    assert data["error"]["message"] == "No provider available"


@pytest.mark.parametrize(
    ("path", "prefix"),
    [
        ("/rest/createPlaylist?name=New", "Create playlist failed:"),
        (
            "/rest/updatePlaylist?playlistId=unsupported:playlist:pl&name=New",
            "Update playlist failed:",
        ),
        ("/rest/deletePlaylist?id=unsupported:playlist:pl", "Delete playlist failed:"),
    ],
)
def test_playlist_writes_catch_unsupported_operation(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    prefix: str,
) -> None:
    _use_registry(monkeypatch, UnsupportedWritesProvider())

    resp = client.get(path)

    data = resp.json()["subsonic-response"]
    assert data["status"] == "failed"
    assert data["error"]["code"] == 0
    assert data["error"]["message"] == f"{prefix} writes unsupported"


def test_update_playlist_routes_by_provider_prefix(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    default = StubProvider()
    default._playlists["pl-default"] = Playlist(
        id="stub:pl-default", provider="stub", name="Default"
    )
    other = OtherStubProvider()
    other._playlists["pl-other"] = Playlist(
        id="other:pl-other", provider="other", name="Other"
    )
    _use_registry(monkeypatch, default, other)

    resp = client.get(
        "/rest/updatePlaylist?playlistId=other:playlist:pl-other&name=Renamed"
    )

    assert resp.json()["subsonic-response"]["status"] == "ok"
    assert other.updated_playlists[-1]["playlist_id"] == "pl-other"
    assert default.updated_playlists == []


def test_update_playlist_legacy_id_routes_by_provider_prefix(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    default = StubProvider()
    other = OtherStubProvider()
    other._playlists["pl-other"] = Playlist(
        id="other:pl-other", provider="other", name="Other"
    )
    _use_registry(monkeypatch, default, other)

    resp = client.get("/rest/updatePlaylist?playlistId=other:pl-other&name=Renamed")

    assert resp.json()["subsonic-response"]["status"] == "ok"
    assert other.updated_playlists[-1]["playlist_id"] == "pl-other"
    assert default.updated_playlists == []


def test_update_playlist_unqualified_id_routes_default(
    client: TestClient, stub_provider: StubProvider
) -> None:
    stub_provider._playlists["pl-1"] = Playlist(
        id="stub:pl-1", provider="stub", name="Default"
    )

    resp = client.get("/rest/updatePlaylist?playlistId=pl-1&name=Renamed")

    assert resp.json()["subsonic-response"]["status"] == "ok"
    assert stub_provider.updated_playlists[-1]["playlist_id"] == "pl-1"


def test_update_playlist_rejects_incapable_provider_without_fallback(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    default = StubProvider()
    default._playlists["pl-default"] = Playlist(
        id="stub:pl-default", provider="stub", name="Default"
    )
    incapable = NoCapabilityProvider()
    _use_registry(monkeypatch, default, incapable)

    resp = client.get("/rest/updatePlaylist?playlistId=nopl:playlist:pl-1&name=Renamed")

    data = resp.json()["subsonic-response"]
    assert data["status"] == "failed"
    assert data["error"]["code"] == 0
    assert data["error"]["message"].startswith("Update playlist failed:")
    assert default.updated_playlists == []
    assert incapable.updated_playlists == []


def test_update_playlist_rejects_unknown_provider_prefix(
    client: TestClient, stub_provider: StubProvider
) -> None:
    stub_provider._playlists["pl-1"] = Playlist(
        id="stub:pl-1", provider="stub", name="Default"
    )

    resp = client.get(
        "/rest/updatePlaylist?playlistId=other:playlist:pl-1&name=Renamed"
    )

    data = resp.json()["subsonic-response"]
    assert data["status"] == "failed"
    assert data["error"]["code"] == 70
    assert data["error"]["message"] == "Playlist not found"
    assert stub_provider.updated_playlists == []


def test_update_playlist_rejects_read_only_provider(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_registry(monkeypatch, ReadOnlyPlaylistsProvider())

    resp = client.get(
        "/rest/updatePlaylist?playlistId=readonly:playlist:pl-1&name=Renamed"
    )

    data = resp.json()["subsonic-response"]
    assert data["status"] == "failed"
    assert data["error"]["code"] == 0
    assert data["error"]["message"].startswith("Update playlist failed:")


def test_delete_playlist_routes_by_provider_prefix(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    default = StubProvider()
    other = OtherStubProvider()
    other._playlists["pl-other"] = Playlist(
        id="other:pl-other", provider="other", name="Other"
    )
    _use_registry(monkeypatch, default, other)

    resp = client.get("/rest/deletePlaylist?id=other:playlist:pl-other")

    assert resp.json()["subsonic-response"]["status"] == "ok"
    assert other.deleted_playlists == ["pl-other"]
    assert default.deleted_playlists == []


def test_delete_playlist_legacy_id_routes_by_provider_prefix(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    default = StubProvider()
    other = OtherStubProvider()
    other._playlists["pl-other"] = Playlist(
        id="other:pl-other", provider="other", name="Other"
    )
    _use_registry(monkeypatch, default, other)

    resp = client.get("/rest/deletePlaylist?id=other:pl-other")

    assert resp.json()["subsonic-response"]["status"] == "ok"
    assert other.deleted_playlists == ["pl-other"]
    assert default.deleted_playlists == []


def test_delete_playlist_unqualified_id_routes_default(
    client: TestClient, stub_provider: StubProvider
) -> None:
    stub_provider._playlists["pl-1"] = Playlist(
        id="stub:pl-1", provider="stub", name="Default"
    )

    resp = client.get("/rest/deletePlaylist?id=pl-1")

    assert resp.json()["subsonic-response"]["status"] == "ok"
    assert stub_provider.deleted_playlists == ["pl-1"]


def test_delete_playlist_rejects_incapable_provider_without_fallback(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    default = StubProvider()
    default._playlists["pl-default"] = Playlist(
        id="stub:pl-default", provider="stub", name="Default"
    )
    incapable = NoCapabilityProvider()
    _use_registry(monkeypatch, default, incapable)

    resp = client.get("/rest/deletePlaylist?id=nopl:playlist:pl-1")

    data = resp.json()["subsonic-response"]
    assert data["status"] == "failed"
    assert data["error"]["code"] == 0
    assert data["error"]["message"].startswith("Delete playlist failed:")
    assert default.deleted_playlists == []
    assert incapable.deleted_playlists == []


def test_delete_playlist_rejects_unknown_provider_prefix(
    client: TestClient, stub_provider: StubProvider
) -> None:
    resp = client.get("/rest/deletePlaylist?id=other:playlist:pl-1")

    data = resp.json()["subsonic-response"]
    assert data["status"] == "failed"
    assert data["error"]["code"] == 70
    assert data["error"]["message"] == "Playlist not found"
    assert stub_provider.deleted_playlists == []


def test_delete_playlist_unknown_target_returns_code_70(
    client: TestClient, stub_provider: StubProvider
) -> None:
    resp = client.get("/rest/deletePlaylist?id=stub:playlist:missing")

    data = resp.json()["subsonic-response"]
    assert data["status"] == "failed"
    assert data["error"]["code"] == 70
    assert data["error"]["message"] == "Playlist not found"


@pytest.mark.parametrize(
    "path",
    [
        "/rest/createPlaylist?name=New",
        "/rest/updatePlaylist?playlistId=pl-1&name=Renamed",
        "/rest/deletePlaylist?id=pl-1",
    ],
)
def test_playlist_writes_without_provider_report_no_provider_available(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    _use_registry(monkeypatch)

    resp = client.get(path)

    data = resp.json()["subsonic-response"]
    assert data["status"] == "failed"
    assert data["error"]["code"] == 0
    assert data["error"]["message"] == "No provider available"
