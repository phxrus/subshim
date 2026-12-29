"""Tests for providers/subsonic/provider.py nested response parsing."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from subshim.core.models import Album, Artist, Quality, Track
from subshim.providers.subsonic import provider as provider_module
from subshim.providers.subsonic.api import SubsonicError
from subshim.providers.subsonic.provider import SubsonicUpstreamProvider

BASE_URL = "http://subsonic.example.com"


def _provider(payload: dict[str, Any]) -> SubsonicUpstreamProvider:
    provider = SubsonicUpstreamProvider({"url": BASE_URL})
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json=payload, request=request)
    )
    provider._api._client = httpx.AsyncClient(transport=transport, base_url=BASE_URL)
    return provider


@pytest.mark.parametrize(
    ("config", "expected_verify", "expected_ca_bundle"),
    [
        ({"url": BASE_URL}, True, ""),
        ({"url": BASE_URL, "verify": False}, False, ""),
        (
            {"url": BASE_URL, "verify": True, "ca_bundle": "/etc/subshim/ca.pem"},
            True,
            "/etc/subshim/ca.pem",
        ),
    ],
)
def test_provider_passes_upstream_tls_options(
    monkeypatch: pytest.MonkeyPatch,
    config: dict[str, Any],
    expected_verify: bool,
    expected_ca_bundle: str,
) -> None:
    """The provider forwards verify and ca_bundle from upstream config."""
    captured: dict[str, Any] = {}

    class _FakeAPI:
        def __init__(self, **kwargs: Any) -> None:
            captured.update(kwargs)

    monkeypatch.setattr(provider_module, "SubsonicAPI", _FakeAPI)

    SubsonicUpstreamProvider(config)

    assert captured["verify"] is expected_verify
    assert captured["ca_bundle"] == expected_ca_bundle


def _assert_track(track: Track) -> None:
    assert isinstance(track, Track)
    assert track.id == "subsonic_upstream:tr-1"
    assert track.provider == "subsonic_upstream"
    assert track.title == "Naima"
    assert track.artist == "John Coltrane"
    assert track.album == "Giant Steps"
    assert track.album_artist == "John Coltrane"
    assert track.album_id == "al-2"
    assert track.artist_id == "ar-1"
    assert track.duration_seconds == 267
    assert track.track_number == 3
    assert track.year == 1960
    assert track.genre == "Jazz"
    assert track.bitrate == 320
    assert track.codec == "mp3"
    assert track.downloaded_quality == Quality.HIGH


@pytest.mark.parametrize("key", ["albumList2", "albumList"])
async def test_get_album_list_returns_typed_albums(
    subsonic_responses: dict[str, dict[str, Any]], key: str
) -> None:
    provider = _provider(subsonic_responses[key])

    albums = await provider.get_album_list("newest", size=5, offset=0)

    assert len(albums) == 1
    album = albums[0]
    assert isinstance(album, Album)
    assert album.id == "subsonic_upstream:al-1"
    assert album.provider == "subsonic_upstream"
    assert album.title == "Blue Train"
    assert album.artist == "John Coltrane"
    assert album.artist_id == "subsonic_upstream:ar-1"
    assert album.year == 1957
    assert album.genre == "Jazz"
    assert album.cover_url == "subsonic_upstream:al-1"
    assert album.track_count == 5
    assert album.duration_seconds == 2571


@pytest.mark.parametrize("key", ["searchResult3", "searchResult2", "searchResult"])
async def test_search_page_forwards_counts_and_offsets_upstream(
    subsonic_responses: dict[str, dict[str, Any]], key: str
) -> None:
    """search_page: forwards song/artist/album counts and offsets to upstream."""
    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        return httpx.Response(200, json=subsonic_responses[key], request=request)

    transport = httpx.MockTransport(handler)
    provider = SubsonicUpstreamProvider({"url": BASE_URL})
    provider._api._client = httpx.AsyncClient(transport=transport, base_url=BASE_URL)

    result = await provider.search_page(
        "John Coltrane",
        song_count=5,
        song_offset=3,
        artist_count=2,
        artist_offset=1,
        album_count=4,
        album_offset=0,
    )

    assert "/rest/search3" in captured["url"]
    assert "songCount=5" in captured["url"]
    assert "songOffset=3" in captured["url"]
    assert "artistCount=2" in captured["url"]
    assert "artistOffset=1" in captured["url"]
    assert "albumCount=4" in captured["url"]
    assert "albumOffset" not in captured["url"]

    assert len(result.tracks) == 1
    assert len(result.artists) == 1
    assert len(result.albums) == 1


async def test_get_album_list_by_year_forwards_type_and_bounds_upstream(
    subsonic_responses: dict[str, dict[str, Any]],
) -> None:
    """get_album_list_by_year: sends type=byYear plus fromYear/toYear when set."""
    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        return httpx.Response(
            200, json=subsonic_responses["albumList2"], request=request
        )

    transport = httpx.MockTransport(handler)
    provider = SubsonicUpstreamProvider({"url": BASE_URL})
    provider._api._client = httpx.AsyncClient(transport=transport, base_url=BASE_URL)

    albums = await provider.get_album_list_by_year(
        from_year=1950, to_year=1970, size=5, offset=0
    )

    assert "/rest/getAlbumList2" in captured["url"]
    assert "type=byYear" in captured["url"]
    assert "fromYear=1950" in captured["url"]
    assert "toYear=1970" in captured["url"]
    assert len(albums) == 1
    assert albums[0].id == "subsonic_upstream:al-1"


async def test_get_album_list_by_year_omits_bounds_when_none(
    subsonic_responses: dict[str, dict[str, Any]],
) -> None:
    """get_album_list_by_year: no fromYear/toYear when both bounds are None."""
    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        return httpx.Response(
            200, json=subsonic_responses["albumList2"], request=request
        )

    transport = httpx.MockTransport(handler)
    provider = SubsonicUpstreamProvider({"url": BASE_URL})
    provider._api._client = httpx.AsyncClient(transport=transport, base_url=BASE_URL)

    await provider.get_album_list_by_year(size=5, offset=0)

    assert "type=byYear" in captured["url"]
    assert "fromYear" not in captured["url"]
    assert "toYear" not in captured["url"]


@pytest.mark.parametrize(
    ("key", "method"),
    [("randomSongs", "random"), ("songsByGenre", "genre")],
)
async def test_song_list_endpoints_return_typed_tracks(
    subsonic_responses: dict[str, dict[str, Any]], key: str, method: str
) -> None:
    provider = _provider(subsonic_responses[key])

    if method == "random":
        tracks = await provider.get_random_songs(size=5, genre="Jazz")
    else:
        tracks = await provider.get_songs_by_genre("Jazz", count=5, offset=2)

    assert len(tracks) == 1
    _assert_track(tracks[0])


@pytest.mark.parametrize("key", ["searchResult3", "searchResult2", "searchResult"])
async def test_search_and_search_all_parse_nested_result_aliases(
    subsonic_responses: dict[str, dict[str, Any]], key: str
) -> None:
    provider = _provider(subsonic_responses[key])

    tracks = await provider.search("Naima", limit=5)
    assert len(tracks) == 1
    _assert_track(tracks[0])

    result = await provider.search_all("John Coltrane", limit=5)
    assert len(result.tracks) == 1
    _assert_track(result.tracks[0])
    assert len(result.artists) == 1
    artist = result.artists[0]
    assert isinstance(artist, Artist)
    assert artist.id == "subsonic_upstream:ar-1"
    assert artist.provider == "subsonic_upstream"
    assert artist.name == "John Coltrane"
    assert artist.cover_url == "subsonic_upstream:ar-1"
    assert len(result.albums) == 1
    album = result.albums[0]
    assert isinstance(album, Album)
    assert album.id == "subsonic_upstream:al-1"
    assert album.title == "Blue Train"


async def test_get_all_artists_uses_get_artists_list_fields_without_n_plus_one() -> (
    None
):
    """getArtists ArtistID3 entries feed list fields with no getArtist calls."""
    request_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.rsplit("/", 1)[-1].removesuffix(".view")
        request_paths.append(path)
        if path != "getArtists":
            return httpx.Response(404, request=request)
        return httpx.Response(
            200,
            json={
                "subsonic-response": {
                    "status": "ok",
                    "artists": {
                        "index": [
                            {
                                "name": "A",
                                "artist": [
                                    {
                                        "id": "ar-1",
                                        "name": "The Artist",
                                        "coverArt": "ar-1",
                                        "albumCount": 2,
                                        "roles": [
                                            "albumartist",
                                            "artist",
                                            "maincredit",
                                        ],
                                        "sortName": "Artist, The",
                                        "musicBrainzId": "mbid-1",
                                        "artistImageUrl": "https://img/ar-1.jpg",
                                    }
                                ],
                            }
                        ]
                    },
                }
            },
            request=request,
        )

    provider = SubsonicUpstreamProvider({"url": BASE_URL})
    provider._api._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url=BASE_URL
    )

    artists = await provider.get_all_artists()

    assert request_paths == ["getArtists"]
    assert len(artists) == 1
    artist = artists[0]
    assert artist.id == "subsonic_upstream:ar-1"
    assert artist.cover_url == "subsonic_upstream:ar-1"
    assert artist.album_count == 2
    assert artist.roles == ["albumartist", "artist", "maincredit"]
    assert artist.sort_name == "Artist, The"
    assert artist.musicbrainz_id == "mbid-1"
    assert artist.artist_image_url == "https://img/ar-1.jpg"


async def test_get_all_artists_falls_back_to_get_indexes() -> None:
    """An upstream without getArtists still lists artists through getIndexes."""
    request_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.rsplit("/", 1)[-1].removesuffix(".view")
        request_paths.append(path)
        if path == "getArtists":
            return httpx.Response(
                200,
                json={
                    "subsonic-response": {
                        "status": "failed",
                        "error": {"code": 0, "message": "not implemented"},
                    }
                },
                request=request,
            )
        if path == "getIndexes":
            return httpx.Response(
                200,
                json={
                    "subsonic-response": {
                        "status": "ok",
                        "indexes": {
                            "index": [
                                {
                                    "name": "L",
                                    "artist": [{"id": "ar-2", "name": "Legacy"}],
                                }
                            ]
                        },
                    }
                },
                request=request,
            )
        return httpx.Response(404, request=request)

    provider = SubsonicUpstreamProvider({"url": BASE_URL})
    provider._api._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url=BASE_URL
    )

    artists = await provider.get_all_artists()

    assert request_paths == ["getArtists", "getIndexes"]
    assert [artist.name for artist in artists] == ["Legacy"]
    assert artists[0].roles is None


@pytest.mark.parametrize(
    ("scan_status", "expected"),
    [
        (
            {"scanning": False, "lastScan": "2026-12-20T18:45:00Z"},
            "2026-12-20T18:45:00Z",
        ),
        ({"scanning": False, "lastScan": ""}, None),
        ({"scanning": False, "lastScan": 12345}, None),
        ({"scanning": False}, None),
    ],
)
async def test_get_library_last_modified_reads_last_scan(
    scan_status: dict[str, Any], expected: str | None
) -> None:
    provider = _provider(
        {"subsonic-response": {"status": "ok", "scanStatus": scan_status}}
    )

    assert await provider.get_library_last_modified() == expected


async def test_get_library_last_modified_missing_scan_status_returns_none() -> None:
    provider = _provider({"subsonic-response": {"status": "ok"}})

    assert await provider.get_library_last_modified() is None


async def test_get_library_last_modified_upstream_failure_propagates() -> None:
    provider = _provider(
        {
            "subsonic-response": {
                "status": "failed",
                "error": {"code": 70, "message": "Not supported"},
            }
        }
    )

    with pytest.raises(SubsonicError) as exc_info:
        await provider.get_library_last_modified()

    assert exc_info.value.code == 70


@pytest.mark.asyncio
async def test_update_playlist_forwards_standard_params(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The provider forwards every standard updatePlaylist list unchanged."""
    provider = _provider({})
    captured: dict[str, Any] = {}

    async def fake_update_playlist(playlist_id: str, **kwargs: Any) -> dict[str, Any]:
        captured["playlist_id"] = playlist_id
        captured.update(kwargs)
        return {"subsonic-response": {"status": "ok"}}

    monkeypatch.setattr(provider._api, "update_playlist", fake_update_playlist)

    await provider.update_playlist(
        "pl1",
        name="New",
        comment="c",
        song_ids=["new1", "new2"],
        song_indexes_to_add=[0, 2],
        remove_song_ids=["old1"],
        remove_song_indexes=[3, 1],
    )

    assert captured == {
        "playlist_id": "pl1",
        "name": "New",
        "comment": "c",
        "song_ids": ["new1", "new2"],
        "song_indexes_to_add": [0, 2],
        "remove_song_ids": ["old1"],
        "remove_song_indexes": [3, 1],
    }


