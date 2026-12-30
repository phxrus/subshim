"""Tests for search endpoints with artists and albums."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from subshim.api.main import get_app
from subshim.core.models import Album, Artist, Track
from subshim.core.provider import SearchResult
from subshim.services.library import ProviderUnavailableError


@pytest.fixture
def app() -> FastAPI:
    import subshim.api.main as main_module
    from subshim.api.auth import get_current_client

    main_module._provider_registry = None
    main_module._storage = None
    main_module._library_service = None
    main_module._stream_service = None

    app = get_app()

    def _mock_client() -> str:
        return "testuser"

    app.dependency_overrides[get_current_client] = _mock_client
    return app


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


def _mock_library(
    monkeypatch: pytest.MonkeyPatch,
    *,
    tracks: list[Track] | None = None,
    artists: list[Artist] | None = None,
    albums: list[Album] | None = None,
) -> MagicMock:
    import subshim.api.routes as routes_module

    mock_lib = MagicMock()
    mock_lib.search = AsyncMock(return_value=tracks or [])
    mock_lib.search_all = AsyncMock(
        return_value=SearchResult(
            tracks=tracks or [], artists=artists or [], albums=albums or []
        )
    )
    monkeypatch.setattr(routes_module, "get_library", lambda: mock_lib)
    return mock_lib


def test_search3_returns_artists_and_albums(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_library(
        monkeypatch,
        tracks=[
            Track(
                id="subsonic_upstream:track1",
                provider="subsonic_upstream",
                title="Test Song",
                artist="Test Artist",
                album="Test Album",
                duration_seconds=180,
            )
        ],
        artists=[
            Artist(
                id="subsonic_upstream:artist1",
                provider="subsonic_upstream",
                name="Test Artist",
            )
        ],
        albums=[
            Album(
                id="subsonic_upstream:album1",
                provider="subsonic_upstream",
                title="Test Album",
                artist="Test Artist",
                track_count=10,
                duration_seconds=1800,
            )
        ],
    )

    resp = client.get("/rest/search3?query=test")
    data = resp.json()["subsonic-response"]["searchResult3"]
    assert len(data["artist"]) == 1
    assert data["artist"][0]["id"] == "subsonic_upstream:artist:artist1"
    assert len(data["album"]) == 1
    assert data["album"][0]["id"] == "subsonic_upstream:album:album1"
    assert len(data["song"]) == 1


def test_search3_artist_includes_list_metadata(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """search3.artist carries the same list fields as getArtists."""
    _mock_library(
        monkeypatch,
        artists=[
            Artist(
                id="subsonic_upstream:artist1",
                provider="subsonic_upstream",
                name="Test Artist",
                cover_url="ar-1",
                album_count=2,
                roles=["albumartist", "artist", "maincredit"],
                sort_name="Artist, Test",
                musicbrainz_id="mbid-1",
                artist_image_url="https://img.example/ar-1.jpg",
            )
        ],
    )

    resp = client.get("/rest/search3?query=test")
    artist = resp.json()["subsonic-response"]["searchResult3"]["artist"][0]

    assert artist == {
        "id": "subsonic_upstream:artist:artist1",
        "name": "Test Artist",
        "coverArt": "ar-1",
        "albumCount": 2,
        "roles": ["albumartist", "artist", "maincredit"],
        "sortName": "Artist, Test",
        "musicBrainzId": "mbid-1",
        "artistImageUrl": "https://img.example/ar-1.jpg",
        "created": "1970-01-01T00:00:00Z",
    }


def test_search3_artist_omits_absent_list_metadata(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Absent optional artist fields are omitted from search3.artist."""
    _mock_library(
        monkeypatch,
        artists=[
            Artist(
                id="subsonic_upstream:artist2",
                provider="subsonic_upstream",
                name="Minimal Artist",
            )
        ],
    )

    resp = client.get("/rest/search3?query=minimal")
    artist = resp.json()["subsonic-response"]["searchResult3"]["artist"][0]

    assert artist == {
        "id": "subsonic_upstream:artist:artist2",
        "name": "Minimal Artist",
        "albumCount": 0,
        "created": "1970-01-01T00:00:00Z",
    }


