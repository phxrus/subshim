"""Tests for the getPlaylists and getPlaylist endpoints."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from subshim.api.main import get_app
from subshim.core.models import Playlist, Track
from subshim.core.provider import MusicProvider, ProviderFeature, ProviderRegistry


@pytest.fixture
def app() -> FastAPI:
    """Create FastAPI app with a clean global state and auth override."""
    import subshim.api.main as main_module

    main_module._provider_registry = None
    main_module._storage = None
    main_module._library_service = None
    main_module._stream_service = None

    app = get_app()

    from subshim.api.auth import get_current_client

    app.dependency_overrides[get_current_client] = lambda: "testuser"
    return app


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


def _track(external_id: str) -> Track:
    return Track(
        id=f"mock:{external_id}",
        provider="mock",
        title=f"Track {external_id}",
        artist="Test Artist",
        album="Test Album",
        duration_seconds=200,
    )


def _playlist() -> Playlist:
    return Playlist(
        id="mock:pl-1",
        provider="mock",
        name="My Mix",
        comment="Best of",
        owner="testuser",
        public=True,
        song_count=2,
        duration_seconds=400,
        created="2026-01-01T00:00:00Z",
        changed="2026-01-02T00:00:00Z",
        entries=[_track("1"), _track("2")],
    )


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Mock default provider with one playlist of two tracks."""
    mock = MagicMock(spec=MusicProvider)
    mock.id = "mock"
    mock.capabilities = frozenset({ProviderFeature.PLAYLISTS})
    mock.get_playlists = AsyncMock(return_value=[_playlist()])
    mock.get_playlist = AsyncMock(return_value=_playlist())

    registry = ProviderRegistry()
    registry.register(mock)

    import subshim.api.routes as routes_module

    monkeypatch.setattr(routes_module, "get_provider_registry", lambda: registry)
    return mock


def test_get_playlists_returns_playlist(
    client: TestClient, provider: MagicMock
) -> None:
    response = client.get("/rest/getPlaylists?username=test&offset=0&size=10")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    playlists = data["playlists"]["playlist"]
    assert len(playlists) == 1
    assert playlists[0]["id"] == "mock:playlist:pl-1"
    assert playlists[0]["name"] == "My Mix"
    assert playlists[0]["songCount"] == 2
    assert playlists[0]["duration"] == 400


def test_get_playlist_returns_entries(client: TestClient, provider: MagicMock) -> None:
    response = client.get("/rest/getPlaylist?id=mock:pl-1")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    playlist = data["playlist"]
    assert playlist["id"] == "mock:playlist:pl-1"
    assert playlist["name"] == "My Mix"
    assert [entry["id"] for entry in playlist["entry"]] == ["mock:1", "mock:2"]
    provider.get_playlist.assert_awaited_once_with("pl-1")


def test_get_playlist_not_found_returns_error(
    client: TestClient, provider: MagicMock
) -> None:
    provider.get_playlist = AsyncMock(return_value=None)

    response = client.get("/rest/getPlaylist?id=mock:missing")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "failed"
    assert data["error"]["code"] == 70


def test_get_playlists_empty_is_valid(client: TestClient, provider: MagicMock) -> None:
    provider.get_playlists = AsyncMock(return_value=[])

    response = client.get("/rest/getPlaylists")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    assert data["playlists"]["playlist"] == []


def _register_provider(
    monkeypatch: pytest.MonkeyPatch,
    mock: MagicMock,
    *,
    default: bool = True,
) -> ProviderRegistry:
    """Register a mock provider on the routes registry and return it."""
    registry = ProviderRegistry()
    registry.register(mock, default=default)
    import subshim.api.routes as routes_module

    monkeypatch.setattr(routes_module, "get_provider_registry", lambda: registry)
    return registry


