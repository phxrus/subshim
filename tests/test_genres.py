"""Tests for getGenres and getAlbumList2 type=byGenre."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from subshim.core.models import Album
from subshim.core.provider import MusicProvider, ProviderRegistry
from subshim.services.library import (
    GENRE_ALBUM_LIST_SIZE,
    GenreSummary,
    LibraryService,
    aggregate_genres,
)


def _album(
    album_id: str,
    title: str,
    genre: str | None,
    *,
    track_count: int = 1,
) -> Album:
    return Album(
        id=f"mock:{album_id}",
        provider="mock",
        title=title,
        artist="Test Artist",
        genre=genre,
        track_count=track_count,
    )


def test_aggregate_genres_counts_sort_and_skips_missing() -> None:
    albums = [
        _album("a1", "Album 1", "Rock", track_count=3),
        _album("a2", "Album 2", "rock", track_count=2),
        _album("a3", "Album 3", "Jazz", track_count=1),
        _album("a4", "Album 4", "BLUES", track_count=4),
        _album("a5", "Album 5", None, track_count=9),
        _album("a6", "Album 6", "  ", track_count=9),
    ]

    assert aggregate_genres(albums) == [
        GenreSummary(value="Rock", song_count=5, album_count=2),
        GenreSummary(value="BLUES", song_count=4, album_count=1),
        GenreSummary(value="Jazz", song_count=1, album_count=1),
    ]


def test_aggregate_genres_tie_break_is_casefolded_value() -> None:
    albums = [
        _album("a1", "Album 1", "beta"),
        _album("a2", "Album 2", "Alpha"),
    ]

    assert [summary.value for summary in aggregate_genres(albums)] == [
        "Alpha",
        "beta",
    ]


def _patched_library(
    monkeypatch: pytest.MonkeyPatch,
    albums: list[Album],
) -> AsyncMock:
    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"
    get_album_list = AsyncMock(return_value=albums)
    provider.get_album_list = get_album_list
    registry = ProviderRegistry()
    registry.register(provider)
    library = LibraryService(registry, MagicMock())
    import subshim.api.routes as routes_module

    monkeypatch.setattr(routes_module, "get_library", lambda: library)
    return get_album_list


def test_get_genres_endpoint_json_and_xml(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    albums = [
        _album("a1", "Album 1", "Rock", track_count=3),
        _album("a2", "Album 2", "rock", track_count=2),
        _album("a3", "Album 3", "Jazz", track_count=1),
    ]
    provider_call = _patched_library(monkeypatch, albums)

    response = client.get("/rest/getGenres.view")
    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert body["genres"]["genre"] == [
        {"value": "Rock", "songCount": 5, "albumCount": 2},
        {"value": "Jazz", "songCount": 1, "albumCount": 1},
    ]
    provider_call.assert_awaited_once_with(
        "alphabeticalByName", size=GENRE_ALBUM_LIST_SIZE, offset=0
    )

    xml_response = client.get("/rest/getGenres?f=xml")
    assert xml_response.status_code == 200
    assert "<subsonic-response" in xml_response.text
    assert "<value>Rock</value>" in xml_response.text
    assert "<songCount>5</songCount>" in xml_response.text
    assert "<albumCount>2</albumCount>" in xml_response.text
    assert "<value>Jazz</value>" in xml_response.text


def test_get_genres_empty_envelope_http_200(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patched_library(monkeypatch, [])

    response = client.get("/rest/getGenres")

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert body["genres"]["genre"] == []


def test_album_list2_bygenre_filters_case_insensitively(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    albums = [
        _album("a1", "Alpha", "Rock", track_count=3),
        _album("a2", "Beta", "rock", track_count=2),
        _album("a3", "Gamma", "Jazz", track_count=1),
        _album("a4", "No Genre", None),
    ]
    provider_call = _patched_library(monkeypatch, albums)

    response = client.get(
        "/rest/getAlbumList2", params={"type": "byGenre", "genre": "ROCK"}
    )

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert [a["name"] for a in body["albumList2"]["album"]] == ["Alpha", "Beta"]
    provider_call.assert_awaited_once_with(
        "alphabeticalByName", size=GENRE_ALBUM_LIST_SIZE, offset=0
    )


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"size": 1, "offset": 1}, ["Beta"]),
        ({"size": 0}, []),
        ({"offset": 99}, []),
        ({"genre": "unknown"}, []),
        ({}, []),
    ],
)
def test_album_list2_bygenre_slicing_and_missing_genre(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    params: dict[str, str | int],
    expected: list[str],
) -> None:
    albums = [
        _album("a1", "Alpha", "Rock"),
        _album("a2", "Beta", "rock"),
        _album("a3", "Gamma", "Jazz"),
    ]
    _patched_library(monkeypatch, albums)
    query: dict[str, str | int] = {"type": "byGenre", **params}
    if params != {}:
        query.setdefault("genre", "rock")

    response = client.get("/rest/getAlbumList2", params=query)

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert [a["name"] for a in body["albumList2"]["album"]] == expected


def test_album_list2_bygenre_missing_genre_skips_provider(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider_call = _patched_library(monkeypatch, [_album("a1", "Alpha", "Rock")])

    response = client.get("/rest/getAlbumList2", params={"type": "byGenre"})

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert body["albumList2"]["album"] == []
    provider_call.assert_not_awaited()
