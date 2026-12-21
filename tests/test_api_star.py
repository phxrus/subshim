"""Tests for star/unstar/setRating API endpoints."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from subshim.api.main import get_app


@pytest.fixture
def app() -> FastAPI:
    """Create FastAPI app with mocked dependencies."""
    # Reset global state
    import subshim.api.main as main_module

    main_module._provider_registry = None
    main_module._storage = None
    main_module._library_service = None
    main_module._stream_service = None

    app = get_app()

    # Override get_current_client to return testuser for all tests
    from subshim.api.auth import get_current_client

    def mock_get_current_client() -> str:
        return "testuser"

    app.dependency_overrides[get_current_client] = mock_get_current_client

    return app


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    """Create TestClient for the app."""
    return TestClient(app)


@pytest.fixture
def mock_storage(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Mock storage with star_track method."""
    import subshim.api.main as main_module

    mock = MagicMock()
    mock.star_track = AsyncMock()
    mock.update_flags = AsyncMock()
    mock.get = AsyncMock(return_value=None)
    mock.upsert = AsyncMock()
    monkeypatch.setattr(main_module, "get_storage", lambda: mock)
    return mock


def test_star_calls_star_track(client: TestClient, mock_storage: MagicMock) -> None:
    """GET /rest/star?id=mock:123 calls star_track(provider, external_id)."""
    response = client.get("/rest/star?id=mock:123")
    assert response.status_code == 200
    data = response.json()
    assert data["subsonic-response"]["status"] == "ok"

    mock_storage.star_track.assert_awaited_once_with("mock", "123")


def test_star_without_colon_uses_default_provider(
    client: TestClient, mock_storage: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GET /rest/star?id=123 (no colon) uses default provider."""
    import subshim.api.main as main_module
    from subshim.core.provider import MusicProvider, ProviderRegistry

    # Mock default provider
    mock_registry = MagicMock(spec=ProviderRegistry)
    mock_provider = MagicMock(spec=MusicProvider)
    mock_provider.id = "default_provider"
    mock_registry.get_default.return_value = mock_provider
    monkeypatch.setattr(main_module, "get_provider_registry", lambda: mock_registry)

    response = client.get("/rest/star?id=123")
    assert response.status_code == 200

    mock_storage.star_track.assert_awaited_once_with("default_provider", "123")


def test_unstar_calls_update_flags_with_starred_false(
    client: TestClient, mock_storage: AsyncMock
) -> None:
    """GET /rest/unstar?id=mock:123 calls update_flags(starred=False)."""
    response = client.get("/rest/unstar?id=mock:456")
    assert response.status_code == 200
    data = response.json()
    assert data["subsonic-response"]["status"] == "ok"

    mock_storage.update_flags.assert_awaited_once_with("mock", "456", starred=False)


def test_set_rating_calls_update_flags_with_rating(
    client: TestClient, mock_storage: AsyncMock
) -> None:
    """GET /rest/setRating?id=mock:123&rating=4 calls update_flags(rating=4)."""
    response = client.get("/rest/setRating?id=mock:789&rating=4")
    assert response.status_code == 200
    data = response.json()
    assert data["subsonic-response"]["status"] == "ok"

    mock_storage.update_flags.assert_awaited_once_with("mock", "789", rating=4)


def test_set_rating_out_of_range_returns_envelope_error(
    client: TestClient, mock_storage: AsyncMock
) -> None:
    """GET /rest/setRating?id=mock:123&rating=9 returns an envelope error."""
    response = client.get("/rest/setRating?id=mock:123&rating=9")
    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "failed"
    assert data["error"]["code"] == 10

    # update_flags should NOT be called
    mock_storage.update_flags.assert_not_called()


def test_set_rating_negative_returns_envelope_error(
    client: TestClient, mock_storage: AsyncMock
) -> None:
    """GET /rest/setRating?id=mock:123&rating=-1 returns an envelope error."""
    response = client.get("/rest/setRating?id=mock:123&rating=-1")
    assert response.status_code == 200
    data = response.json()["subsonic-response"]
    assert data["status"] == "failed"
    assert data["error"]["code"] == 10
    mock_storage.update_flags.assert_not_called()


def test_star_returns_empty_subsonic_response(
    client: TestClient, mock_storage: AsyncMock
) -> None:
    """Star endpoint returns empty SubsonicResponseBase."""
    response = client.get("/rest/star?id=mock:123")
    assert response.status_code == 200
    data = response.json()
    assert "subsonic-response" in data
    assert data["subsonic-response"]["status"] == "ok"
    assert data["subsonic-response"]["version"] == "1.16.1"
    assert data["subsonic-response"]["type"] == "subshim"


def test_star_xml_format(client: TestClient, mock_storage: MagicMock) -> None:
    """Star endpoint works with f=xml."""
    response = client.get("/rest/star?id=mock:123&f=xml")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/xml"
    assert "<status>ok</status>" in response.text

    mock_storage.star_track.assert_awaited_once_with("mock", "123")
