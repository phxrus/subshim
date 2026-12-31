"""Similar songs / radio: models, default hook, routes, relay fallback."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import MagicMock
from xml.etree import ElementTree as ET

import httpx
import pytest
from fastapi.testclient import TestClient
from structlog.testing import capture_logs

import subshim
from subshim.api import routes
from subshim.api.main import get_app
from subshim.api.models import (
    ChildEntry,
    SimilarSongs,
    SimilarSongs2Response,
    SimilarSongsResponse,
)
from subshim.core.models import Track
from subshim.core.provider import (
    MusicProvider,
    ProviderFeature,
)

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
            {"id": "1", "title": "Track One", "name": "Track One"},
            {"id": "2", "title": "Track Two", "name": "Track Two"},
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
    capabilities: frozenset[ProviderFeature] = frozenset(
        {ProviderFeature.SIMILAR_SONGS}
    )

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
    routes.get_provider_registry = app._similar_songs_registry_restore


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

    with (
        patch("subshim.api.routers.browse.relay", fake_relay),
        patch(
            "subshim.api.routers.relay._select_upstream",
            return_value=MagicMock(url="http://upstream"),
        ),
    ):
        response = client.get(
            "/rest/getSimilarSongs",
            params={"id": "yandex:42", "count": 10, "f": "json", **GOOD},
        )
    assert response.status_code == 200
    # Relay strips the provider prefix from id.
    assert captured["path"] == "getSimilarSongs"
    assert "id=42" in captured["query"]
    assert "yandex:42" not in captured["query"]
    routes.get_provider_registry = app._similar_songs_registry_restore


def test_route_provider_not_found_relays_to_upstream() -> None:
    """No provider for the id prefix relays to upstream with stripped id."""
    app = _make_app(None)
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

    with (
        patch("subshim.api.routers.browse.relay", fake_relay),
        patch(
            "subshim.api.routers.relay._select_upstream",
            return_value=MagicMock(url="http://upstream"),
        ),
    ):
        response = client.get(
            "/rest/getSimilarSongs",
            params={"id": "unknown:42", "count": 10, "f": "json", **GOOD},
        )
    assert response.status_code == 200
    assert captured["path"] == "getSimilarSongs"
    assert "id=42" in captured["query"]
    routes.get_provider_registry = app._similar_songs_registry_restore


def test_route_subsonic_upstream_prefix_stripped() -> None:
    """subsonic_upstream:<id> is stripped to <id> when relaying."""
    app = _make_app(None)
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

    with (
        patch("subshim.api.routers.browse.relay", fake_relay),
        patch(
            "subshim.api.routers.relay._select_upstream",
            return_value=MagicMock(url="http://upstream"),
        ),
    ):
        response = client.get(
            "/rest/getSimilarSongs",
            params={
                "id": "subsonic_upstream:0lw7QivjAw2AsnDp3obiJG",
                "f": "json",
                **GOOD,
            },
        )
    assert response.status_code == 200
    assert captured["path"] == "getSimilarSongs"
    assert "id=0lw7QivjAw2AsnDp3obiJG" in captured["query"]
    assert "subsonic_upstream:" not in captured["query"]
    routes.get_provider_registry = app._similar_songs_registry_restore


@pytest.mark.parametrize(
    ("endpoint", "container"),
    [
        ("getSimilarSongs", "similarSongs"),
        ("getSimilarSongs2", "similarSongs2"),
    ],
)
def test_relay_fallback_rejects_kind_leak_and_roundtrips_ids(
    monkeypatch: pytest.MonkeyPatch,
    endpoint: str,
    container: str,
) -> None:
    """Canonical request IDs lose provider+kind; relayed songs gain canonical IDs."""
    from subshim.api.routers import relay as relay_module
    from subshim.core.config import UpstreamConfig

    app = _make_app_with_relay(None)
    client = TestClient(app)
    upstream = UpstreamConfig(
        name="navidrome",
        type="subsonic",
        url="http://navidrome.test:4533",
    )
    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(request.url.params)
        payload = {
            "subsonic-response": {
                "status": "ok",
                "version": "1.16.1",
                "type": "subsonic",
                "serverVersion": "0.65.0",
                container: {
                    "song": [
                        {
                            "id": "tr-1",
                            "title": "Similar One",
                            "parent": "al-1",
                            "artistId": "ar-1",
                            "albumId": "al-1",
                            "coverArt": "mf-1_0123456789abcdef",
                            "artists": [
                                {
                                    "id": "ar-1",
                                    "name": "Artist",
                                    "coverArt": "ar-1",
                                },
                                {
                                    "id": "subsonic_upstream:artist:ar-9",
                                    "name": "Canonical",
                                    "coverArt": "",
                                },
                            ],
                            "albumArtists": [
                                {
                                    "id": "ar-2",
                                    "name": "Album Artist",
                                    "coverArt": "mf-2_0123456789abcdef",
                                }
                            ],
                            "contributors": [
                                {
                                    "role": "composer",
                                    "artist": {
                                        "id": "ar-3",
                                        "name": "Composer",
                                        "coverArt": "ar-3",
                                    },
                                }
                            ],
                        },
                        {
                            "id": "-1",
                            "title": "Unknown",
                            "parent": "-1",
                            "artistId": "-1",
                            "albumId": "",
                            "coverArt": "",
                            "artists": [{"id": "-1", "coverArt": ""}],
                        },
                    ]
                },
            }
        }
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            content=json.dumps(payload).encode(),
        )

    monkeypatch.setattr(relay_module, "_select_upstream", lambda: upstream)
    monkeypatch.setattr(
        relay_module,
        "create_relay_client",
        lambda timeout: httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            timeout=httpx.Timeout(timeout),
            follow_redirects=False,
        ),
    )

    response = client.get(
        f"/rest/{endpoint}",
        params={
            "id": "subsonic_upstream:song:tr-1",
            "count": 2,
            "f": "json",
            **GOOD,
        },
    )
    routes.get_provider_registry = app._similar_songs_registry_restore

    assert response.status_code == 200
    assert captured["id"] == "tr-1"
    body = response.json()["subsonic-response"]
    assert body["type"] == "subshim"
    assert body["serverVersion"] == subshim.__version__
    songs = body[container]["song"]
    assert songs[0]["id"] == "subsonic_upstream:song:tr-1"
    assert songs[0]["parent"] == "subsonic_upstream:album:al-1"
    assert songs[0]["artistId"] == "subsonic_upstream:artist:ar-1"
    assert songs[0]["albumId"] == "subsonic_upstream:album:al-1"
    assert songs[0]["coverArt"] == "subsonic_upstream:mf-1"
    artists = songs[0]["artists"]
    assert artists[0] == {
        "id": "subsonic_upstream:artist:ar-1",
        "name": "Artist",
        "coverArt": "subsonic_upstream:ar-1",
    }
    assert artists[1] == {
        "id": "subsonic_upstream:artist:ar-9",
        "name": "Canonical",
    }
    assert songs[0]["albumArtists"] == [
        {
            "id": "subsonic_upstream:artist:ar-2",
            "name": "Album Artist",
            "coverArt": "subsonic_upstream:mf-2",
        }
    ]
    assert songs[0]["contributors"] == [
        {
            "role": "composer",
            "artist": {
                "id": "subsonic_upstream:artist:ar-3",
                "name": "Composer",
                "coverArt": "subsonic_upstream:ar-3",
            },
        }
    ]
    assert songs[1]["parent"] == "-1"
    assert songs[1]["id"] == "-1"
    assert songs[1]["artistId"] == "-1"
    assert "albumId" not in songs[1]
    assert "coverArt" not in songs[1]
    assert songs[1]["artists"] == [{"id": "-1"}]


@pytest.mark.parametrize(
    ("endpoint", "container"),
    [
        ("getSimilarSongs", "similarSongs"),
        ("getSimilarSongs2", "similarSongs2"),
    ],
)
def test_relay_fallback_canonicalizes_nested_ids_xml(
    monkeypatch: pytest.MonkeyPatch,
    endpoint: str,
    container: str,
) -> None:
    from subshim.api.routers import relay as relay_module
    from subshim.core.config import UpstreamConfig

    app = _make_app_with_relay(None)
    client = TestClient(app)
    upstream = UpstreamConfig(
        name="navidrome",
        type="subsonic",
        url="http://navidrome.test:4533",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        body = f"""<?xml version="1.0" encoding="UTF-8"?>
