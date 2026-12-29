"""byGenre album list returns an empty list instead of failing."""

from __future__ import annotations

from fastapi.testclient import TestClient

from subshim.api.errors import SubsonicError
from subshim.api.main import get_app
from subshim.core.models import Album, Artist, Quality, StreamHandle, Track
from subshim.core.provider import MusicProvider, ProviderRegistry

GOOD = {"u": "testuser", "p": "testpass"}


def _client() -> TestClient:
    import subshim.api.main as main_module

    main_module._provider_registry = None
    main_module._storage = None
    main_module._library_service = None
    main_module._stream_service = None
    app = get_app()
    from subshim.api.auth import get_current_client

    app.dependency_overrides[get_current_client] = lambda: "testuser"
    return TestClient(app)


def test_bygenre_returns_empty_album_list() -> None:
    """getAlbumList with type=byGenre returns an empty albumList (code 200)."""
    client = _client()
    response = client.get(
        "/rest/getAlbumList",
        params={"type": "byGenre", "f": "json", **GOOD},
    )
    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert body["albumList"]["album"] == []


def test_bygenre_returns_empty_album_list_v2() -> None:
    """getAlbumList2 with type=byGenre returns an empty albumList2."""
    client = _client()
    response = client.get(
        "/rest/getAlbumList2",
        params={"type": "byGenre", "f": "json", **GOOD},
    )
    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert body["albumList2"]["album"] == []


def test_invalid_list_type_still_code_10() -> None:
    """An unknown list type (not byGenre) still returns code 10."""
    client = _client()
    response = client.get(
        "/rest/getAlbumList",
        params={"type": "nonexistent", "f": "json", **GOOD},
    )
    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "failed"
    assert body["error"]["code"] == 10


class _ErrorProvider(MusicProvider):
    """Provider whose get_album_list raises a SubsonicError."""

    id = "test"
    name = "Test"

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

    async def get_album_list(
        self, list_type: str, *, size: int = 10, offset: int = 0
    ) -> list[Album]:
        raise SubsonicError(50, "provider error")


def test_bygenre_empty_and_byyear_all_fail_uses_failed_envelope() -> None:
    """byGenre returns [] without calling the provider.

    byYear with the same provider calls get_album_list; when every participant
    fails the endpoint returns the existing failed Subsonic envelope (code 0).
    """
    import subshim.api.main as main_module

    registry = ProviderRegistry()
    registry.register(_ErrorProvider(), default=True)
    main_module._provider_registry = registry

    app = get_app()
    from subshim.api.auth import get_current_client

    app.dependency_overrides[get_current_client] = lambda: "testuser"
    client = TestClient(app)

    # byGenre returns [] without calling the provider
    response = client.get(
        "/rest/getAlbumList",
        params={"type": "byGenre", "f": "json", **GOOD},
    )
    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert body["albumList"]["album"] == []

    # byYear calls the provider; all participants failed -> failed envelope
    response = client.get(
        "/rest/getAlbumList",
        params={"type": "byYear", "f": "json", **GOOD},
    )
    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "failed"
    assert body["error"]["code"] == 0
    assert body["error"]["message"] == "No search provider available"
