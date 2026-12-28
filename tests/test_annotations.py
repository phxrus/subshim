"""Tests for annotation flags, upstream proxying and getStarred2 merging."""

from __future__ import annotations

import asyncio
from typing import Any, ClassVar
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient

from subshim.core.models import Album, Artist, Quality, StreamHandle, Track
from subshim.core.provider import (
    MusicProvider,
    ProviderFeature,
    ProviderRegistry,
    SearchResult,
    UnsupportedOperation,
)
from subshim.core.storage import AlbumMapping, ArtistMapping, TrackMapping
from subshim.providers.subsonic.provider import SubsonicUpstreamProvider
from subshim.services.library import LibraryService, mapping_to_track
from subshim.storage.sqlite import SQLiteTrackIndex


class LocalFlagsProvider(MusicProvider):
    """Provider without STARRED/RATINGS: annotation writes stay local."""

    id: ClassVar[str] = "mock"
    name: ClassVar[str] = "Mock Local"
    capabilities: ClassVar[frozenset[ProviderFeature]] = frozenset(
        {ProviderFeature.SEARCH, ProviderFeature.GET_TRACK}
    )

    def __init__(self, track: Track | None = None) -> None:
        self.track = track
        self.proxied: list[tuple[str, str]] = []

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        if self.track is not None and self.track.id == f"{self.id}:{track_id}":
            return self.track
        return None

    async def get_album(self, album_id: str) -> Album | None:
        return None

    async def get_artist(self, artist_id: str) -> Artist | None:
        return None

    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        raise NotImplementedError

    async def star(self, track_id: str) -> None:
        self.proxied.append(("star", track_id))

    async def unstar(self, track_id: str) -> None:
        self.proxied.append(("unstar", track_id))

    async def set_rating(self, track_id: str, rating: int) -> None:
        self.proxied.append(("set_rating", track_id))

    async def scrobble(
        self, track_id: str, *, submission: bool = True, time: int | None = None
    ) -> None:
        self.proxied.append(("scrobble", track_id))


def _wire(monkeypatch: pytest.MonkeyPatch, *providers: MusicProvider) -> None:
    import subshim.api.main as main_module

    registry = ProviderRegistry()
    for provider in providers:
        registry.register(provider, default=True)
    monkeypatch.setattr(main_module, "_provider_registry", registry)
    monkeypatch.setattr(main_module, "_library_service", None)


def _json(data: dict[str, Any]) -> httpx.Response:
    return httpx.Response(200, json={"subsonic-response": data})


def _subsonic_provider(handler: Any) -> SubsonicUpstreamProvider:
    provider = SubsonicUpstreamProvider({"url": "http://upstream.example"})
    provider._api._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url="http://upstream.example",
    )
    return provider


def _seed_track(index: SQLiteTrackIndex, external_id: str = "1") -> None:
    mapping = TrackMapping(
        provider="mock",
        external_id=external_id,
        local_path=f"Artist/Album/{external_id}.flac",
        title=f"Local Track {external_id}",
        artist="Local Artist",
        album="Local Album",
        album_id="local-album",
        artist_id="local-artist",
        downloaded_quality="lossless",
        downloaded_at="2026-01-01T00:00:00Z",
    )

    async def seed() -> None:
        await index.upsert(mapping)
        await index.update_flags("mock", external_id, starred=True)

    asyncio.run(seed())


@pytest.mark.parametrize("value", ["", "bogus"])
def test_mapping_to_track_unknown_quality_falls_back(value: str) -> None:
    mapping = TrackMapping(
        provider="mock",
        external_id="1",
        local_path="",
        title="Track",
        artist="Artist",
        downloaded_quality=value,
    )
    track = mapping_to_track(mapping, "mock")
    assert track.downloaded_quality is Quality.UNKNOWN