<subsonic-response xmlns="http://subsonic.org/restapi" status="ok"
 version="1.16.1" type="subsonic" serverVersion="0.65.0">
  <{container}>
    <song id="tr-1" title="Similar One" parent="al-1" artistId="ar-1"
     albumId="al-1" coverArt="mf-1_0123456789abcdef">
      <artists>
        <artist id="ar-1" name="Artist" coverArt="ar-1"/>
        <artist id="subsonic_upstream:artist:ar-9" name="Canonical"/>
      </artists>
      <albumArtists>
        <artist><id>ar-2</id><name>Album Artist</name>
          <coverArt>ar-2</coverArt></artist>
      </albumArtists>
      <contributors>
        <contributor role="composer">
          <artist id="ar-3" name="Composer" coverArt="ar-3"/>
        </contributor>
      </contributors>
    </song>
    <song id="-1" title="Unknown" parent="-1" artistId="-1"
     albumId="" coverArt="">
      <artists><artist id="-1" coverArt=""/></artists>
    </song>
  </{container}>
</subsonic-response>"""
        return httpx.Response(
            200,
            headers={"content-type": "application/xml"},
            content=body.encode(),
        )

    monkeypatch.setattr(relay_module, "_select_upstream", lambda: upstream)
    monkeypatch.setattr(
        relay_module,
        "create_relay_client",
        lambda timeout: httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            timeout=httpx.Timeout(timeout),
            follow_redirects=False,
        ),
    )

    response = client.get(
        f"/rest/{endpoint}",
        params={
            "id": "subsonic_upstream:song:tr-1",
            "count": 2,
            "f": "xml",
            **GOOD,
        },
    )
    routes.get_provider_registry = app._similar_songs_registry_restore

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/xml"
    root = ET.fromstring(response.content)  # noqa: S314 - test parses server XML
    ns = "{http://subsonic.org/restapi}"
    songs = root.findall(f"{ns}{container}/{ns}song")
    assert songs[0].get("id") == "subsonic_upstream:song:tr-1"
    assert songs[0].get("parent") == "subsonic_upstream:album:al-1"
    assert songs[0].get("artistId") == "subsonic_upstream:artist:ar-1"
    assert songs[0].get("albumId") == "subsonic_upstream:album:al-1"
    assert songs[0].get("coverArt") == "subsonic_upstream:mf-1"
    artists = songs[0].findall(f"{ns}artists/{ns}artist")
    assert artists[0].get("id") == "subsonic_upstream:artist:ar-1"
    assert artists[0].get("coverArt") == "subsonic_upstream:ar-1"
    assert artists[1].get("id") == "subsonic_upstream:artist:ar-9"
    album_artist = songs[0].find(f"{ns}albumArtists/{ns}artist")
    assert album_artist is not None
    assert album_artist.findtext(f"{ns}id") == "subsonic_upstream:artist:ar-2"
    assert album_artist.findtext(f"{ns}coverArt") == "subsonic_upstream:ar-2"
    contributor = songs[0].find(f"{ns}contributors/{ns}contributor/{ns}artist")
    assert contributor is not None
    assert contributor.get("id") == "subsonic_upstream:artist:ar-3"
    assert contributor.get("coverArt") == "subsonic_upstream:ar-3"
    unknown = songs[1]
    assert unknown.get("parent") == "-1"
    assert unknown.get("albumId") is None
    assert unknown.get("coverArt") is None
    unknown_artist = unknown.find(f"{ns}artists/{ns}artist")
    assert unknown_artist is not None
    assert unknown_artist.get("id") == "-1"
    assert unknown_artist.get("coverArt") is None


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
    routes.get_provider_registry = app._similar_songs_registry_restore


@pytest.mark.parametrize(
    ("path", "container", "other"),
    [
        ("getSimilarSongs", "similarSongs", "similarSongs2"),
        ("getSimilarSongs.view", "similarSongs", "similarSongs2"),
        ("similarSongs", "similarSongs", "similarSongs2"),
        ("similarSongs.view", "similarSongs", "similarSongs2"),
        ("getSimilarSongs2", "similarSongs2", "similarSongs"),
        ("getSimilarSongs2.view", "similarSongs2", "similarSongs"),
        ("similarSongs2", "similarSongs2", "similarSongs"),
        ("similarSongs2.view", "similarSongs2", "similarSongs"),
    ],
)
def test_similar_songs_aliases_reach_handler(
    path: str, container: str, other: str
) -> None:
    """Both get-prefixed and no-get routes, with and without .view, hit the handler."""
    app = _make_app_with_relay(OverridingProvider())
    client = TestClient(app)
    response = client.get(
        f"/rest/{path}",
        params={"id": "yandex:42", "count": 2, "f": "json", **GOOD},
    )
    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert other not in body
    songs = body[container]["song"]
    assert [song["id"] for song in songs] == ["yandex:100", "yandex:101"]
    routes.get_provider_registry = app._similar_songs_registry_restore


def _make_real_app_without_similar_songs() -> Any:
    """Build the real app factory with a provider lacking SIMILAR_SONGS."""
    import subshim.api.main as main_module

    main_module._provider_registry = None
    main_module._storage = None
    main_module._library_service = None
    main_module._stream_service = None

    from subshim.api import routes

    registry = MagicMock()
    registry.get.return_value = DefaultProvider()

    original = routes.get_provider_registry
    routes.get_provider_registry = lambda: registry

    app = main_module.create_app()
    from subshim.api.auth import get_current_client

    app.dependency_overrides[get_current_client] = lambda: "testuser"
    app._similar_songs_registry_restore = original  # type: ignore[attr-defined]
    return app


@pytest.mark.parametrize(
    ("path", "upstream_path", "container"),
    [
        ("similarSongs", "getSimilarSongs", "similarSongs"),
        ("similarSongs.view", "getSimilarSongs.view", "similarSongs"),
        ("getSimilarSongs", "getSimilarSongs", "similarSongs"),
        ("getSimilarSongs.view", "getSimilarSongs.view", "similarSongs"),
        ("similarSongs2", "getSimilarSongs2", "similarSongs2"),
        ("similarSongs2.view", "getSimilarSongs2.view", "similarSongs2"),
        ("getSimilarSongs2", "getSimilarSongs2", "similarSongs2"),
        ("getSimilarSongs2.view", "getSimilarSongs2.view", "similarSongs2"),
    ],
)
def test_similar_songs_fallback_relays_canonical_upstream_path(
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    upstream_path: str,
    container: str,
) -> None:
    """Alias fallback relays the get-prefixed upstream endpoint, no relay error."""
    from subshim.api.routers import relay as relay_module
    from subshim.core.config import UpstreamConfig

    app = _make_real_app_without_similar_songs()
    upstream = UpstreamConfig(
        name="main", type="subsonic", url="http://navidrome.test:4533"
    )
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        payload = {
            "subsonic-response": {
                "status": "ok",
                "version": "1.16.1",
                "type": "subsonic",
                "serverVersion": "0.65.0",
                container: {"song": [{"id": "tr-1", "title": "Similar One"}]},
            }
        }
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            content=json.dumps(payload).encode(),
        )

    monkeypatch.setattr(relay_module, "_select_upstream", lambda: upstream)
    monkeypatch.setattr(
        relay_module,
        "create_relay_client",
        lambda timeout, **kwargs: httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            timeout=httpx.Timeout(timeout),
            follow_redirects=False,
        ),
    )
    try:
        client = TestClient(app)
        with capture_logs() as logs:
            response = client.get(
                f"/rest/{path}",
                params={
                    "id": "kion:87491164",
                    "count": 2,
                    "f": "json",
                    **GOOD,
                },
            )
    finally:
        routes.get_provider_registry = app._similar_songs_registry_restore

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert container in body
    assert len(captured) == 1
    assert captured[0].url.path == f"/rest/{upstream_path}"
    assert captured[0].url.params["id"] == "87491164"
    relay_errors = [
        event for event in logs if event.get("event") == "relay_upstream_error"
    ]
    assert relay_errors == []


@pytest.mark.parametrize(
    "path",
    [
        "similarSongs",
        "similarSongs.view",
        "getSimilarSongs",
        "getSimilarSongs.view",
        "similarSongs2",
        "similarSongs2.view",
        "getSimilarSongs2",
        "getSimilarSongs2.view",
    ],
)
def test_similar_songs_paths_without_id_hit_handler_not_relay(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """Missing id is rejected by the browse handler without calling upstream."""
    from subshim.api.routers import relay as relay_module
    from subshim.core.config import UpstreamConfig

    app = _make_real_app_without_similar_songs()
    upstream = UpstreamConfig(
        name="main", type="subsonic", url="http://navidrome.test:4533"
    )
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(404)

    monkeypatch.setattr(relay_module, "_select_upstream", lambda: upstream)
    monkeypatch.setattr(
        relay_module,
        "create_relay_client",
        lambda timeout, **kwargs: httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            timeout=httpx.Timeout(timeout),
            follow_redirects=False,
        ),
    )
    try:
        client = TestClient(app)
        with capture_logs() as logs:
            response = client.get(
                f"/rest/{path}",
                params={"f": "json", **GOOD},
            )
    finally:
        routes.get_provider_registry = app._similar_songs_registry_restore

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "failed"
    assert body["error"]["code"] == 10
    assert "id" in body["error"]["message"]
    assert captured == []
    relay_errors = [
        event for event in logs if event.get("event") == "relay_upstream_error"
    ]
    assert relay_errors == []


def _make_app_with_relay(provider: Any | None) -> Any:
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


# --- Guard: overriding provider never relays ---


def test_overriding_provider_never_relays_even_with_upstream() -> None:
    """An overriding provider returns its own list and never falls back to relay."""
    app = _make_app_with_relay(OverridingProvider())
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
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert len(body["similarSongs"]["song"]) == 2
    assert captured == {}, f"relay was unexpectedly called: {captured}"
    routes.get_provider_registry = app._similar_songs_registry_restore


def test_overriding_provider_returns_empty_never_relays() -> None:
    """An overriding provider returning [] still never relays."""

    class EmptyOverridingProvider:
        id = "yandex"
        name = "Yandex"
        capabilities: frozenset[ProviderFeature] = frozenset(
            {ProviderFeature.SIMILAR_SONGS}
        )

        async def get_similar_songs(
            self, item_id: str, *, count: int = 50
        ) -> list[Track]:
            return []

    app = _make_app_with_relay(EmptyOverridingProvider())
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
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert body["similarSongs"]["song"] == []
    assert captured == {}, f"relay was unexpectedly called: {captured}"
    routes.get_provider_registry = app._similar_songs_registry_restore


# --- Relay fallthrough ---


class OtherPrefixProvider:
    """A provider for a different prefix; unknown-id prefixes still relay."""

    id = "mock"
    name = "Mock"


def test_other_provider_prefix_relays_untouched() -> None:
    """A provider for another prefix (mock) relays its own ids, prefix stripped."""
    app = _make_app_with_relay(OtherPrefixProvider())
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

    with (
        patch("subshim.api.routers.browse.relay", fake_relay),
        patch(
            "subshim.api.routers.relay._select_upstream",
            return_value=MagicMock(url="http://upstream"),
        ),
    ):
        response = client.get(
            "/rest/getSimilarSongs",
            params={"id": "mock:42", "count": 10, "f": "json", **GOOD},
        )
    assert response.status_code == 200
    # mock declares no SIMILAR_SONGS capability -> relay, id passed through untouched
    assert captured["path"] == "getSimilarSongs"
    assert "id=42" in captured["query"]
    routes.get_provider_registry = app._similar_songs_registry_restore


# --- No upstream -> empty envelope ---


def test_no_provider_no_upstream_returns_empty_envelope() -> None:
    """No provider for the id prefix and no upstream: empty envelope, HTTP 200."""
    app = _make_app_with_relay(None)
    client = TestClient(app)

    relay_called = False

    async def fake_relay(request: Any, path: str) -> Any:
        nonlocal relay_called
        relay_called = True
        raise AssertionError("relay must not be called when no upstream")

    from unittest.mock import patch

    with patch("subshim.api.routers.browse.relay", fake_relay):
        response = client.get(
            "/rest/getSimilarSongs",
            params={"id": "unknown:42", "count": 10, "f": "json", **GOOD},
        )
    assert response.status_code == 200
    assert not relay_called
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert body["similarSongs"]["song"] == []
    routes.get_provider_registry = app._similar_songs_registry_restore


# --- XML + .view ---


@pytest.mark.parametrize("path", ["getSimilarSongs", "getSimilarSongs.view"])
@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_route_xml_and_view_formats(path: str, response_format: str) -> None:
    """getSimilarSongs(.view) supports json and xml, with and without .view suffix."""
    app = _make_app_with_relay(OverridingProvider())
    client = TestClient(app)
    response = client.get(
        f"/rest/{path}",
        params={"id": "yandex:42", "count": 2, "f": response_format, **GOOD},
    )
    assert response.status_code == 200
    if response_format == "xml":
        import xml.etree.ElementTree as ET

        root = ET.fromstring(response.content)  # noqa: S314 - server-generated XML
        assert root.findtext("status") == "ok"
        songs = root.findall("similarSongs/song")
        assert len(songs) == 2
        assert songs[0].findtext("id") == "yandex:100"
    else:
        body = response.json()["subsonic-response"]
        assert body["status"] == "ok"
        songs = body["similarSongs"]["song"]
        assert len(songs) == 2
        assert songs[0]["id"] == "yandex:100"
    routes.get_provider_registry = app._similar_songs_registry_restore
