"""byGenre album list returns an empty list instead of failing."""

from __future__ import annotations

from fastapi.testclient import TestClient

from subshim.api.main import get_app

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
