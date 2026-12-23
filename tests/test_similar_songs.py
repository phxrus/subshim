"""Similar songs / radio: models, default hook, routes, relay fallback."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from subshim.api import routes
from subshim.api.main import get_app
from subshim.api.models import (
    ChildEntry,
    SimilarSongs,
    SimilarSongs2Response,
    SimilarSongsResponse,
)
from subshim.core.models import Track
from subshim.core.provider import MusicProvider

GOOD = {"u": "testuser", "p": "testpass"}


# --- Models ---


def test_similar_songs_serialization() -> None:
    """SimilarSongs serializes with song list."""
    songs = SimilarSongs(
        song=[
            ChildEntry(id="1", title="Track One"),
            ChildEntry(id="2", title="Track Two"),
        ]
    )
    data = songs.model_dump(mode="json", by_alias=True, exclude_defaults=True)
    assert data == {
        "song": [
            {"id": "1", "title": "Track One"},
            {"id": "2", "title": "Track Two"},
        ],
    }


def test_similar_songs_response_field_name() -> None:
    """SimilarSongsResponse uses the similarSongs field."""
    resp = SimilarSongsResponse(
        similarSongs=SimilarSongs(song=[ChildEntry(id="1", title="Track One")])
    )
    data = resp.model_dump(mode="json", by_alias=True, exclude_defaults=True)
    assert "similarSongs" in data
    assert "similarSongs2" not in data
    assert data["similarSongs"]["song"][0]["id"] == "1"


def test_similar_songs_2_response_field_name() -> None:
    """SimilarSongs2Response uses the similarSongs2 field."""
    resp = SimilarSongs2Response(
        similarSongs2=SimilarSongs(song=[ChildEntry(id="1", title="Track One")])
    )
    data = resp.model_dump(mode="json", by_alias=True, exclude_defaults=True)
    assert "similarSongs2" in data
    assert "similarSongs" not in data
    assert data["similarSongs2"]["song"][0]["id"] == "1"


# --- Default hook ---


def test_music_provider_get_similar_songs_default() -> None:
    """MusicProvider.get_similar_songs returns [] by default."""

    async def _run() -> list[Track]:
        return await MusicProvider.get_similar_songs(MagicMock(), "yandex:1")

    result = asyncio.run(_run())
    assert result == []


# --- Routes ---


def _make_app(provider: Any | None) -> Any:
    import subshim.api.main as main_module

    main_module._provider_registry = None
    main_module._storage = None
    main_module._library_service = None
    main_module._stream_service = None

    from subshim.api import routes

    registry = MagicMock()
    registry.get.return_value = provider

    original = routes.get_provider_registry
    routes.get_provider_registry = lambda: registry

    app = get_app()
    from subshim.api.auth import get_current_client

    app.dependency_overrides[get_current_client] = lambda: "testuser"

    app._similar_songs_registry_restore = original  # type: ignore[attr-defined]
    app._similar_songs_registry = routes  # type: ignore[attr-defined]
    return app


class OverridingProvider:
    """Provider whose class overrides get_similar_songs."""

    id = "yandex"
    name = "Yandex"

    async def get_similar_songs(self, item_id: str, *, count: int = 50) -> list[Track]:
        return [
            Track(id="yandex:100", provider="yandex", title="Similar 1", artist="A"),
            Track(id="yandex:101", provider="yandex", title="Similar 2", artist="B"),
        ]


class DefaultProvider:
    """Provider whose class does NOT override get_similar_songs."""

    id = "yandex"
    name = "Yandex"


def test_route_overriding_provider_returns_similar_songs() -> None:
    """Provider that overrides get_similar_songs returns its tracks."""
    app = _make_app(OverridingProvider())
    client = TestClient(app)
    response = client.get(
        "/rest/getSimilarSongs",
        params={"id": "yandex:42", "count": 10, "f": "json", **GOOD},
    )
    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    songs = body["similarSongs"]["song"]
    assert len(songs) == 2
    assert songs[0]["id"] == "yandex:100"
    assert songs[0]["title"] == "Similar 1"
    routes.get_provider_registry = app._similar_songs_registry_restore  # type: ignore[attr-defined]


def test_route_default_provider_relays_to_upstream() -> None:
    """Provider that does not override get_similar_songs relays to upstream."""
    app = _make_app(DefaultProvider())
    client = TestClient(app)

    captured: dict[str, str] = {}

    async def fake_relay(request: Any, path: str) -> Any:
        captured["path"] = path
        captured["query"] = str(request.url.query)
        from fastapi.responses import JSONResponse

        return JSONResponse(
            content={
                "subsonic-response": {
                    "status": "ok",
                    "similarSongs": {"song": []},
                }
            }
        )

    from unittest.mock import patch

    with patch("subshim.api.routers.browse.relay", fake_relay):
        response = client.get(
            "/rest/getSimilarSongs",
            params={"id": "yandex:42", "count": 10, "f": "json", **GOOD},
        )
    assert response.status_code == 200
    # Relay strips the provider prefix from id.
    assert captured["path"] == "getSimilarSongs"
    assert "id=42" in captured["query"]
    assert "yandex:42" not in captured["query"]
    routes.get_provider_registry = app._similar_songs_registry_restore  # type: ignore[attr-defined]


def test_route_provider_not_found_relays_to_upstream() -> None:
    """No provider for the id prefix relays to upstream with stripped id."""
    app = _make_app(None)
    client = TestClient(app)

    captured: dict[str, str] = {}

    async def fake_relay(request: Any, path: str) -> Any:
        captured["query"] = str(request.url.query)
        from fastapi.responses import JSONResponse

        return JSONResponse(
            content={
                "subsonic-response": {
                    "status": "ok",
                    "similarSongs": {"song": []},
                }
            }
        )

    from unittest.mock import patch

    with patch("subshim.api.routers.browse.relay", fake_relay):
        response = client.get(
            "/rest/getSimilarSongs",
            params={"id": "unknown:42", "count": 10, "f": "json", **GOOD},
        )
    assert response.status_code == 200
    assert "id=42" in captured["query"]
    routes.get_provider_registry = app._similar_songs_registry_restore  # type: ignore[attr-defined]


def test_route_subsonic_upstream_prefix_stripped() -> None:
    """subsonic_upstream:<id> is stripped to <id> when relaying."""
    app = _make_app(None)
    client = TestClient(app)

    captured: dict[str, str] = {}

    async def fake_relay(request: Any, path: str) -> Any:
        captured["query"] = str(request.url.query)
        from fastapi.responses import JSONResponse

        return JSONResponse(
            content={
                "subsonic-response": {
                    "status": "ok",
                    "similarSongs": {"song": []},
                }
            }
        )

    from unittest.mock import patch

    with patch("subshim.api.routers.browse.relay", fake_relay):
        response = client.get(
            "/rest/getSimilarSongs",
            params={
                "id": "subsonic_upstream:0lw7QivjAw2AsnDp3obiJG",
                "f": "json",
                **GOOD,
            },
        )
    assert response.status_code == 200
    assert "id=0lw7QivjAw2AsnDp3obiJG" in captured["query"]
    assert "subsonic_upstream:" not in captured["query"]
    routes.get_provider_registry = app._similar_songs_registry_restore  # type: ignore[attr-defined]


def test_route_get_similar_songs2_uses_songs2_field() -> None:
    """getSimilarSongs2 route uses the similarSongs2 envelope field."""
    app = _make_app(OverridingProvider())
    client = TestClient(app)
    response = client.get(
        "/rest/getSimilarSongs2",
        params={"id": "yandex:42", "count": 5, "f": "json", **GOOD},
    )
    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert "similarSongs2" in body
    assert "similarSongs" not in body
    routes.get_provider_registry = app._similar_songs_registry_restore  # type: ignore[attr-defined]