def test_star_unknown_track_then_song_reads_do_not_500(
    client: TestClient,
    api_storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The old stub row made get_track/getLyricsBySongId raise ValueError -> 500."""
    track = Track(
        id="mock:1",
        provider="mock",
        title="Recovered",
        artist="Local Artist",
    )
    provider = LocalFlagsProvider(track=track)
    _wire(monkeypatch, provider)

    star = client.get("/rest/star?id=mock:1")
    assert star.status_code == 200
    assert asyncio.run(api_storage.get("mock", "1")) is None
    assert asyncio.run(api_storage.count()) == 0

    lyrics_service = AsyncMock()
    lyrics_service.fetch = AsyncMock(return_value=None)
    lyrics_service.aclose = AsyncMock()
    import subshim.api.routes as routes_module

    monkeypatch.setattr(routes_module, "get_lyrics_service", lambda: lyrics_service)

    song = client.get("/rest/getLyricsBySongId?id=mock:1")
    assert song.status_code == 200
    assert song.json()["subsonic-response"]["status"] == "ok"
    lyrics_service.fetch.assert_awaited_once()
    assert lyrics_service.fetch.await_args.args[0].title == "Recovered"


def test_local_provider_without_feature_keeps_flags_local(
    client: TestClient,
    api_storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = LocalFlagsProvider()
    _wire(monkeypatch, provider)
    _seed_track(api_storage, "1")

    assert client.get("/rest/star?id=mock:1").status_code == 200
    assert client.get("/rest/unstar?id=mock:1").status_code == 200
    assert client.get("/rest/setRating?id=mock:1&rating=4").status_code == 200
    assert client.get("/rest/scrobble?id=mock:1").status_code == 200
    assert provider.proxied == []

    record = asyncio.run(api_storage.get("mock", "1"))
    assert record is not None
    assert record.starred is False
    assert record.rating == 4
    assert record.play_count == 1

    album = client.get("/rest/star?albumId=mock:album:album-1&ids=mock:2")
    assert album.status_code == 200
    assert provider.proxied == []
    assert asyncio.run(api_storage.get("mock", "album:album-1")) is None
    assert asyncio.run(api_storage.count()) == 1

    starred = client.get("/rest/getStarred2").json()["subsonic-response"]
    assert [s["id"] for s in starred["starred2"]["song"]] == ["mock:2"]


@pytest.mark.parametrize("endpoint", ["star", "unstar"])
def test_star_without_any_parameter_returns_envelope_error(
    client: TestClient, endpoint: str
) -> None:
    response = client.get(f"/rest/{endpoint}")
    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "failed"
    assert body["error"]["code"] == 10
    assert (
        "At least one of id, albumId or artistId is required"
        in (body["error"]["message"])
    )


def test_subsonic_upstream_proxies_all_annotations(
    client: TestClient,
    api_storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _json({"status": "ok"})

    provider = _subsonic_provider(handler)
    _wire(monkeypatch, provider)

    assert client.get("/rest/star?id=subsonic_upstream:track-1").status_code == 200
    assert client.get("/rest/unstar?id=subsonic_upstream:track-1").status_code == 200
    assert (
        client.get("/rest/setRating?id=subsonic_upstream:track-1&rating=4").status_code
        == 200
    )
    assert (
        client.get(
            "/rest/scrobble?id=subsonic_upstream:track-1"
            "&submission=false&time=1700000000000"
        ).status_code
        == 200
    )
    assert (
        client.get("/rest/star?albumId=subsonic_upstream:album:album-1").status_code
        == 200
    )
    assert (
        client.get("/rest/unstar?albumId=subsonic_upstream:album:album-1").status_code
        == 200
    )
    assert (
        client.get("/rest/star?artistId=subsonic_upstream:artist:artist-1").status_code
        == 200
    )
    assert (
        client.get(
            "/rest/unstar?artistId=subsonic_upstream:artist:artist-1"
        ).status_code
        == 200
    )

    by_endpoint: dict[str, list[httpx.Request]] = {}
    for request in requests:
        endpoint = request.url.path.rsplit("/", 1)[-1]
        by_endpoint.setdefault(endpoint, []).append(request)

    star_params = [r.url.params for r in by_endpoint["star"]]
    assert any(params.get("id") == "track-1" for params in star_params)
    assert any(params.get("albumId") == "album-1" for params in star_params)
    assert any(params.get("artistId") == "artist-1" for params in star_params)
    assert by_endpoint["unstar"][0].url.params.get("id") == "track-1"
    unstar_params = [r.url.params for r in by_endpoint["unstar"]]
    assert any(params.get("albumId") == "album-1" for params in unstar_params)
    assert any(params.get("artistId") == "artist-1" for params in unstar_params)
    rating = by_endpoint["setRating"][0].url.params
    assert rating.get("id") == "track-1"
    assert rating.get("rating") == "4"
    scrobble = by_endpoint["scrobble"][0].url.params
    assert scrobble.get("id") == "track-1"
    assert scrobble.get("submission") == "false"
    assert scrobble.get("time") == "1700000000000"

    # Album/artist stars must not write album or artist ids into tracks/flags.
    assert asyncio.run(api_storage.get("subsonic_upstream", "album:album-1")) is None
    assert asyncio.run(api_storage.count()) == 0
    assert api_storage._conn is not None
    flags = api_storage._conn.execute(
        "SELECT external_id FROM track_flags WHERE provider = 'subsonic_upstream'"
    ).fetchall()
    assert "album:album-1" not in {row["external_id"] for row in flags}
    assert "artist:artist-1" not in {row["external_id"] for row in flags}


def test_get_starred2_merges_upstream_and_lists_artists_albums(
    client: TestClient,
    api_storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        endpoint = request.url.path.rsplit("/", 1)[-1]
        if endpoint == "getStarred2":
            return _json(
                {
                    "status": "ok",
                    "starred2": {
                        "song": [
                            {
                                "id": "up-1",
                                "title": "Upstream Track",
                                "artist": "Upstream Artist",
                                "album": "Upstream Album",
                                "albumId": "alb-1",
                                "artistId": "art-1",
                                "duration": 180,
                                "bitRate": 320,
                            }
                        ],
                        "album": [
                            {
                                "id": "alb-1",
                                "name": "Upstream Album",
                                "artist": "Upstream Artist",
                                "artistId": "art-1",
                                "songCount": 1,
                                "duration": 180,
                            }
                        ],
                        "artist": [
                            {
                                "id": "art-1",
                                "name": "Upstream Artist",
                                "albumCount": 1,
                            }
                        ],
                    },
                }
            )
        return _json({"status": "ok"})

    provider = _subsonic_provider(handler)
    _wire(monkeypatch, provider)
    _seed_track(api_storage, "1")

    upstream_tracks = asyncio.run(provider.get_starred())
    assert [track.id for track in upstream_tracks] == ["subsonic_upstream:up-1"]

    response = client.get("/rest/getStarred2")
    assert response.status_code == 200
    starred2 = response.json()["subsonic-response"]["starred2"]
    assert {song["id"] for song in starred2["song"]} == {
        "subsonic_upstream:up-1",
        "mock:1",
    }
    artists_by_id = {artist["id"]: artist for artist in starred2["artist"]}
    assert set(artists_by_id) == {
        "subsonic_upstream:artist:art-1",
        "mock:artist:local-artist",
    }
    assert artists_by_id["subsonic_upstream:artist:art-1"]["name"] == "Upstream Artist"
    albums_by_id = {album["id"]: album for album in starred2["album"]}
    assert set(albums_by_id) == {
        "subsonic_upstream:album:alb-1",
        "mock:album:local-album",
    }
    assert (
        albums_by_id["subsonic_upstream:album:alb-1"]["artistId"]
        == "subsonic_upstream:artist:art-1"
    )

    legacy = client.get("/rest/getStarred").json()["subsonic-response"]["starred"]
    assert {song["id"] for song in legacy["song"]} == {
        "subsonic_upstream:up-1",
        "mock:1",
    }
    assert legacy["artist"]
    assert legacy["album"]


class _StarredWithoutCollectionsProvider(LocalFlagsProvider):
    """Declares STARRED but cannot star albums/artists or read upstream lists."""

    capabilities = frozenset({ProviderFeature.STARRED})

    async def get_starred(self) -> list[Track]:
        raise RuntimeError("upstream down")


def test_starred_provider_errors_fall_back_and_unsupported_collections_noop(
    client: TestClient,
    api_storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _StarredWithoutCollectionsProvider()
    _wire(monkeypatch, provider)
    _seed_track(api_storage, "1")

    assert client.get("/rest/star?albumId=mock:album:album-1").status_code == 200
    assert client.get("/rest/unstar?albumId=mock:album:album-1").status_code == 200
    assert client.get("/rest/star?artistId=mock:artist:artist-1").status_code == 200
    assert client.get("/rest/unstar?artistId=mock:artist:artist-1").status_code == 200

    starred = client.get("/rest/getStarred2")
    assert starred.status_code == 200
    data = starred.json()["subsonic-response"]["starred2"]
    assert [song["id"] for song in data["song"]] == ["mock:1"]


def test_abc_annotation_defaults_raise_unsupported() -> None:
    provider = LocalFlagsProvider()

    async def exercise() -> list[Any]:
        results: list[Any] = []
        results.append(await MusicProvider.get_starred_all(provider))
        for call in (
            MusicProvider.star_album(provider, "album-1"),
            MusicProvider.unstar_album(provider, "album-1"),
            MusicProvider.star_artist(provider, "artist-1"),
            MusicProvider.unstar_artist(provider, "artist-1"),
            MusicProvider.set_rating(provider, "track-1", 3),
            MusicProvider.scrobble(provider, "track-1"),
        ):
            with pytest.raises(UnsupportedOperation):
                await call
        return results

    (starred,) = asyncio.run(exercise())
    assert isinstance(starred, SearchResult)
    assert starred.tracks == []


@pytest.mark.parametrize(
    ("cover_url", "expected"),
    [
        ("mf-123", "mock:mf-123"),
        ("al-42_abc", "mock:al-42_abc"),
        ("mock:mf-123", "mock:mf-123"),
        ("https://example.test/cover.jpg", "https://example.test/cover.jpg"),
        ("/local/cover.jpg", "/local/cover.jpg"),
        ("", ""),
        (None, None),
    ],
)
def test_mapping_to_track_qualifies_bare_cover(
    cover_url: str | None, expected: str | None
) -> None:
    mapping = TrackMapping(
        provider="mock",
        external_id="1",
        local_path="",
        title="Track",
        artist="Artist",
        cover_url=cover_url,
    )
    assert mapping_to_track(mapping, "mock").cover_url == expected


def test_local_album_and_artist_qualify_bare_cover() -> None:
    album = LibraryService._local_album(
        AlbumMapping(
            provider="subsonic_upstream",
            external_id="a1",
            title="Album",
            cover_url="al-1",
        )
    )
    artist = LibraryService._local_artist(
        ArtistMapping(
            provider="yandex",
            external_id="ar1",
            name="Artist",
            cover_url="ar-1",
        )
    )
    assert album.cover_url == "subsonic_upstream:al-1"
    assert artist.cover_url == "yandex:ar-1"
