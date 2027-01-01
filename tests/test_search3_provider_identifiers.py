"""Tests for ADR-0036 provider-sourced identifiers in search3 song entries."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from xml.etree import ElementTree as ET

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from smoke.make_fixture import flac_bytes
from test_search_fanout import FakeProvider

from subshim.api.main import get_app
from subshim.api.models import child_entry_from_track
from subshim.core.config import get_settings
from subshim.core.models import Track, TrackMetadata
from subshim.core.provider import ProviderRegistry, SearchResult
from subshim.core.storage import TrackMapping
from subshim.core.tagging import apply_tags
from subshim.providers.local.provider import LocalProvider
from subshim.services.library import LibraryService


@pytest.fixture
def app() -> FastAPI:
    import subshim.api.main as main_module
    from subshim.api.auth import get_current_client

    main_module._provider_registry = None
    main_module._storage = None
    main_module._library_service = None
    main_module._stream_service = None

    app = get_app()
    app.dependency_overrides[get_current_client] = lambda: "testuser"
    return app


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


def _enrichment(fields: dict[str, Any]) -> dict[str, Any]:
    return {
        "enrichment": {
            "version": 1,
            "fields": fields,
            "sources": {"musicbrainz_trackid": {"enricher": "musicbrainz"}},
        }
    }


def _track(**kwargs: Any) -> Track:
    values: dict[str, Any] = {
        "id": "subsonic_upstream:track1",
        "provider": "subsonic_upstream",
        "title": "Test Song",
        "artist": "Test Artist",
        "album": "Test Album",
    }
    values.update(kwargs)
    return Track(**values)


def _mock_search(monkeypatch: pytest.MonkeyPatch, *tracks: Track) -> MagicMock:
    import subshim.api.routes as routes_module

    mock_lib = MagicMock()
    mock_lib.search_all = AsyncMock(
        return_value=SearchResult(tracks=list(tracks), artists=[], albums=[])
    )
    monkeypatch.setattr(routes_module, "get_library", lambda: mock_lib)
    return mock_lib


def _stored_mapping(*, extra: dict[str, Any] | None = None) -> TrackMapping:
    return TrackMapping(
        provider="subsonic_upstream",
        external_id="track1",
        local_path="Artist/Song.flac",
        extra=extra,
    )


def _real_search_library(
    monkeypatch: pytest.MonkeyPatch, *, track: Track, mapping: TrackMapping | None
) -> LibraryService:
    import subshim.api.routes as routes_module

    registry = ProviderRegistry()
    registry.register(
        FakeProvider("subsonic_upstream", tracks=[track]), search_target=True
    )
    storage = MagicMock()
    storage.get = AsyncMock(return_value=mapping)
    library = LibraryService(registry, storage)
    monkeypatch.setattr(routes_module, "get_library", lambda: library)
    return library


def _song_json(client: TestClient, endpoint: str = "search3") -> dict[str, Any]:
    resp = client.get(f"/rest/{endpoint}?query=test")
    assert resp.status_code == 200
    container = {
        "search3": "searchResult3",
        "search2": "searchResult2",
        "search": "searchResult",
    }[endpoint]
    songs: list[dict[str, Any]] = resp.json()["subsonic-response"][container]["song"]
    assert len(songs) == 1
    return songs[0]


def _song_xml(client: TestClient, endpoint: str = "search3") -> ET.Element:
    resp = client.get(f"/rest/{endpoint}?query=test&f=xml")
    assert resp.status_code == 200
    root = ET.fromstring(resp.text)  # noqa: S314 - server-generated XML
    songs = root.findall(".//song")
    assert len(songs) == 1
    return songs[0]


def _xml_field(song: ET.Element, name: str) -> str | None:
    element = song.find(name)
    return None if element is None else element.text


def test_search3_emits_provider_identifiers_with_enrichment_off(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_search(
        monkeypatch,
        _track(isrc=" USRC12345678 ", musicbrainz_trackid=" mb-track-1 "),
    )

    song = _song_json(client)
    assert song["isrc"] == "USRC12345678"
    assert song["musicBrainzId"] == "mb-track-1"
    assert "genres" not in song

    xml_song = _song_xml(client)
    assert _xml_field(xml_song, "isrc") == "USRC12345678"
    assert _xml_field(xml_song, "musicBrainzId") == "mb-track-1"
    assert _xml_field(xml_song, "genres") is None


@pytest.mark.parametrize(
    ("isrc", "musicbrainz_trackid"),
    [
        (None, None),
        ("", ""),
        ("   ", "\t\n"),
        ("USRC12345678", "   "),
        ("", "mb-track-1"),
    ],
)
def test_search3_omits_absent_empty_and_whitespace_identifiers(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    isrc: str | None,
    musicbrainz_trackid: str | None,
) -> None:
    _mock_search(
        monkeypatch,
        _track(isrc=isrc, musicbrainz_trackid=musicbrainz_trackid),
    )

    song = _song_json(client)
    xml_song = _song_xml(client)
    expected_isrc = isrc.strip() if isinstance(isrc, str) else ""
    expected_mbid = (
        musicbrainz_trackid.strip() if isinstance(musicbrainz_trackid, str) else ""
    )
    assert song.get("isrc") == (expected_isrc or None)
    assert song.get("musicBrainzId") == (expected_mbid or None)
    assert _xml_field(xml_song, "isrc") == (expected_isrc or None)
    assert _xml_field(xml_song, "musicBrainzId") == (expected_mbid or None)
    if not expected_isrc:
        assert "isrc" not in song
        assert _xml_field(xml_song, "isrc") is None
    if not expected_mbid:
        assert "musicBrainzId" not in song
        assert _xml_field(xml_song, "musicBrainzId") is None


def test_search3_switch_false_suppresses_provider_only_emission(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_search(
        monkeypatch,
        _track(isrc="PROVIDERISRC", musicbrainz_trackid="provider-track"),
    )
    monkeypatch.setattr(get_settings().subsonic, "expose_provider_identifiers", False)

    song = _song_json(client)
    assert "isrc" not in song
    assert "musicBrainzId" not in song
    xml_song = _song_xml(client)
    assert _xml_field(xml_song, "isrc") is None
    assert _xml_field(xml_song, "musicBrainzId") is None


def test_search3_provider_value_wins_over_enrichment(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_search(
        monkeypatch,
        _track(
            isrc="PROVIDERISRC",
            musicbrainz_trackid="provider-track",
            extra=_enrichment(
                {
                    "isrc": "ENRICHEDISRC",
                    "musicbrainz_trackid": "enriched-track",
                    "artist_genres": ["Rock"],
                }
            ),
        ),
    )

    song = _song_json(client)
    assert song["isrc"] == "PROVIDERISRC"
    assert song["musicBrainzId"] == "provider-track"
    assert song["genres"] == ["Rock"]


def test_search3_enrichment_only_and_genres_gate_unchanged(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_search(
        monkeypatch,
        _track(
            extra=_enrichment(
                {
                    "isrc": "ENRICHEDISRC",
                    "musicbrainz_trackid": "enriched-track",
                    "artist_genres": ["Rock", "Alternative"],
                }
            )
        ),
    )

    song = _song_json(client)
    assert song["isrc"] == "ENRICHEDISRC"
    assert song["musicBrainzId"] == "enriched-track"
    assert song["genres"] == ["Rock", "Alternative"]

    monkeypatch.setattr(get_settings().subsonic, "expose_provider_identifiers", False)
    song = _song_json(client)
    assert song["isrc"] == "ENRICHEDISRC"
    assert song["musicBrainzId"] == "enriched-track"
    assert song["genres"] == ["Rock", "Alternative"]


def test_search3_merges_persisted_stored_enrichment_end_to_end(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    enrichment = _enrichment(
        {
            "isrc": "ENRICHEDISRC",
            "musicbrainz_trackid": "enriched-track",
            "artist_genres": ["Rock"],
        }
    )
    _real_search_library(
        monkeypatch,
        track=_track(extra={"provider_flag": "keep"}),
        mapping=_stored_mapping(extra=enrichment),
    )

    song = _song_json(client)
    assert song["isrc"] == "ENRICHEDISRC"
    assert song["musicBrainzId"] == "enriched-track"
    assert song["genres"] == ["Rock"]

    xml_song = _song_xml(client)
    assert _xml_field(xml_song, "isrc") == "ENRICHEDISRC"
    assert _xml_field(xml_song, "musicBrainzId") == "enriched-track"


def test_search_all_persisted_enrichment_preserves_unrelated_extra_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    enrichment = _enrichment({"isrc": "ENRICHEDISRC"})
    library = _real_search_library(
        monkeypatch,
        track=_track(extra={"provider_flag": "keep"}),
        mapping=_stored_mapping(
            extra={**enrichment, "unrelated_mapping_key": "ignore"}
        ),
    )

    merged = asyncio.run(library.search_all("test"))
    assert len(merged.tracks) == 1
    extra = merged.tracks[0].extra
    assert extra["provider_flag"] == "keep"
    assert extra["enrichment"] == enrichment["enrichment"]
    assert "unrelated_mapping_key" not in extra


def test_search3_persisted_enrichment_provider_value_wins(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _real_search_library(
        monkeypatch,
        track=_track(isrc="PROVIDERISRC", musicbrainz_trackid="provider-track"),
        mapping=_stored_mapping(
            extra=_enrichment(
                {"isrc": "ENRICHEDISRC", "musicbrainz_trackid": "enriched-track"}
            )
        ),
    )

    song = _song_json(client)
    assert song["isrc"] == "PROVIDERISRC"
    assert song["musicBrainzId"] == "provider-track"


@pytest.mark.parametrize(
    "extra",
    [
        {"enrichment": {"version": 2, "fields": {"isrc": "BAD"}, "sources": {}}},
        {"enrichment": {"version": 1, "fields": [], "sources": {}}},
        {"enrichment": {"version": 1, "fields": {}, "sources": {"isrc": []}}},
        _enrichment({"isrc": "   ", "musicbrainz_trackid": ""}),
        _enrichment({}),
    ],
)
def test_search3_omits_invalid_or_empty_persisted_enrichment(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, extra: dict[str, Any]
) -> None:
    _real_search_library(
        monkeypatch,
        track=_track(),
        mapping=_stored_mapping(extra=extra),
    )

    song = _song_json(client)
    assert "isrc" not in song
    assert "musicBrainzId" not in song
    assert "genres" not in song
    xml_song = _song_xml(client)
    assert _xml_field(xml_song, "isrc") is None
    assert _xml_field(xml_song, "musicBrainzId") is None


@pytest.mark.parametrize(
    "mapping",
    [
        None,
        _stored_mapping(extra=None),
        _stored_mapping(extra={"unrelated_mapping_key": "ignore"}),
    ],
)
def test_search3_without_stored_mapping_or_enrichment_unchanged(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    mapping: TrackMapping | None,
) -> None:
    _real_search_library(
        monkeypatch,
        track=_track(isrc="PROVIDERISRC", musicbrainz_trackid="provider-track"),
        mapping=mapping,
    )

    song = _song_json(client)
    assert song["isrc"] == "PROVIDERISRC"
    assert song["musicBrainzId"] == "provider-track"
    assert "genres" not in song


def test_search3_explicit_provider_genres_gate_unchanged(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_search(monkeypatch, _track(artist_genres=["Provider Genre"]))

    song = _song_json(client)
    assert "genres" not in song


@pytest.mark.parametrize("endpoint", ["search2", "search"])
def test_other_search_endpoints_omit_provider_identifiers(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    endpoint: str,
) -> None:
    _mock_search(
        monkeypatch,
        _track(isrc="PROVIDERISRC", musicbrainz_trackid="provider-track"),
    )

    song = _song_json(client, endpoint)
    assert "isrc" not in song
    assert "musicBrainzId" not in song
    xml_song = _song_xml(client, endpoint)
    assert _xml_field(xml_song, "isrc") is None
    assert _xml_field(xml_song, "musicBrainzId") is None


def test_get_song_omits_provider_identifiers(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subshim.api.routes as routes_module

    mock_lib = MagicMock()
    mock_lib.get_track = AsyncMock(
        return_value=_track(isrc="PROVIDERISRC", musicbrainz_trackid="provider-track")
    )
    monkeypatch.setattr(routes_module, "get_library", lambda: mock_lib)

    resp = client.get("/rest/getSong?id=subsonic_upstream:track1")
    assert resp.status_code == 200
    song = resp.json()["subsonic-response"]["song"]
    assert "isrc" not in song
    assert "musicBrainzId" not in song


def test_shared_builder_keeps_provider_identifiers_gated() -> None:
    track = _track(isrc=" USRC12345678 ", musicbrainz_trackid=" mb-track-1 ")

    entry = child_entry_from_track(track)
    payload = entry.model_dump(mode="json", by_alias=True, exclude_none=True)
    assert "isrc" not in payload
    assert "musicBrainzId" not in payload

    exposed = child_entry_from_track(track, expose_provider_identifiers=True)
    assert exposed.isrc == "USRC12345678"
    assert exposed.musicBrainzId == "mb-track-1"


def test_local_tag_identifiers_flow_to_search3_when_enabled(
    tmp_path: Path,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "Artist" / "Album" / "track.flac"
    path.parent.mkdir(parents=True)
    path.write_bytes(flac_bytes())
    apply_tags(
        path,
        TrackMetadata(
            title="Local Song",
            artist="Local Artist",
            album="Local Album",
            isrc="USRC12345678",
            musicbrainz_trackid="mb-local-1",
            extra=_enrichment(
                {"isrc": "USRC12345678", "musicbrainz_trackid": "mb-local-1"}
            ),
        ),
        embed_cover=False,
    )
    provider = LocalProvider({"url": str(tmp_path)})
    track = provider._parse_track(path, tmp_path)
    assert track is not None
    _mock_search(monkeypatch, track)

    monkeypatch.setattr(get_settings().subsonic, "expose_provider_identifiers", True)
    song = _song_json(client)
    assert song["isrc"] == "USRC12345678"
    assert song["musicBrainzId"] == "mb-local-1"

    monkeypatch.setattr(get_settings().subsonic, "expose_provider_identifiers", False)
    song = _song_json(client)
    assert "isrc" not in song
    assert "musicBrainzId" not in song
