"""Тесты YandexProvider (MockTransport через YandexAPI client)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from subshim.providers.yandex.provider import YandexProvider

RAW_TRACKS = [
    {
        "id": "1",
        "title": "Track One",
        "artists": [{"id": "a1", "name": "Artist One"}],
        "albums": [
            {
                "id": "al1",
                "title": "Album One",
                "year": 2020,
                "genre": "Rock",
                "coverUri": "av/10994716/63a11b2a.a.2798514-0",
            }
        ],
        "durationMs": 240000,
        "trackPosition": 1,
        "explicit": False,
    },
    {
        "id": "2",
        "title": "Track Two",
        "artists": [{"id": "a2", "name": "Artist Two"}],
        "albums": [],
        "durationMs": 180000,
        "trackPosition": 2,
        "explicit": True,
        "unavailable": True,
    },
    {
        "id": "3",
        "title": "Track Three",
        "artists": [{"id": "a1", "name": "Artist One"}],
        "albums": [
            {
                "id": "al1",
                "title": "Album One",
                "year": 2020,
                "genre": "Rock",
                "coverUri": "av/10994716/63a11b2a.a.2798514-0",
            }
        ],
        "durationMs": 200000,
        "trackPosition": 3,
        "explicit": False,
    },
]


def _make_transport(
    json_response: dict[str, Any], status: int = 200
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json=json_response, request=request)

    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_search_filters_unavailable() -> None:
    transport = _make_transport({"result": {"tracks": {"items": RAW_TRACKS}}})
    client = httpx.AsyncClient(transport=transport)
    provider = YandexProvider(
        {"token": "t", "extra": {"include_unavailable": False}},
        api_client=client,
    )
    provider._api = __import__(
        "subshim.providers.yandex.api", fromlist=["YandexAPI"]
    ).YandexAPI("t", client=client)

    try:
        tracks = await provider.search("Queen", limit=20)
    finally:
        await provider.close()

    assert len(tracks) == 2
    assert tracks[0].id == "yandex:1"
    assert tracks[1].id == "yandex:3"
    assert tracks[1].title == "Track Three"
    assert tracks[1].artist == "Artist One"
    assert tracks[1].album == "Album One"
    assert tracks[1].cover_url == "yandex:cover:av/10994716/63a11b2a.a.2798514-0"
    assert tracks[1].explicit is False
    assert tracks[0].title == "Track One"
    assert tracks[0].artist == "Artist One"
    assert tracks[0].album == "Album One"
    assert tracks[0].duration_seconds == 240
    assert tracks[0].track_number == 1
    assert tracks[0].cover_url == "yandex:cover:av/10994716/63a11b2a.a.2798514-0"
    assert tracks[0].explicit is False


@pytest.mark.asyncio
async def test_search_include_unavailable_returns_all() -> None:
    transport = _make_transport({"result": {"tracks": {"items": RAW_TRACKS}}})
    client = httpx.AsyncClient(transport=transport)
    provider = YandexProvider(
        {"token": "t", "extra": {"include_unavailable": True}}, api_client=client
    )
    provider._api = __import__(
        "subshim.providers.yandex.api", fromlist=["YandexAPI"]
    ).YandexAPI("t", client=client)

    try:
        tracks = await provider.search("Queen", limit=20)
    finally:
        await provider.close()

    assert len(tracks) == 3


@pytest.mark.asyncio
async def test_search_all_unique_artists_albums() -> None:
    transport = _make_transport({"result": {"tracks": {"items": RAW_TRACKS[:2]}}})
    client = httpx.AsyncClient(transport=transport)
    provider = YandexProvider(
        {"token": "t", "extra": {"include_unavailable": False}}, api_client=client
    )
    provider._api = __import__(
        "subshim.providers.yandex.api", fromlist=["YandexAPI"]
    ).YandexAPI("t", client=client)

    try:
        result = await provider.search_all(
            "Queen", limit=20, artist_count=10, album_count=10
        )
    finally:
        await provider.close()

    track_ids = {t.id for t in result.tracks}
    assert track_ids == {"yandex:1"}  # track 2 unavailable filtered
    artist_names = {a.name for a in result.artists}
    assert artist_names == {"Artist One"}
    album_ids = {a.id for a in result.albums}
    assert album_ids == {"yandex:al1"}
    assert len(result.tracks) == 1


@pytest.mark.asyncio
async def test_get_track_none_on_empty() -> None:
    transport = _make_transport({"result": []})
    client = httpx.AsyncClient(transport=transport)
    provider = YandexProvider({"token": "t"}, api_client=client)
    provider._api = __import__(
        "subshim.providers.yandex.api", fromlist=["YandexAPI"]
    ).YandexAPI("t", client=client)

    try:
        track = await provider.get_track("1")
    finally:
        await provider.close()

    assert track is None


@pytest.mark.asyncio
async def test_get_track_returns_track() -> None:
    transport = _make_transport({"result": [RAW_TRACKS[0]]})
    client = httpx.AsyncClient(transport=transport)
    provider = YandexProvider({"token": "t"}, api_client=client)
    provider._api = __import__(
        "subshim.providers.yandex.api", fromlist=["YandexAPI"]
    ).YandexAPI("t", client=client)

    try:
        track = await provider.get_track("1")
    finally:
        await provider.close()

    assert track is not None
    assert track.id == "yandex:1"
    assert track.title == "Track One"


@pytest.mark.asyncio
async def test_open_stream() -> None:
    dl_response = httpx.Response(200, content=b"data", headers={"content-length": "4"})

    def handler(request: httpx.Request) -> httpx.Response:
        if "/download-info" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "result": [
                        {
                            "codec": "mp3",
                            "bitrateInKbps": 320,
                            "directLink": "https://cdn.example/f.mp3",
                        }
                    ]
                },
                request=request,
            )
        return dl_response

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = YandexProvider({"token": "t"}, api_client=client)
    provider._api = __import__(
        "subshim.providers.yandex.api", fromlist=["YandexAPI"]
    ).YandexAPI("t", client=client)

    try:
        handle = await provider.open_stream("yandex:1", quality=None)
    finally:
        await provider.close()

    chunks = []
    async for chunk in handle:
        chunks.append(chunk)
    data = b"".join(chunks)
    assert data == b"data"
    assert handle.content_type == "audio/mpeg"
    assert handle.content_length == 4


@pytest.mark.asyncio
async def test_open_stream_no_download_info_raises() -> None:
    transport = _make_transport({"result": []})
    client = httpx.AsyncClient(transport=transport)
    provider = YandexProvider({"token": "t"}, api_client=client)
    provider._api = __import__(
        "subshim.providers.yandex.api", fromlist=["YandexAPI"]
    ).YandexAPI("t", client=client)

    try:
        with pytest.raises(ValueError):
            await provider.open_stream("yandex:1")
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_get_cover() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"cover-bytes", request=request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = YandexProvider({"token": "t"}, api_client=client)
    provider._api = __import__(
        "subshim.providers.yandex.api", fromlist=["YandexAPI"]
    ).YandexAPI("t", client=client)

    try:
        data = await provider.get_cover("av/10994716/63a11b2a.a.2798514-0")
    finally:
        await provider.close()

    assert data == b"cover-bytes"


@pytest.mark.asyncio
async def test_get_album_none() -> None:
    provider = YandexProvider({"token": "t"})
    try:
        assert await provider.get_album("yandex:al1") is None
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_get_artist_none() -> None:
    provider = YandexProvider({"token": "t"})
    try:
        assert await provider.get_artist("yandex:a1") is None
    finally:
        await provider.close()


def _artist_tracks(
    names: list[str], *, unavailable: set[int] | None = None
) -> list[dict[str, Any]]:
    skip = unavailable or set()
    return [
        {
            "id": str(i + 1),
            "title": f"Track {i + 1}",
            "artists": [{"id": f"a{i + 1}", "name": name}],
            "albums": [],
            "unavailable": i in skip,
        }
        for i, name in enumerate(names)
    ]


def _make_artists_provider(
    raw_tracks: list[dict[str, Any]], *, include_unavailable: bool
) -> YandexProvider:
    transport = _make_transport({"result": {"tracks": {"items": raw_tracks}}})
    client = httpx.AsyncClient(transport=transport)
    provider = YandexProvider(
        {"token": "t", "extra": {"include_unavailable": include_unavailable}},
        api_client=client,
    )
    provider._api = __import__(
        "subshim.providers.yandex.api", fromlist=["YandexAPI"]
    ).YandexAPI("t", client=client)
    return provider


@pytest.mark.asyncio
async def test_get_all_artists_unique_in_order() -> None:
    names = [f"Artist {i:02d}" for i in range(1, 21)]
    names += ["Artist 05", "artist 10", "  Artist 12  "]
    provider = _make_artists_provider(_artist_tracks(names), include_unavailable=False)

    try:
        artists = await provider.get_all_artists()
    finally:
        await provider.close()

    assert [a.name for a in artists] == [f"Artist {i:02d}" for i in range(1, 21)]
    assert all(a.provider == "yandex" for a in artists)
    assert artists[0].id == "yandex:Artist 01"


@pytest.mark.asyncio
async def test_get_all_artists_skips_unavailable() -> None:
    names = ["Artist One", "Artist Two", "Artist Three"]
    provider = _make_artists_provider(
        _artist_tracks(names, unavailable={1}), include_unavailable=False
    )

    try:
        artists = await provider.get_all_artists()
    finally:
        await provider.close()

    assert [a.name for a in artists] == ["Artist One", "Artist Three"]


@pytest.mark.asyncio
async def test_get_all_artists_includes_unavailable() -> None:
    names = ["Artist One", "Artist Two", "Artist Three"]
    provider = _make_artists_provider(
        _artist_tracks(names, unavailable={1}), include_unavailable=True
    )

    try:
        artists = await provider.get_all_artists()
    finally:
        await provider.close()

    assert [a.name for a in artists] == names