def test_search3_respects_limits(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    artists = [
        Artist(
            id=f"subsonic_upstream:a{i}",
            provider="subsonic_upstream",
            name=f"Artist {i}",
        )
        for i in range(5)
    ]
    albums = [
        Album(
            id=f"subsonic_upstream:alb{i}",
            provider="subsonic_upstream",
            title=f"Album {i}",
            artist="A",
            track_count=10,
            duration_seconds=100,
        )
        for i in range(5)
    ]
    _mock_library(monkeypatch, artists=artists, albums=albums)

    resp = client.get("/rest/search3?query=x&artistCount=2&albumCount=3")
    data = resp.json()["subsonic-response"]["searchResult3"]
    assert len(data["artist"]) == 2
    assert len(data["album"]) == 3


def test_search_empty_result(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_library(monkeypatch)
    resp = client.get("/rest/search3?query=empty")
    data = resp.json()["subsonic-response"]["searchResult3"]
    assert data["artist"] == []
    assert data["album"] == []
    assert data["song"] == []


@pytest.mark.parametrize("endpoint", ["search3", "search2"])
def test_search_forwards_per_type_offsets_and_counts(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, endpoint: str
) -> None:
    mock_lib = _mock_library(monkeypatch)

    resp = client.get(
        f"/rest/{endpoint}",
        params={
            "query": "x",
            "songOffset": 5,
            "artistOffset": 2,
            "albumOffset": 1,
            "songCount": 3,
            "artistCount": 4,
            "albumCount": 6,
        },
    )

    assert resp.status_code == 200
    mock_lib.search_all.assert_awaited_once_with(
        "x",
        limit=3,
        artist_count=4,
        album_count=6,
        song_offset=5,
        artist_offset=2,
        album_offset=1,
        music_folder_ids=None,
    )


@pytest.mark.parametrize("endpoint", ["search3", "search2"])
def test_search_defaults_counts_and_zero_offsets(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, endpoint: str
) -> None:
    mock_lib = _mock_library(monkeypatch)

    resp = client.get(f"/rest/{endpoint}?query=x")

    assert resp.status_code == 200
    mock_lib.search_all.assert_awaited_once_with(
        "x",
        limit=20,
        artist_count=10,
        album_count=10,
        song_offset=0,
        artist_offset=0,
        album_offset=0,
        music_folder_ids=None,
    )


@pytest.mark.parametrize("endpoint", ["search3", "search2"])
def test_search_legacy_offset_and_limit_are_aliases(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, endpoint: str
) -> None:
    mock_lib = _mock_library(monkeypatch)

    resp = client.get(f"/rest/{endpoint}?query=x&offset=7&limit=9")

    assert resp.status_code == 200
    mock_lib.search_all.assert_awaited_once_with(
        "x",
        limit=9,
        artist_count=10,
        album_count=10,
        song_offset=7,
        artist_offset=0,
        album_offset=0,
        music_folder_ids=None,
    )


@pytest.mark.parametrize("endpoint", ["search3", "search2"])
def test_search_subsonic_names_win_over_legacy_aliases(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, endpoint: str
) -> None:
    mock_lib = _mock_library(monkeypatch)

    resp = client.get(
        f"/rest/{endpoint}?query=x&offset=7&limit=9&songOffset=2&songCount=4"
    )

    assert resp.status_code == 200
    mock_lib.search_all.assert_awaited_once_with(
        "x",
        limit=4,
        artist_count=10,
        album_count=10,
        song_offset=2,
        artist_offset=0,
        album_offset=0,
        music_folder_ids=None,
    )


def test_legacy_search_maps_offset_and_limit_to_song_page(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    mock_lib = _mock_library(monkeypatch)

    resp = client.get("/rest/search?query=x&offset=3&limit=5")

    assert resp.status_code == 200
    mock_lib.search_all.assert_awaited_once_with(
        "x",
        limit=5,
        artist_count=10,
        album_count=10,
        song_offset=3,
        artist_offset=0,
        album_offset=0,
        music_folder_ids=None,
    )


@pytest.mark.parametrize(
    ("endpoint", "params"),
    [
        ("search3", {"songOffset": -1}),
        ("search2", {"artistOffset": -1}),
        ("search3", {"albumOffset": -1}),
        ("search3", {"offset": -1}),
        ("search2", {"songOffset": "abc"}),
        ("search3", {"artistOffset": "1.5"}),
        ("search2", {"albumOffset": "x"}),
        ("search", {"offset": -1}),
        ("search", {"offset": "nope"}),
    ],
)
def test_search_invalid_offsets_return_code_10(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    endpoint: str,
    params: dict[str, str | int],
) -> None:
    mock_lib = _mock_library(monkeypatch)

    resp = client.get(f"/rest/{endpoint}", params={"query": "x", **params})

    assert resp.status_code == 200
    body = resp.json()["subsonic-response"]
    assert body["status"] == "failed"
    assert body["error"]["code"] == 10
    mock_lib.search_all.assert_not_awaited()


def test_search_slices_songs_to_song_count(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracks = [
        Track(
            id=f"subsonic_upstream:t{i}",
            provider="subsonic_upstream",
            title=f"Song {i}",
            artist="Artist",
            album="Album",
        )
        for i in range(5)
    ]
    mock_lib = _mock_library(monkeypatch, tracks=tracks)

    resp = client.get("/rest/search3?query=x&songCount=2")

    assert resp.status_code == 200
    data = resp.json()["subsonic-response"]["searchResult3"]
    assert len(data["song"]) == 2
    mock_lib.search_all.assert_awaited_once_with(
        "x",
        limit=2,
        artist_count=10,
        album_count=10,
        song_offset=0,
        artist_offset=0,
        album_offset=0,
        music_folder_ids=None,
    )


@pytest.mark.parametrize(
    ("path", "container"),
    [
        ("/rest/search3?query=test", "searchResult3"),
        ("/rest/search2?query=test", "searchResult2"),
        ("/rest/search?query=test", "searchResult"),
    ],
)
def test_search_endpoints_use_their_response_key(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    container: str,
) -> None:
    _mock_library(
        monkeypatch,
        tracks=[
            Track(
                id="subsonic_upstream:track1",
                provider="subsonic_upstream",
                title="Test Song",
                artist="Test Artist",
                album="Test Album",
            )
        ],
    )

    resp = client.get(path)
    body = resp.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert len(body[container]["song"]) == 1


@pytest.mark.parametrize("response_format", ["json", "xml"])
@pytest.mark.parametrize("endpoint", ["search3", "search2", "search"])
def test_search_provider_unavailable_uses_error_envelope(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    response_format: str,
    endpoint: str,
) -> None:
    import subshim.api.routes as routes_module

    mock_lib = MagicMock()
    mock_lib.search_all = AsyncMock(side_effect=ProviderUnavailableError(["mock"]))
    monkeypatch.setattr(routes_module, "get_library", lambda: mock_lib)

    resp = client.get(f"/rest/{endpoint}", params={"query": "x", "f": response_format})
    assert resp.status_code == 200
    if response_format == "xml":
        assert "<status>failed</status>" in resp.text
        assert "<error>" in resp.text
    else:
        body = resp.json()["subsonic-response"]
        assert body["status"] == "failed"
        assert body["error"]["code"] == 0
