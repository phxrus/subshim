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
    assert album.cover_url == "al-1"
    assert album.track_count == 5
    assert album.duration_seconds == 2571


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
    assert artist.cover_url == "ar-1"
    assert len(result.albums) == 1
    album = result.albums[0]
    assert isinstance(album, Album)
    assert album.id == "subsonic_upstream:al-1"
    assert album.title == "Blue Train"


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
