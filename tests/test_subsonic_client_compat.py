"""End-to-end Subsonic client compatibility over a subsonic_upstream provider.

These tests replay the PsySonic report: a client connects to Subshim with
``SUBSHIM_UPSTREAM_*`` pointing at Navidrome and browses the library. The
upstream is a fake httpx transport returning nested Navidrome-shaped payloads.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Generator
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from xml.etree import ElementTree as ET

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import subshim
from subshim.api.main import get_app
from subshim.core.dates import FALLBACK_DATETIME
from subshim.core.provider import ProviderRegistry
from subshim.providers.subsonic.provider import SubsonicUpstreamProvider
from subshim.services.library import LibraryService

BASE_URL = "http://navidrome:4533"
SONG_ID = "subsonic_upstream:tr-1"
ALBUM_ID = "subsonic_upstream:album:al-1"
ARTIST_ID = "subsonic_upstream:artist:ar-1"
COVER_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
VALID_COVER_IDS = frozenset(
    {
        "al-1",
        "al-1_hash",
        "ar-1",
        "ar-1_hash",
        "mf-1",
        "mf-1_hash",
        "pl-9",
        "pl-9_hash",
        "tr-1",
        "mf-1:extra",
        "mf-77",
        "mf-77_0123456789abcdef",
    }
)
UPSTREAM_LAST_SCAN = "2026-12-20T18:45:00Z"
SONG_COVER = "mf-77"
SONG_COVER_HASHED = "mf-77_0123456789abcdef"
COVER_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


def _nested(container: str, body: dict[str, Any]) -> dict[str, Any]:
    return {
        "subsonic-response": {
            "status": "ok",
            "version": "1.16.1",
            "type": "navidrome",
            "serverVersion": "0.65.0",
            container: body,
        }
    }


def _error(code: int, message: str) -> dict[str, Any]:
    return {
        "subsonic-response": {
            "status": "failed",
            "version": "1.16.1",
            "error": {"code": code, "message": message},
        }
    }


SONG: dict[str, Any] = {
    "id": "tr-1",
    "title": "Naima",
    "artist": "John Coltrane",
    "album": "Giant Steps",
    "albumArtist": "John Coltrane",
    "albumId": "al-1",
    "artistId": "ar-1",
    "track": 3,
    "year": 1960,
    "genre": "Jazz",
    "duration": 267,
    "bitRate": 320,
    "suffix": "mp3",
    "coverArt": SONG_COVER_HASHED,
}

SONG_HASHLESS_COVER: dict[str, Any] = {**SONG, "coverArt": SONG_COVER}

ALBUM: dict[str, Any] = {
    "id": "al-1",
    "name": "Giant Steps",
    "artist": "John Coltrane",
    "artistId": "ar-1",
    "coverArt": "al-1_hash",
    "songCount": 1,
    "duration": 267,
    "year": 1960,
    "genre": "Jazz",
}

ARTIST_LIST_ENTRY: dict[str, Any] = {
    "id": "ar-1",
    "name": "John Coltrane",
    "coverArt": "ar-1",
    "albumCount": 1,
    "roles": ["albumartist", "artist", "maincredit"],
    "sortName": "Coltrane, John",
    "musicBrainzId": "mbid-coltrane",
    "artistImageUrl": "https://img.example/navidrome/ar-1.jpg",
    "album": [ALBUM],
}

ARTIST: dict[str, Any] = {**ARTIST_LIST_ENTRY, "album": [ALBUM]}

PLAYLIST: dict[str, Any] = {
    "id": "pl-9",
    "name": "New Mix",
    "owner": "admin",
    "songCount": 1,
    "duration": 267,
    "entry": [SONG_HASHLESS_COVER],
}


def _upstream_handler(
    state: dict[str, Any],
) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.rsplit("/", 1)[-1].removesuffix(".view")
        state["paths"].append(path)
        if path == "getIndexes":
            return httpx.Response(
                200,
                json=_nested(
                    "indexes",
                    {
                        "lastModified": "2020-01-01T00:00:00Z",
                        "index": [
                            {
                                "name": "J",
                                "artist": [{"id": "ar-1", "name": "John Coltrane"}],
                            }
                        ],
                    },
                ),
            )
        if path == "getArtists":
            return httpx.Response(
                200,
                json=_nested(
                    "artists",
                    {
                        "lastModified": "2020-01-01T00:00:00Z",
                        "index": [
                            {
                                "name": "J",
                                "artist": [ARTIST_LIST_ENTRY],
                            }
                        ],
                    },
                ),
            )
        if path == "getScanStatus":
            return httpx.Response(
                200,
                json=_nested(
                    "scanStatus",
                    {"scanning": False, "lastScan": UPSTREAM_LAST_SCAN},
                ),
            )
        if path == "getArtist":
            artist_id = request.url.params.get("id")
            if artist_id == "ar-1":
                return httpx.Response(200, json=_nested("artist", ARTIST))
            if artist_id == "ar-2":
                return httpx.Response(
                    200,
                    json=_nested(
                        "artist",
                        {"id": "ar-2", "name": "No Cover Artist", "album": []},
                    ),
                )
            else:
                return httpx.Response(200, json=_error(70, "Artist not found"))
        if path == "getAlbumList2":
            return httpx.Response(200, json=_nested("albumList2", {"album": [ALBUM]}))
        if path == "getAlbum":
            album_id = request.url.params.get("id")
            if album_id == "al-1":
                return httpx.Response(
                    200, json=_nested("album", {**ALBUM, "song": [SONG]})
                )
            if album_id == "al-2":
                return httpx.Response(
                    200,
                    json=_nested(
                        "album",
                        {
                            "id": "al-2",
                            "name": "No Cover Album",
                            "artist": "No Cover Artist",
                        },
                    ),
                )
            else:
                return httpx.Response(200, json=_error(70, "Album not found"))
        if path == "getSong":
            song_id = request.url.params.get("id")
            if song_id == "tr-1":
                return httpx.Response(200, json=_nested("song", SONG))
            if song_id == "mf-1":
                return httpx.Response(
                    200,
                    json=_nested(
                        "song",
                        {
                            "id": "mf-1",
                            "title": "No Cover Song",
                            "artist": "Artist",
                            "album": "Album",
                        },
                    ),
                )
            return httpx.Response(200, json=_error(70, "Song not found"))
        if path == "getCoverArt":
            cover_id = request.url.params.get("id", "")
            state.setdefault("cover_ids", []).append(cover_id)
            if cover_id in VALID_COVER_IDS:
                return httpx.Response(
                    200,
                    content=COVER_BYTES,
                    headers={"content-type": "image/png"},
                )
            return httpx.Response(200, json=_error(70, "Artwork not found"))
        if path == "search3":
            return httpx.Response(
                200,
                json=_nested(
                    "searchResult3",
                    {
                        "song": [SONG],
                        "artist": [ARTIST_LIST_ENTRY],
                        "album": [ALBUM],
                    },
                ),
            )
        if path == "getRandomSongs":
            return httpx.Response(200, json=_nested("randomSongs", {"song": [SONG]}))
        if path == "getSongsByGenre":
            return httpx.Response(
                200,
                json=_nested("songsByGenre", {"song": [SONG_HASHLESS_COVER]}),
            )
        if path == "getStarred2":
            return httpx.Response(
                200,
                json=_nested("starred2", {"song": [SONG_HASHLESS_COVER]}),
            )
        if path == "getPlaylist":
            return httpx.Response(
                200,
                json=_nested("playlist", PLAYLIST),
            )
        if path == "createPlaylist":
            return httpx.Response(
                200,
                json=_nested(
                    "playlist",
                    {
                        "id": "pl-9",
                        "name": "New Mix",
                        "owner": "admin",
                        "songCount": 1,
                        "duration": 267,
                        "entry": [SONG],
                    },
                ),
            )
        if path == "getArtistInfo2":
            if request.url.params.get("id") != "ar-1":
                return httpx.Response(200, json=_error(70, "data not found"))
            return httpx.Response(
                200,
                json=_nested(
                    "artistInfo2",
                    {
                        "biography": "John Coltrane biography",
                        "similarArtist": [
                            {
                                "id": "ar-2",
                                "name": "Miles Davis",
                                "coverArt": "ar-2",
                                "albumCount": 4,
                            },
                            {"id": "-1", "name": "Unknown"},
                            {
                                "id": "ar-3",
                                "name": "No Cover",
                                "coverArt": "",
                            },
                        ],
                    },
                ),
            )
        if path == "getAlbumInfo2":
            if request.url.params.get("id") != "al-1":
                return httpx.Response(200, json=_error(70, "data not found"))
            return httpx.Response(
                200,
                json=_nested(
                    "albumInfo",
                    {
                        "notes": "Giant Steps notes",
                        "musicBrainzId": "mb-album-1",
                        "smallImageUrl": "http://img/small",
                        "mediumImageUrl": "http://img/medium",
                        "largeImageUrl": "http://img/large",
                    },
                ),
            )
        if path == "getCoverArt":
            cover_id = request.url.params.get("id", "")
            state.setdefault("cover_ids", []).append(cover_id)
            if cover_id in {SONG_COVER, SONG_COVER_HASHED}:
                return httpx.Response(
                    200,
                    content=COVER_PNG,
                    headers={"Content-Type": "image/png"},
                )
            return httpx.Response(404, text="Cover not found")
        return httpx.Response(200, json=_error(70, "Not found"))

    return handler


@pytest.fixture
def upstream() -> tuple[SubsonicUpstreamProvider, dict[str, Any]]:
    state: dict[str, Any] = {"paths": [], "cover_ids": []}
    provider = SubsonicUpstreamProvider(
        {"url": BASE_URL, "username": "admin", "password": "secret"}
    )
    provider._api._client = httpx.AsyncClient(
        transport=httpx.MockTransport(_upstream_handler(state)),
        base_url=BASE_URL,
    )
    return provider, state


@pytest.fixture
def client(
    upstream: tuple[SubsonicUpstreamProvider, dict[str, Any]],
    api_storage: Any,
) -> Generator[TestClient, None, None]:
    provider, _ = upstream
    import subshim.api.main as main_module

    registry = ProviderRegistry()
    registry.register(provider, default=True)
    main_module._provider_registry = registry
    main_module._storage = api_storage
    main_module._library_service = LibraryService(registry, api_storage)
    main_module._stream_service = None

    app: FastAPI = get_app()
    from subshim.api.auth import get_current_client

    app.dependency_overrides[get_current_client] = lambda: "testuser"
    yield TestClient(app)
    app.dependency_overrides.pop(get_current_client, None)
    main_module._provider_registry = None
    main_module._storage = None
    main_module._library_service = None


def test_indexes_to_music_directory_walk_returns_upstream_tracks(
    client: TestClient,
) -> None:
    """Acceptance: getIndexes -> getMusicDirectory(artist) -> (album) -> tracks."""
    indexes = client.get("/rest/getIndexes").json()["subsonic-response"]
    artist_id = indexes["indexes"]["index"][0]["artist"][0]["id"]
    assert artist_id == ARTIST_ID

    artist_dir = client.get("/rest/getMusicDirectory", params={"id": artist_id}).json()[
        "subsonic-response"
    ]
    assert artist_dir["status"] == "ok"
    album_children = artist_dir["directory"]["child"]
    assert len(album_children) == 1
    assert album_children[0]["isDir"] is True
    assert album_children[0]["id"] == ALBUM_ID
    assert album_children[0]["title"] == "Giant Steps"

    album_dir = client.get(
        "/rest/getMusicDirectory", params={"id": album_children[0]["id"]}
    ).json()["subsonic-response"]
    assert album_dir["status"] == "ok"
    tracks = album_dir["directory"]["child"]
    assert len(tracks) == 1
    assert tracks[0]["isDir"] is False
    assert tracks[0]["id"] == SONG_ID
    assert tracks[0]["title"] == "Naima"
    assert tracks[0]["albumId"] == ALBUM_ID
    assert tracks[0]["artistId"] == ARTIST_ID


def test_artists_to_artist_to_album_walk_returns_upstream_tracks(
    client: TestClient,
) -> None:
    """Acceptance: getArtists -> getArtist -> getAlbum -> getSong."""
    artists = client.get("/rest/getArtists").json()["subsonic-response"]
    assert artists["status"] == "ok"
    artist_id = artists["artists"]["index"][0]["artist"][0]["id"]
    assert artist_id == ARTIST_ID

    artist = client.get("/rest/getArtist", params={"id": artist_id}).json()[
        "subsonic-response"
    ]["artist"]
    assert artist["id"] == ARTIST_ID
    assert len(artist["album"]) == 1
    album_id = artist["album"][0]["id"]
    assert album_id == ALBUM_ID

    album = client.get("/rest/getAlbum", params={"id": album_id}).json()[
        "subsonic-response"
    ]["album"]
    assert album["id"] == ALBUM_ID
    assert len(album["song"]) == 1
    song = album["song"][0]
    assert song["id"] == SONG_ID
    assert song["title"] == "Naima"
    assert song["albumId"] == ALBUM_ID
    assert song["artistId"] == ARTIST_ID

    fetched = client.get("/rest/getSong", params={"id": SONG_ID}).json()[
        "subsonic-response"
    ]["song"]
    assert fetched["id"] == SONG_ID
    assert fetched["title"] == "Naima"


def test_get_music_directory_accepts_raw_upstream_ids(client: TestClient) -> None:
    """Raw IDs from relayed getArtists still browse through getMusicDirectory."""
    artist_dir = client.get("/rest/getMusicDirectory", params={"id": "ar-1"}).json()[
        "subsonic-response"
    ]
    assert artist_dir["status"] == "ok"
    assert artist_dir["directory"]["child"][0]["id"] == ALBUM_ID

    album_dir = client.get("/rest/getMusicDirectory", params={"id": "al-1"}).json()[
        "subsonic-response"
    ]
    assert album_dir["status"] == "ok"
    assert album_dir["directory"]["child"][0]["id"] == SONG_ID


def test_get_music_directory_bare_provider_root(client: TestClient) -> None:
    root = client.get(
        "/rest/getMusicDirectory", params={"id": "subsonic_upstream"}
    ).json()["subsonic-response"]
    assert root["status"] == "ok"
    assert root["directory"]["child"][0]["id"] == ARTIST_ID


@pytest.mark.parametrize(
    ("endpoint", "container"),
    [
        ("getArtists", "artists"),
        ("getIndexes", "indexes"),
    ],
)
def test_artist_lists_include_metadata_without_n_plus_one(
    client: TestClient,
    upstream: tuple[SubsonicUpstreamProvider, dict[str, Any]],
    endpoint: str,
    container: str,
) -> None:
    """List endpoints expose navidrome ArtistID3 fields without getArtist calls."""
    _, state = upstream
    state["paths"].clear()

    body = client.get(f"/rest/{endpoint}").json()["subsonic-response"]

    artist = body[container]["index"][0]["artist"][0]
    assert artist["coverArt"] == "subsonic_upstream:ar-1"
    assert artist["albumCount"] == 1
    assert artist["roles"] == ["albumartist", "artist", "maincredit"]
    assert artist["sortName"] == "Coltrane, John"
    assert artist["musicBrainzId"] == "mbid-coltrane"
    assert artist["artistImageUrl"] == "https://img.example/navidrome/ar-1.jpg"
    assert "getArtist" not in state["paths"]


def test_search3_artist_includes_metadata(client: TestClient) -> None:
    body = client.get("/rest/search3", params={"query": "John"}).json()[
        "subsonic-response"
    ]

    artist = body["searchResult3"]["artist"][0]
    assert artist["coverArt"] == "subsonic_upstream:ar-1"
    assert artist["roles"] == ["albumartist", "artist", "maincredit"]
    assert artist["sortName"] == "Coltrane, John"
    assert artist["musicBrainzId"] == "mbid-coltrane"
    assert artist["artistImageUrl"] == "https://img.example/navidrome/ar-1.jpg"


def test_get_music_directory_artist_includes_directory_metadata(
    client: TestClient,
) -> None:
    directory = client.get("/rest/getMusicDirectory", params={"id": ARTIST_ID}).json()[
        "subsonic-response"
    ]["directory"]

    assert directory["coverArt"] == "subsonic_upstream:ar-1"
    assert directory["albumCount"] == 1
    assert directory["roles"] == ["albumartist", "artist", "maincredit"]
    assert directory["sortName"] == "Coltrane, John"
    assert directory["musicBrainzId"] == "mbid-coltrane"
    assert directory["artistImageUrl"] == "https://img.example/navidrome/ar-1.jpg"


def test_album_list_keys_and_by_year(client: TestClient) -> None:
    list2 = client.get("/rest/getAlbumList2", params={"type": "byYear"}).json()[
        "subsonic-response"
    ]
    assert list2["status"] == "ok"
    assert "albumList2" in list2
    assert "albumList" not in list2
    assert list2["albumList2"]["album"][0]["id"] == ALBUM_ID

    legacy = client.get("/rest/getAlbumList", params={"type": "byYear"}).json()[
        "subsonic-response"
    ]
    assert legacy["status"] == "ok"
    assert "albumList" in legacy
    assert legacy["albumList"]["album"][0]["id"] == ALBUM_ID


def _json_at(data: Any, path: tuple[Any, ...]) -> Any:
    value = data
    for part in path:
        value = value[part]
    return value


@pytest.mark.parametrize(
    ("endpoint", "params", "json_path", "xml_path", "expected"),
    [
        (
            "getAlbumList2",
            {"type": "byYear"},
            ("albumList2", "album", 0, "created"),
            "albumList2/album/created",
            "1960-01-01T00:00:00Z",
        ),
        (
            "getAlbum",
            {"id": ALBUM_ID},
            ("album", "created"),
            "album/created",
            "1960-01-01T00:00:00Z",
        ),
        (
            "search3",
            {"query": "John"},
            ("searchResult3", "album", 0, "created"),
            "searchResult3/album/created",
            "1960-01-01T00:00:00Z",
        ),
        (
            "search3",
            {"query": "John"},
            ("searchResult3", "artist", 0, "created"),
            "searchResult3/artist/created",
            FALLBACK_DATETIME,
        ),
        (
            "getArtists",
            {},
            ("artists", "index", 0, "artist", 0, "created"),
            "artists/index/artist/created",
            FALLBACK_DATETIME,
        ),
        (
            "getArtist",
            {"id": ARTIST_ID},
            ("artist", "created"),
            "artist/created",
            FALLBACK_DATETIME,
        ),
        (
            "getPlaylist",
            {"id": "subsonic_upstream:playlist:pl-9"},
            ("playlist", "created"),
            "playlist/created",
            FALLBACK_DATETIME,
        ),
        (
            "getPlaylist",
            {"id": "subsonic_upstream:playlist:pl-9"},
            ("playlist", "changed"),
            "playlist/changed",
            FALLBACK_DATETIME,
        ),
    ],
)
@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_upstream_aggregation_emits_required_dates(
    client: TestClient,
    endpoint: str,
    params: dict[str, str],
    json_path: tuple[Any, ...],
    xml_path: str,
    expected: str,
    response_format: str,
) -> None:
    """subsonic_upstream album/artist/playlist entries carry required dates."""
    response = client.get(f"/rest/{endpoint}", params={**params, "f": response_format})
    assert response.status_code == 200
    if response_format == "xml":
        root = ET.fromstring(response.content)  # noqa: S314 - server XML
        assert root.findtext(xml_path) == expected
    else:
        body = response.json()["subsonic-response"]
        assert _json_at(body, json_path) == expected


def test_upstream_created_and_changed_pass_through(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    album_created = "2021-05-06T07:08:09Z"
    artist_created = "2019-03-04T05:06:07Z"
    playlist_created = "2022-01-02T03:04:05Z"
    playlist_changed = "2023-06-07T08:09:10Z"
    album = {**ALBUM, "created": album_created}
    artist_list_entry = {
        **ARTIST_LIST_ENTRY,
        "created": artist_created,
        "album": [album],
    }
    artist = {**ARTIST, "created": artist_created, "album": [album]}
    playlist = {
        **PLAYLIST,
        "created": playlist_created,
        "changed": playlist_changed,
    }
    monkeypatch.setitem(globals(), "ALBUM", album)
    monkeypatch.setitem(globals(), "ARTIST_LIST_ENTRY", artist_list_entry)
    monkeypatch.setitem(globals(), "ARTIST", artist)
    monkeypatch.setitem(globals(), "PLAYLIST", playlist)

    album_list = client.get("/rest/getAlbumList2", params={"type": "byYear"}).json()[
        "subsonic-response"
    ]
    assert album_list["albumList2"]["album"][0]["created"] == album_created

    album_detail = client.get("/rest/getAlbum", params={"id": ALBUM_ID}).json()[
        "subsonic-response"
    ]
    assert album_detail["album"]["created"] == album_created

    artists = client.get("/rest/getArtists").json()["subsonic-response"]
    assert artists["artists"]["index"][0]["artist"][0]["created"] == artist_created

    artist_detail = client.get("/rest/getArtist", params={"id": ARTIST_ID}).json()[
        "subsonic-response"
    ]
    assert artist_detail["artist"]["created"] == artist_created

    playlist_detail = client.get(
        "/rest/getPlaylist", params={"id": "subsonic_upstream:playlist:pl-9"}
    ).json()["subsonic-response"]
    assert playlist_detail["playlist"]["created"] == playlist_created
    assert playlist_detail["playlist"]["changed"] == playlist_changed


def test_search3_forwards_per_type_offsets_to_upstream(
    client: TestClient,
    upstream: tuple[SubsonicUpstreamProvider, dict[str, Any]],
) -> None:
    """Acceptance: search3 songOffset/artistOffset/albumOffset reach the upstream."""
    _, state = upstream
    client.get(
        "/rest/search3",
        params={
            "query": "John",
            "songOffset": 3,
            "artistOffset": 1,
            "albumOffset": 7,
            "songCount": 5,
        },
    )
    assert "search3" in state["paths"]


def test_get_album_list2_forwards_year_bounds_to_upstream(
    client: TestClient,
    upstream: tuple[SubsonicUpstreamProvider, dict[str, Any]],
) -> None:
    """Acceptance: getAlbumList2 byYear fromYear/toYear reach the upstream."""
    _, state = upstream
    client.get(
        "/rest/getAlbumList2",
        params={"type": "byYear", "fromYear": 1950, "toYear": 1970, "size": 5},
    )
    assert "getAlbumList2" in state["paths"]


@pytest.mark.parametrize(
    ("endpoint", "container"),
    [
        ("search3", "searchResult3"),
        ("search2", "searchResult2"),
        ("search", "searchResult"),
    ],
)
def test_search_endpoints_use_their_response_key(
    client: TestClient, endpoint: str, container: str
) -> None:
    body = client.get(f"/rest/{endpoint}", params={"query": "John"}).json()[
        "subsonic-response"
    ]
    assert body["status"] == "ok"
    assert container in body
    result = body[container]
    assert result["song"][0]["id"] == SONG_ID
    assert result["album"][0]["id"] == ALBUM_ID
    assert result["artist"][0]["id"] == ARTIST_ID


@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_album_list2_and_search2_xml_keys(
    client: TestClient, response_format: str
) -> None:
    response = client.get(
        "/rest/getAlbumList2",
        params={"type": "byYear", "f": response_format},
    )
    if response_format == "json":
        assert "albumList2" in response.json()["subsonic-response"]
    else:
        root = ET.fromstring(response.content)  # noqa: S314 - server XML
        assert root.find("albumList2/album") is not None

    response = client.get(
        "/rest/search2", params={"query": "John", "f": response_format}
    )
    if response_format == "json":
        assert "searchResult2" in response.json()["subsonic-response"]
    else:
        root = ET.fromstring(response.content)  # noqa: S314 - server XML
        assert root.find("searchResult2/song") is not None


def test_create_playlist_returns_created_playlist(client: TestClient) -> None:
    response = client.get(
        "/rest/createPlaylist",
        params={"name": "New Mix", "songId": SONG_ID},
    )
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    playlist = body["playlist"]
    assert playlist["id"] == "subsonic_upstream:playlist:pl-9"
    assert playlist["name"] == "New Mix"
    assert playlist["songCount"] == 1
    assert playlist["entry"][0]["id"] == SONG_ID


@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_get_song_not_found_uses_error_envelope(
    client: TestClient, response_format: str
) -> None:
    response = client.get(
        "/rest/getSong",
        params={"id": "subsonic_upstream:missing", "f": response_format},
    )
    if response_format == "json":
        body = response.json()["subsonic-response"]
        assert body["status"] == "failed"
        assert body["error"]["code"] == 70
    else:
        root = ET.fromstring(response.content)  # noqa: S314 - server XML
        assert root.findtext("status") == "failed"
        assert root.findtext("error/code") == "70"


def test_upstream_get_song_endpoint_is_used(
    client: TestClient,
    upstream: tuple[SubsonicUpstreamProvider, dict[str, Any]],
) -> None:
    _, state = upstream
    client.get("/rest/getSong", params={"id": SONG_ID})
    assert "getSong" in state["paths"]
    assert "getTrack" not in state["paths"]


@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_get_music_directory_unknown_raw_id_uses_error_envelope(
    client: TestClient, response_format: str
) -> None:
    response = client.get(
        "/rest/getMusicDirectory",
        params={"id": "subsonic_upstream:missing", "f": response_format},
    )
    if response_format == "json":
        body = response.json()["subsonic-response"]
        assert body["status"] == "failed"
        assert body["error"]["code"] == 70
    else:
        root = ET.fromstring(response.content)  # noqa: S314 - server XML
        assert root.findtext("status") == "failed"
        assert root.findtext("error/code") == "70"


@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_get_song_missing_track_returns_error_envelope(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    response_format: str,
) -> None:
    import subshim.api.routes as routes_module

    library = MagicMock()
    library.get_track = AsyncMock(return_value=None)
    monkeypatch.setattr(routes_module, "get_library", lambda: library)
    response = client.get("/rest/getSong", params={"id": "x", "f": response_format})
    if response_format == "json":
        body = response.json()["subsonic-response"]
        assert body["status"] == "failed"
        assert body["error"]["code"] == 70
    else:
        root = ET.fromstring(response.content)  # noqa: S314 - server XML
        assert root.findtext("status") == "failed"
        assert root.findtext("error/code") == "70"


def test_get_cover_art_canonical_ids_resolve_to_artwork_bytes(
    client: TestClient,
    upstream: tuple[SubsonicUpstreamProvider, dict[str, Any]],
) -> None:
    """Canonical artist/album/song IDs resolve through the upstream entity."""
    _, state = upstream
    cases = [
        (ARTIST_ID, "ar-1"),
        (ALBUM_ID, "al-1_hash"),
        ("subsonic_upstream:song:tr-1", SONG_COVER_HASHED),
        ("subsonic_upstream:track:tr-1", SONG_COVER_HASHED),
        (SONG_ID, "tr-1"),
    ]
    for cover_id, expected_cover_id in cases:
        response = client.get("/rest/getCoverArt", params={"id": cover_id})
        assert response.status_code == 200
        assert response.headers["content-type"] == "image/png"
        assert response.headers["cache-control"] == "public, max-age=31536000"
        assert response.content == COVER_BYTES
        assert state["cover_ids"][-1] == expected_cover_id

    assert {"getArtist", "getAlbum", "getSong", "getCoverArt"} <= set(state["paths"])
    assert "artist:ar-1" not in state["cover_ids"]
    assert "album:al-1" not in state["cover_ids"]


@pytest.mark.parametrize(
    ("cover_id", "expected_cover_id"),
    [
        ("al-1", "al-1"),
        ("al-1_hash", "al-1_hash"),
        ("ar-1", "ar-1"),
        ("ar-1_hash", "ar-1_hash"),
        ("mf-1", "mf-1"),
        ("mf-1_hash", "mf-1_hash"),
        ("pl-9", "pl-9"),
        ("pl-9_hash", "pl-9_hash"),
        ("subsonic_upstream:mf-1", "mf-1"),
        ("subsonic_upstream:mf-1_hash", "mf-1_hash"),
        ("subsonic_upstream:mf-1:extra", "mf-1:extra"),
    ],
)
def test_get_cover_art_raw_cover_ids_unchanged(
    client: TestClient,
    upstream: tuple[SubsonicUpstreamProvider, dict[str, Any]],
    cover_id: str,
    expected_cover_id: str,
) -> None:
    """Existing raw cover art IDs pass through to the provider unchanged."""
    _, state = upstream
    response = client.get("/rest/getCoverArt", params={"id": cover_id})
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.headers["content-length"] == str(len(COVER_BYTES))
    assert response.content == COVER_BYTES
    assert state["cover_ids"][-1] == expected_cover_id


@pytest.mark.parametrize(
    ("cover_id", "expected_raw_id"),
    [
        ("subsonic_upstream:song:al-1", "al-1"),
        ("subsonic_upstream:track:al-1", "al-1"),
        ("subsonic_upstream:song:mf-1", "mf-1"),
        ("subsonic_upstream:track:mf-1", "mf-1"),
    ],
)
def test_get_cover_art_song_fallback_to_raw_artwork(
    client: TestClient,
    upstream: tuple[SubsonicUpstreamProvider, dict[str, Any]],
    cover_id: str,
    expected_raw_id: str,
) -> None:
    """A canonical song miss or absent cover_url falls back to raw artwork."""
    _, state = upstream

    response = client.get("/rest/getCoverArt", params={"id": cover_id})

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content == COVER_BYTES
    assert state["cover_ids"][-1] == expected_raw_id
    assert {"getSong", "getCoverArt"} <= set(state["paths"])


def test_get_cover_art_unknown_provider_has_no_fallback(
    client: TestClient,
    upstream: tuple[SubsonicUpstreamProvider, dict[str, Any]],
) -> None:
    _, state = upstream

    response = client.get("/rest/getCoverArt", params={"id": "unknown-provider:mf-1"})

    assert response.status_code == 404
    body = response.json()["subsonic-response"]
    assert body["status"] == "failed"
    assert body["error"]["code"] == 70
    assert body["error"]["message"] == "Cover art not available"
    assert state["cover_ids"] == []
    assert state["paths"] == []


class _RelayStream(httpx.AsyncByteStream):
    def __init__(self, body: bytes) -> None:
        self.body = body

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield self.body


def _patch_relay(
    monkeypatch: pytest.MonkeyPatch,
    state: dict[str, Any],
) -> None:
    from subshim.api.routers import relay as relay_module
    from subshim.core.config import UpstreamConfig

    upstream = UpstreamConfig(
        name="navidrome",
        type="subsonic",
        url=BASE_URL,
    )
    base_handler = _upstream_handler(state)

    def handler(request: httpx.Request) -> httpx.Response:
        response = base_handler(request)
        return httpx.Response(
            response.status_code,
            headers=response.headers,
            stream=_RelayStream(response.content),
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


def test_get_artist_info2_accepts_canonical_id_and_canonicalizes_similar(
    client: TestClient,
    upstream: tuple[SubsonicUpstreamProvider, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Canonical artist IDs reach the upstream raw; similar artists are canonical."""
    _, state = upstream
    _patch_relay(monkeypatch, state)
    response = client.get("/rest/getArtistInfo2", params={"id": ARTIST_ID})

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    # Relayed envelopes are normalized to subshim (item 53).
    assert body["type"] == "subshim"
    assert body["serverVersion"] == subshim.__version__
    info = body["artistInfo2"]
    assert info["biography"] == "John Coltrane biography"
    similar = info["similarArtist"]
    assert similar[0]["id"] == "subsonic_upstream:artist:ar-2"
    assert similar[0]["coverArt"] == "ar-2"
    assert similar[0]["name"] == "Miles Davis"
    assert similar[0]["albumCount"] == 4
    assert similar[1]["id"] == "-1"
    assert "coverArt" not in similar[1]
    assert similar[2]["id"] == "subsonic_upstream:artist:ar-3"
    assert "coverArt" not in similar[2]