def test_get_playlists_skips_provider_without_playlists_capability(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A provider that does not declare PLAYLISTS must not be used."""
    mock = MagicMock(spec=MusicProvider)
    mock.id = "mock"
    # No capabilities attr set: defaults to empty set via _declares.
    mock.get_playlists = AsyncMock(return_value=[])

    _register_provider(monkeypatch, mock)

    response = client.get("/rest/getPlaylists")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    assert data["playlists"]["playlist"] == []
    mock.get_playlists.assert_not_awaited()


def test_get_playlists_falls_back_to_non_default_provider(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When default lacks PLAYLISTS but another provider declares it, use the other."""
    default_mock = MagicMock(spec=MusicProvider)
    default_mock.id = "default"
    default_mock.capabilities = frozenset({ProviderFeature.SEARCH})
    default_mock.get_playlists = AsyncMock(return_value=[])

    fallback_mock = MagicMock(spec=MusicProvider)
    fallback_mock.id = "fallback"
    fallback_mock.capabilities = frozenset({ProviderFeature.PLAYLISTS})
    fallback_mock.get_playlists = AsyncMock(return_value=[_playlist()])

    registry = ProviderRegistry()
    registry.register(default_mock, default=True)
    registry.register(fallback_mock, default=False)

    import subshim.api.routes as routes_module

    monkeypatch.setattr(routes_module, "get_provider_registry", lambda: registry)

    response = client.get("/rest/getPlaylists")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    assert data["playlists"]["playlist"][0]["id"] == "mock:playlist:pl-1"
    fallback_mock.get_playlists.assert_awaited_once()
    default_mock.get_playlists.assert_not_awaited()


def test_get_playlists_merges_all_capable_providers(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    default_mock = MagicMock(spec=MusicProvider)
    default_mock.id = "default"
    default_mock.capabilities = frozenset({ProviderFeature.PLAYLISTS})
    default_mock.get_playlists = AsyncMock(return_value=[_playlist()])

    other_mock = MagicMock(spec=MusicProvider)
    other_mock.id = "other"
    other_mock.capabilities = frozenset({ProviderFeature.PLAYLISTS})
    other_mock.get_playlists = AsyncMock(
        return_value=[Playlist(id="other:pl-2", provider="other", name="Other Mix")]
    )

    registry = ProviderRegistry()
    registry.register(default_mock, default=True)
    registry.register(other_mock, default=False)
    import subshim.api.routes as routes_module

    monkeypatch.setattr(routes_module, "get_provider_registry", lambda: registry)

    response = client.get("/rest/getPlaylists")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    playlists = data["playlists"]["playlist"]
    assert [item["name"] for item in playlists] == ["My Mix", "Other Mix"]
    default_mock.get_playlists.assert_awaited_once()
    other_mock.get_playlists.assert_awaited_once()


def test_get_playlist_disabled_default_returns_error_not_500(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Default provider present but disabled/not declaring PLAYLISTS → no 500."""
    mock = MagicMock(spec=MusicProvider)
    mock.id = "mock"
    mock.capabilities = frozenset()
    mock.get_playlists = AsyncMock(return_value=[])
    mock.get_playlist = AsyncMock(return_value=None)

    _register_provider(monkeypatch, mock)

    response = client.get("/rest/getPlaylist?id=pl-1")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "failed"
    assert data["error"]["code"] == 70
    mock.get_playlist.assert_not_awaited()


def test_playlists_provider_failed_is_logged(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A provider exception on get_playlists must log playlists_provider_failed."""
    mock = MagicMock(spec=MusicProvider)
    mock.id = "mock"
    mock.capabilities = frozenset({ProviderFeature.PLAYLISTS})
    mock.get_playlists = AsyncMock(side_effect=RuntimeError("boom"))

    _register_provider(monkeypatch, mock)

    logged: list[str] = []
    with patch("subshim.api.routers.playlists.logger.warning") as mocked_warning:
        response = client.get("/rest/getPlaylists")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    assert data["playlists"]["playlist"] == []

    logged.extend(str(call) for call in mocked_warning.mock_calls)

    assert any("playlists_provider_failed" in call for call in logged), "\n".join(
        logged
    )


def test_get_playlist_unqualified_id_routes_to_default_provider(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unqualified id routes to the default provider, not a fallback."""
    default_mock = MagicMock(spec=MusicProvider)
    default_mock.id = "default"
    default_mock.capabilities = frozenset({ProviderFeature.PLAYLISTS})
    default_mock.get_playlist = AsyncMock(
        return_value=Playlist(id="default:pl-1", provider="default", name="Default")
    )

    fallback_mock = MagicMock(spec=MusicProvider)
    fallback_mock.id = "fallback"
    fallback_mock.capabilities = frozenset({ProviderFeature.PLAYLISTS})
    fallback_mock.get_playlist = AsyncMock(
        return_value=Playlist(id="fallback:pl-1", provider="fallback", name="Other")
    )

    registry = ProviderRegistry()
    registry.register(default_mock, default=True)
    registry.register(fallback_mock, default=False)

    import subshim.api.routes as routes_module

    monkeypatch.setattr(routes_module, "get_provider_registry", lambda: registry)

    response = client.get("/rest/getPlaylist?id=pl-1")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    assert data["playlist"]["id"] == "default:playlist:pl-1"
    default_mock.get_playlist.assert_awaited_once_with("pl-1")
    fallback_mock.get_playlist.assert_not_awaited()


def test_get_playlist_canonical_id_strips_kind_segment(
    client: TestClient, provider: MagicMock
) -> None:
    response = client.get("/rest/getPlaylist?id=mock:playlist:pl-1")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    assert data["playlist"]["id"] == "mock:playlist:pl-1"
    provider.get_playlist.assert_awaited_once_with("pl-1")


def test_get_playlist_unqualified_id_routes_default(
    client: TestClient, provider: MagicMock
) -> None:
    response = client.get("/rest/getPlaylist?id=pl-1")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    assert data["playlist"]["id"] == "mock:playlist:pl-1"
    provider.get_playlist.assert_awaited_once_with("pl-1")


def test_get_playlist_routes_by_provider_prefix(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    default_mock = MagicMock(spec=MusicProvider)
    default_mock.id = "default"
    default_mock.capabilities = frozenset({ProviderFeature.PLAYLISTS})
    default_mock.get_playlist = AsyncMock(
        return_value=Playlist(id="default:pl-1", provider="default", name="Default")
    )

    other_mock = MagicMock(spec=MusicProvider)
    other_mock.id = "other"
    other_mock.capabilities = frozenset({ProviderFeature.PLAYLISTS})
    other_mock.get_playlist = AsyncMock(
        return_value=Playlist(id="other:pl-9", provider="other", name="Other")
    )

    registry = ProviderRegistry()
    registry.register(default_mock, default=True)
    registry.register(other_mock, default=False)

    import subshim.api.routes as routes_module

    monkeypatch.setattr(routes_module, "get_provider_registry", lambda: registry)

    response = client.get("/rest/getPlaylist?id=other:playlist:pl-9")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "ok"
    assert data["playlist"]["id"] == "other:playlist:pl-9"
    other_mock.get_playlist.assert_awaited_once_with("pl-9")
    default_mock.get_playlist.assert_not_awaited()


@pytest.mark.parametrize("raw_id", ["unknown:playlist:pl-1", "other:playlist:pl-1"])
def test_get_playlist_unknown_or_incapable_provider_returns_not_found(
    client: TestClient,
    provider: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    raw_id: str,
) -> None:
    other_mock = MagicMock(spec=MusicProvider)
    other_mock.id = "other"
    other_mock.capabilities = frozenset({ProviderFeature.SEARCH})
    other_mock.get_playlist = AsyncMock(return_value=_playlist())

    registry = ProviderRegistry()
    registry.register(provider, default=True)
    registry.register(other_mock, default=False)

    import subshim.api.routes as routes_module

    monkeypatch.setattr(routes_module, "get_provider_registry", lambda: registry)

    response = client.get(f"/rest/getPlaylist?id={raw_id}")

    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "failed"
    assert data["error"]["code"] == 70
    assert data["error"]["message"] == "Playlist not found"
    provider.get_playlist.assert_not_awaited()
    other_mock.get_playlist.assert_not_awaited()
