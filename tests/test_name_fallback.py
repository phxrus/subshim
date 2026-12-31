"""Tests for the OpenSubsonic required ``name`` field and title fallback."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient

from subshim.api.models import (
    UNKNOWN_NAME,
    AlbumDetail,
    AlbumEntry,
    ChildEntry,
    PlaylistDetail,
    PlaylistEntry,
    album_entry_from_album,
    child_entry_from_track,
    resolved_name,
)
from subshim.core.models import Album, Playlist, Track
from subshim.core.provider import (
    MusicProvider,
    ProviderFeature,
    ProviderRegistry,
    SearchResult,
)


@pytest.mark.parametrize(
    ("name", "title", "entity_id", "expected"),
    [
        ("Provider Name", "Title", "mock:1", "Provider Name"),
        (None, "Title", "mock:1", "Title"),
        ("", "Title", "mock:1", "Title"),
        ("   ", "Title", "mock:1", "Title"),
        (None, "", "mock:1", "mock:1"),
        (None, None, "", UNKNOWN_NAME),
    ],
)
def test_resolved_name_fallback_order(
    name: object, title: object, entity_id: object, expected: str
) -> None:
    assert resolved_name(name, title, entity_id) == expected


def test_child_entry_name_defaults_to_title_and_preserves_provider_name() -> None:
    fallback = ChildEntry(id="mock:1", title="Track Title")
    assert fallback.name == "Track Title"
    assert fallback.model_dump(mode="json", exclude_none=True)["name"] == "Track Title"

    provided = ChildEntry(id="mock:1", title="Track Title", name="Provider Name")
    assert provided.name == "Provider Name"

    no_title = ChildEntry(id="mock:1", title="")
    assert no_title.name == "mock:1"

    empty_all = ChildEntry(id="", title="  ", name=" ")
    assert empty_all.name == UNKNOWN_NAME


def test_album_models_name_falls_back_to_title_then_id() -> None:
    entry = AlbumEntry(
        id="mock:album:1",
        name="",
        title="Album Title",
        artist="Artist",
        artistId="mock:artist:1",
    )
    assert entry.name == "Album Title"

    no_title = AlbumEntry(
        id="mock:album:1",
        name="",
        title="",
        artist="Artist",
        artistId="mock:artist:1",
    )
    assert no_title.name == "mock:album:1"

    detail = AlbumDetail.model_validate(
        {"id": "mock:album:1", "name": "", "title": "Detail Title"}
    )
    assert detail.name == "Detail Title"
    assert AlbumDetail(id="mock:album:1", name="Provided").name == "Provided"

    mapped = album_entry_from_album(
        Album(id="mock:album:al1", provider="mock", title="Album Title")
    )
    assert mapped.name == "Album Title"
    empty_mapped = album_entry_from_album(
        Album(id="mock:album:al2", provider="mock", title="")
    )
    assert empty_mapped.name == "mock:album:al2"


def test_playlist_models_keep_playlist_name_untouched() -> None:
    song = child_entry_from_track(
        Track(
            id="mock:track:1",
            provider="mock",
            title="Playlist Song",
            artist="Artist",
        )
    )
    assert song.name == "Playlist Song"

    detail = PlaylistDetail(
        id="mock:playlist:p1",
        name="HUAWEI VOG-L29",
        owner="owner",
        entry=[song],
    )
    assert detail.name == "HUAWEI VOG-L29"
    assert detail.entry[0].name == "Playlist Song"
    assert detail.model_dump(mode="json", exclude_none=True)["name"] == "HUAWEI VOG-L29"

    entry = PlaylistEntry(id="mock:playlist:p1", name="HUAWEI VOG-L29", owner="owner")
    assert entry.name == "HUAWEI VOG-L29"


def _track() -> Track:
    return Track(
        id="mock:track:1",
        provider="mock",
        title="Provider Title",
        artist="Artist",
        album="Album Title",
        duration_seconds=180,
    )


def _album() -> Album:
    return Album(
        id="mock:album:1",
        provider="mock",
        title="Album Title",
        artist="Artist",
        artist_id="mock:artist:1",
        track_count=1,
        duration_seconds=180,
        tracks=[_track()],
    )


def _playlist() -> Playlist:
    return Playlist(
        id="mock:pl-1",
        provider="mock",
        name="HUAWEI VOG-L29",
        owner="owner",
        entries=[_track()],
    )


@pytest.fixture
def api(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """Wire a mock library and a PLAYLISTS provider into the API routers."""
    import subshim.api.routes as routes_module

    mock_library = MagicMock()
    mock_library.get_track = AsyncMock(return_value=_track())
    mock_library.get_album = AsyncMock(return_value=_album())
    mock_library.search_all = AsyncMock(
        return_value=SearchResult(tracks=[_track()], albums=[_album()])
    )
    mock_library.get_starred = AsyncMock(
        return_value=SearchResult(tracks=[_track()], albums=[_album()])
    )
    monkeypatch.setattr(routes_module, "get_library", lambda: mock_library)

    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"
    provider.capabilities = frozenset({ProviderFeature.PLAYLISTS})
    provider.get_playlists = AsyncMock(return_value=[_playlist()])
    provider.get_playlist = AsyncMock(return_value=_playlist())
    registry = ProviderRegistry()
    registry.register(provider)
    monkeypatch.setattr(routes_module, "get_provider_registry", lambda: registry)
    return client


def test_get_song_name_json_and_xml(api: TestClient) -> None:
    body = api.get("/rest/getSong?id=mock:track:1").json()["subsonic-response"]
    assert body["status"] == "ok"
    assert body["song"]["name"] == "Provider Title"

    root = ET.fromstring(api.get("/rest/getSong?id=mock:track:1&f=xml").content)  # noqa: S314 - server XML
    assert root.findtext("song/name") == "Provider Title"


def test_get_album_song_names_json_and_xml(api: TestClient) -> None:
    body = api.get("/rest/getAlbum?id=mock:album:1").json()["subsonic-response"]
    assert body["album"]["name"] == "Album Title"
    assert body["album"]["song"][0]["name"] == "Provider Title"

    root = ET.fromstring(api.get("/rest/getAlbum?id=mock:album:1&f=xml").content)  # noqa: S314 - server XML
    assert root.findtext("album/name") == "Album Title"
    assert root.findtext("album/song/name") == "Provider Title"


def test_get_playlist_keeps_playlist_name_but_names_entries(api: TestClient) -> None:
    body = api.get("/rest/getPlaylist?id=mock:pl-1").json()["subsonic-response"]
    assert body["playlist"]["name"] == "HUAWEI VOG-L29"
    assert body["playlist"]["entry"][0]["name"] == "Provider Title"

    root = ET.fromstring(api.get("/rest/getPlaylist?id=mock:pl-1&f=xml").content)  # noqa: S314 - server XML
    assert root.findtext("playlist/name") == "HUAWEI VOG-L29"
    assert root.findtext("playlist/entry/name") == "Provider Title"


def test_search3_and_starred_emit_names_json_and_xml(api: TestClient) -> None:
    body = api.get("/rest/search3?query=x").json()["subsonic-response"]
    assert body["searchResult3"]["song"][0]["name"] == "Provider Title"
    assert body["searchResult3"]["album"][0]["name"] == "Album Title"
    root = ET.fromstring(api.get("/rest/search3?query=x&f=xml").content)  # noqa: S314 - server XML
    assert root.findtext("searchResult3/song/name") == "Provider Title"

    body = api.get("/rest/getStarred2").json()["subsonic-response"]
    assert body["starred2"]["song"][0]["name"] == "Provider Title"
    root = ET.fromstring(api.get("/rest/getStarred2?f=xml").content)  # noqa: S314 - server XML
    assert root.findtext("starred2/song/name") == "Provider Title"