@pytest.mark.asyncio
async def test_create_playlist_strips_own_provider_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _provider({})
    captured: dict[str, Any] = {}

    async def fake_create_playlist(name: str, song_ids: list[str]) -> dict[str, Any]:
        captured["name"] = name
        captured["song_ids"] = song_ids
        return {"playlist": {"id": "pl-1", "name": name}}

    monkeypatch.setattr(provider._api, "create_playlist", fake_create_playlist)

    playlist = await provider.create_playlist(
        "New", song_ids=["subsonic_upstream:tr-1", "tr-2", "other:tr-3"]
    )

    assert captured == {"name": "New", "song_ids": ["tr-1", "tr-2", "other:tr-3"]}
    assert playlist.id == "subsonic_upstream:pl-1"


@pytest.mark.asyncio
async def test_update_playlist_strips_prefix_and_derives_remove_indexes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _provider({})
    captured: dict[str, Any] = {}

    async def fake_get_playlist(playlist_id: str) -> dict[str, Any]:
        assert playlist_id == "pl1"
        return {
            "playlist": {
                "id": "pl1",
                "name": "P",
                "entry": [
                    {"id": "tr-1", "title": "One"},
                    {"id": "tr-2", "title": "Two"},
                    {"id": "tr-3", "title": "Three"},
                ],
            }
        }

    async def fake_update_playlist(playlist_id: str, **kwargs: Any) -> dict[str, Any]:
        captured["playlist_id"] = playlist_id
        captured.update(kwargs)
        return {"status": "ok"}

    monkeypatch.setattr(provider._api, "get_playlist", fake_get_playlist)
    monkeypatch.setattr(provider._api, "update_playlist", fake_update_playlist)

    await provider.update_playlist(
        "pl1",
        song_ids=["subsonic_upstream:new1"],
        remove_song_ids=["subsonic_upstream:tr-1", "tr-3"],
    )

    assert captured == {
        "playlist_id": "pl1",
        "name": None,
        "comment": None,
        "song_ids": ["new1"],
        "remove_song_indexes": [2, 0],
    }