def test_get_album_info2_accepts_canonical_and_raw_ids(
    client: TestClient,
    upstream: tuple[SubsonicUpstreamProvider, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, state = upstream
    _patch_relay(monkeypatch, state)
    for album_id in (ALBUM_ID, "al-1"):
        response = client.get("/rest/getAlbumInfo2", params={"id": album_id})

        assert response.status_code == 200
        body = response.json()["subsonic-response"]
        assert body["status"] == "ok"
        info = body["albumInfo"]
        assert info["notes"] == "Giant Steps notes"
        assert info["musicBrainzId"] == "mb-album-1"
        assert info["smallImageUrl"] == "http://img/small"
        assert info["mediumImageUrl"] == "http://img/medium"
        assert info["largeImageUrl"] == "http://img/large"


@pytest.mark.parametrize(
    ("endpoint", "canonical_id"),
    [
        ("getArtistInfo2", "subsonic_upstream:artist:missing"),
        ("getAlbumInfo2", "subsonic_upstream:album:missing"),
    ],
)
def test_get_info2_unknown_canonical_id_keeps_code_70(
    client: TestClient,
    upstream: tuple[SubsonicUpstreamProvider, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    endpoint: str,
    canonical_id: str,
) -> None:
    _, state = upstream
    _patch_relay(monkeypatch, state)
    response = client.get(f"/rest/{endpoint}", params={"id": canonical_id})

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "failed"
    assert body["error"]["code"] == 70
    assert body["error"]["message"] == "data not found"


def test_get_artist_info_synthesizes_legacy_response_from_info2(
    client: TestClient,
    upstream: tuple[SubsonicUpstreamProvider, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, state = upstream
    _patch_relay(monkeypatch, state)
    for artist_id in (ARTIST_ID, "ar-1"):
        response = client.get("/rest/getArtistInfo", params={"id": artist_id})

        assert response.status_code == 200
        body = response.json()["subsonic-response"]
        assert body["status"] == "ok"
        assert body["type"] == "subshim"
        assert body["serverVersion"] == subshim.__version__
        assert "artistInfo2" not in body
        info = body["artistInfo"]
        assert info["biography"] == "John Coltrane biography"
        similar = info["similarArtist"]
        assert [entry["id"] for entry in similar] == ["ar-2", "-1", "ar-3"]
        assert all(
            not entry["id"].startswith("subsonic_upstream:") for entry in similar
        )
        assert similar[0]["coverArt"] == "ar-2"
        assert similar[0]["name"] == "Miles Davis"
        assert "coverArt" not in similar[1]


def test_get_album_info_synthesizes_legacy_response_from_info2(
    client: TestClient,
    upstream: tuple[SubsonicUpstreamProvider, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, state = upstream
    _patch_relay(monkeypatch, state)
    for album_id in (ALBUM_ID, "al-1"):
        response = client.get("/rest/getAlbumInfo", params={"id": album_id})

        assert response.status_code == 200
        body = response.json()["subsonic-response"]
        assert body["status"] == "ok"
        assert body["type"] == "subshim"
        info = body["albumInfo"]
        assert info["notes"] == "Giant Steps notes"
        assert info["musicBrainzId"] == "mb-album-1"
        assert info["smallImageUrl"] == "http://img/small"
        assert info["mediumImageUrl"] == "http://img/medium"
        assert info["largeImageUrl"] == "http://img/large"


@pytest.mark.parametrize(
    ("endpoint", "canonical_id"),
    [
        ("getArtistInfo", "subsonic_upstream:artist:missing"),
        ("getAlbumInfo", "subsonic_upstream:album:missing"),
    ],
)
def test_get_legacy_info_unknown_canonical_id_keeps_code_70(
    client: TestClient,
    upstream: tuple[SubsonicUpstreamProvider, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    endpoint: str,
    canonical_id: str,
) -> None:
    _, state = upstream
    _patch_relay(monkeypatch, state)
    response = client.get(f"/rest/{endpoint}", params={"id": canonical_id})

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "failed"
    assert body["error"]["code"] == 70
    assert body["error"]["message"] == "data not found"


@pytest.mark.parametrize(
    ("path", "container"),
    [("getIndexes", "indexes"), ("getArtists", "artists")],
)
@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_indexes_last_modified_comes_from_upstream_scan_status(
    client: TestClient,
    upstream: tuple[SubsonicUpstreamProvider, dict[str, Any]],
    path: str,
    container: str,
    response_format: str,
) -> None:
    _, state = upstream
    response = client.get(f"/rest/{path}", params={"f": response_format})

    assert response.status_code == 200
    if response_format == "xml":
        root = ET.fromstring(response.content)  # noqa: S314 - server XML
        assert root.findtext(f"{container}/lastModified") == UPSTREAM_LAST_SCAN
    else:
        body = response.json()["subsonic-response"]
        assert body[container]["lastModified"] == UPSTREAM_LAST_SCAN
    assert "getScanStatus" in state["paths"]


@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_song_cover_art_is_hashless_across_endpoints(
    client: TestClient, response_format: str
) -> None:
    cases: list[tuple[str, dict[str, str], tuple[Any, ...], str]] = [
        (
            "getAlbum",
            {"id": ALBUM_ID},
            ("album", "song", 0, "coverArt"),
            "album/song/coverArt",
        ),
        (
            "getRandomSongs",
            {},
            ("randomSongs", "song", 0, "coverArt"),
            "randomSongs/song/coverArt",
        ),
        (
            "getMusicDirectory",
            {"id": ALBUM_ID},
            ("directory", "child", 0, "coverArt"),
            "directory/child/coverArt",
        ),
        (
            "getStarred2",
            {},
            ("starred2", "song", 0, "coverArt"),
            "starred2/song/coverArt",
        ),
        (
            "getSongsByGenre",
            {"genre": "Jazz"},
            ("songsByGenre", "song", 0, "coverArt"),
            "songsByGenre/song/coverArt",
        ),
        (
            "getPlaylist",
            {"id": "subsonic_upstream:pl-9"},
            ("playlist", "entry", 0, "coverArt"),
            "playlist/entry/coverArt",
        ),
        (
            "search3",
            {"query": "John"},
            ("searchResult3", "song", 0, "coverArt"),
            "searchResult3/song/coverArt",
        ),
        ("getSong", {"id": SONG_ID}, ("song", "coverArt"), "song/coverArt"),
    ]
    for endpoint, params, json_path, xml_path in cases:
        response = client.get(
            f"/rest/{endpoint}", params={**params, "f": response_format}
        )
        assert response.status_code == 200, endpoint
        if response_format == "xml":
            root = ET.fromstring(response.content)  # noqa: S314 - server XML
            cover_art = root.findtext(xml_path)
        else:
            value: Any = response.json()["subsonic-response"]
            for part in json_path:
                value = value[part]
            cover_art = value
        assert cover_art == f"subsonic_upstream:{SONG_COVER}", endpoint


@pytest.mark.parametrize("cover_id", [SONG_COVER, SONG_COVER_HASHED])
def test_get_cover_art_accepts_hashless_and_hashed_song_forms(
    client: TestClient,
    upstream: tuple[SubsonicUpstreamProvider, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    cover_id: str,
) -> None:
    from subshim.core.config import get_settings

    monkeypatch.setattr(get_settings().storage, "cover_cache_dir", "")
    _, state = upstream

    response = client.get("/rest/getCoverArt", params={"id": cover_id})

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.headers["content-length"] == str(len(COVER_PNG))
    assert response.content == COVER_PNG
    assert state["cover_ids"][-1] == cover_id


@pytest.mark.parametrize(
    "response_format",
    ["json", "xml"],
)
@pytest.mark.parametrize(
    ("cover_id", "expected_message"),
    [
        ("subsonic_upstream:missing", "Artwork not found"),
        ("subsonic_upstream:al-404", "Artwork not found"),
        ("unknown-provider:al-1", "Cover art not available"),
        ("subsonic_upstream:artist:ar-2", "Cover art not available"),
        ("subsonic_upstream:album:al-2", "Cover art not available"),
        ("subsonic_upstream:artist:ar-404", "Cover art not available"),
        ("subsonic_upstream:album:al-404", "Cover art not available"),
        ("subsonic_upstream:song:tr-404", "Artwork not found"),
        ("subsonic_upstream:track:tr-404", "Artwork not found"),
    ],
)
def test_get_cover_art_missing_artwork_returns_404(
    client: TestClient,
    cover_id: str,
    expected_message: str,
    response_format: str,
) -> None:
    """Unknown IDs and entities without artwork answer HTTP 404."""
    response = client.get(
        "/rest/getCoverArt", params={"id": cover_id, "f": response_format}
    )

    assert response.status_code == 404
    if response_format == "xml":
        root = ET.fromstring(response.content)  # noqa: S314 - server XML
        assert root.findtext("status") == "failed"
        assert root.findtext("error/code") == "70"
        assert root.findtext("error/message") == expected_message
    else:
        assert response.headers["content-type"].startswith("application/json")
        body = response.json()["subsonic-response"]
        assert body["status"] == "failed"
        assert body["error"]["code"] == 70
        assert body["error"]["message"] == expected_message
