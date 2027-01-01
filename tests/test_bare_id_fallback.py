"""Bare upstream ID fallback for getSong, getCoverArt and scrobble (item 333)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, ClassVar
from unittest.mock import AsyncMock, MagicMock
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient

import subshim.services.stream as stream_module
from subshim.core.config import get_settings
from subshim.core.models import Album, Artist, Quality, StreamHandle, Track
from subshim.core.provider import (
    MusicProvider,
    ProviderFeature,
    ProviderRegistry,
)
from subshim.services.id_resolution import UnknownProviderError, resolve_provider_id
from subshim.services.library import LibraryService
from subshim.services.stream import StreamService
from subshim.storage.sqlite import SQLiteTrackIndex

PNG_A = b"\x89PNG\r\n\x1a\n" + b"\x01" * 16
PNG_B = b"\x89PNG\r\n\x1a\n" + b"\x02" * 16


class _FakeUpstreamError(Exception):
    """Provider error shaped like a Yandex HTTP 400 failure."""

    def __init__(self, message: str = "Bad Request", code: int = 400) -> None:
        self.message = message
        self.code = code
        super().__init__(message)


class _FakeProvider(MusicProvider):
    id: ClassVar[str] = "fake"
    name: ClassVar[str] = "Fake"
    capabilities: ClassVar[frozenset[ProviderFeature]] = frozenset(
        {
            ProviderFeature.SEARCH,
            ProviderFeature.GET_TRACK,
            ProviderFeature.GET_ALBUM,
            ProviderFeature.GET_ARTIST,
            ProviderFeature.COVER_ART,
            ProviderFeature.RATINGS,
        }
    )

    def __init__(self) -> None:
        self.tracks: dict[str, Track] = {}
        self.albums: dict[str, Album] = {}
        self.artists: dict[str, Artist] = {}
        self.covers: dict[str, bytes] = {}
        self.track_errors: dict[str, Exception] = {}
        self.album_errors: dict[str, Exception] = {}
        self.artist_errors: dict[str, Exception] = {}
        self.cover_errors: dict[str, Exception] = {}
        self.get_track_calls: list[str] = []
        self.get_album_calls: list[str] = []
        self.get_artist_calls: list[str] = []
        self.get_cover_calls: list[str] = []
        self.scrobble_calls: list[tuple[str, bool, int | None]] = []

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        self.get_track_calls.append(track_id)
        if track_id in self.track_errors:
            raise self.track_errors[track_id]
        return self.tracks.get(track_id)

    async def get_album(self, album_id: str) -> Album | None:
        self.get_album_calls.append(album_id)
        if album_id in self.album_errors:
            raise self.album_errors[album_id]
        return self.albums.get(album_id)

    async def get_artist(self, artist_id: str) -> Artist | None:
        self.get_artist_calls.append(artist_id)
        if artist_id in self.artist_errors:
            raise self.artist_errors[artist_id]
        return self.artists.get(artist_id)

    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        raise NotImplementedError

    async def get_cover(self, cover_id: str) -> bytes | None:
        self.get_cover_calls.append(cover_id)
        if cover_id in self.cover_errors:
            raise self.cover_errors[cover_id]
        return self.covers.get(cover_id)

    async def scrobble(
        self, track_id: str, *, submission: bool = True, time: int | None = None
    ) -> None:
        self.scrobble_calls.append((track_id, submission, time))


def _make_provider(provider_id: str) -> _FakeProvider:
    cls = type(
        f"FakeProvider_{provider_id}",
        (_FakeProvider,),
        {"id": provider_id, "name": provider_id},
    )
    provider: _FakeProvider = cls()
    return provider


def _track(provider_id: str, external_id: str) -> Track:
    return Track(
        id=f"{provider_id}:{external_id}",
        provider=provider_id,
        title=f"Track {external_id}",
        artist="Test Artist",
        album="Test Album",
        duration_seconds=180,
    )


def _wire_api(
    monkeypatch: pytest.MonkeyPatch,
    storage: SQLiteTrackIndex,
    *registrations: tuple[_FakeProvider, bool],
) -> ProviderRegistry:
    registry = ProviderRegistry()
    for provider, is_default in registrations:
        registry.register(provider, default=is_default)
    import subshim.api.main as main_module

    monkeypatch.setattr(main_module, "_provider_registry", registry)
    monkeypatch.setattr(main_module, "_storage", storage)
    monkeypatch.setattr(main_module, "_library_service", None)
    monkeypatch.setattr(main_module, "_stream_service", None)
    monkeypatch.setattr(get_settings().storage, "cover_cache_dir", "")
    return registry


def _error(response: Any, response_format: str) -> tuple[int, str]:
    if response_format == "json":
        body = response.json()["subsonic-response"]
        assert body["status"] == "failed"
        return body["error"]["code"], body["error"]["message"]
    root = ET.fromstring(response.content)  # noqa: S314 - server-generated XML
    assert root.findtext("status") == "failed"
    code = int(root.findtext("error/code") or "0")
    return code, root.findtext("error/message") or ""


def _song_id(response: Any, response_format: str) -> str:
    if response_format == "json":
        body = response.json()["subsonic-response"]
        assert body["status"] == "ok"
        return str(body["song"]["id"])
    root = ET.fromstring(response.content)  # noqa: S314 - server-generated XML
    assert root.findtext("status") == "ok"
    song = root.find("song")
    assert song is not None
    return song.findtext("id") or ""


def _assert_ok(response: Any, response_format: str) -> None:
    if response_format == "json":
        assert response.json()["subsonic-response"]["status"] == "ok"
    else:
        root = ET.fromstring(response.content)  # noqa: S314 - server-generated XML
        assert root.findtext("status") == "ok"


def _flag_row(storage: SQLiteTrackIndex, provider_id: str, external_id: str) -> Any:
    conn = storage._conn
    assert conn is not None
    return conn.execute(
        "SELECT play_count FROM track_flags WHERE provider = ? AND external_id = ?",
        (provider_id, external_id),
    ).fetchone()


@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_get_song_bare_id_falls_back_to_owner(
    client: TestClient,
    api_storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
    response_format: str,
) -> None:
    alpha = _make_provider("alpha")
    beta = _make_provider("beta")
    bare_id = "7CtA4xTTmKHiUZnfM18W5W"
    alpha.track_errors[bare_id] = _FakeUpstreamError()
    beta.tracks[bare_id] = _track("beta", bare_id)
    _wire_api(monkeypatch, api_storage, (alpha, True), (beta, False))

    response = client.get("/rest/getSong", params={"id": bare_id, "f": response_format})

    assert response.status_code == 200
    assert _song_id(response, response_format) == f"beta:{bare_id}"
    assert alpha.get_track_calls == [bare_id]
    assert beta.get_track_calls == [bare_id]


@pytest.mark.parametrize("bare_id", ["tr-raw", "song:tr-raw", "track:tr-raw"])
def test_get_song_bare_kind_prefixed_id_falls_back_with_raw_external_id(
    client: TestClient,
    api_storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
    bare_id: str,
) -> None:
    alpha = _make_provider("alpha")
    beta = _make_provider("beta")
    beta.tracks["tr-raw"] = _track("beta", "tr-raw")
    _wire_api(monkeypatch, api_storage, (alpha, True), (beta, False))

    response = client.get("/rest/getSong", params={"id": bare_id})

    assert response.status_code == 200
    assert _song_id(response, "json") == "beta:tr-raw"
    assert beta.get_track_calls == ["tr-raw"]


@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_get_song_unknown_bare_id_returns_song_not_found(
    client: TestClient,
    api_storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
    response_format: str,
) -> None:
    alpha = _make_provider("alpha")
    beta = _make_provider("beta")
    _wire_api(monkeypatch, api_storage, (alpha, True), (beta, False))

    response = client.get(
        "/rest/getSong", params={"id": "missing-bare", "f": response_format}
    )

    assert response.status_code == 200
    assert _error(response, response_format) == (70, "Song not found")
    assert alpha.get_track_calls == ["missing-bare"]
    assert beta.get_track_calls == ["missing-bare"]


def test_get_song_prefixed_id_does_not_fall_back(
    client: TestClient,
    api_storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alpha = _make_provider("alpha")
    beta = _make_provider("beta")
    beta.tracks["tr-1"] = _track("beta", "tr-1")
    _wire_api(monkeypatch, api_storage, (alpha, True), (beta, False))

    response = client.get("/rest/getSong", params={"id": "alpha:tr-1"})

    assert response.status_code == 200
    assert _error(response, "json") == (70, "Song not found")
    assert alpha.get_track_calls == ["tr-1"]
    assert beta.get_track_calls == []


@pytest.mark.parametrize(
    ("requested_id", "expected_provider", "expected_external"),
    [
        ("song:yandex:2192795", "yandex", "2192795"),
        ("song:zvuk:72672806", "zvuk", "72672806"),
        ("song:kion:track-7", "kion", "track-7"),
        ("track:yandex:2192795", "yandex", "2192795"),
        ("yandex:2192795", "yandex", "2192795"),
        ("yandex:song:2192795", "yandex", "2192795"),
        ("2192795", "yandex", "2192795"),
    ],
)
def test_get_song_provider_and_kind_id_forms(
    client: TestClient,
    api_storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
    requested_id: str,
    expected_provider: str,
    expected_external: str,
) -> None:
    providers = {name: _make_provider(name) for name in ("yandex", "zvuk", "kion")}
    for name, provider in providers.items():
        provider.tracks[expected_external] = _track(name, expected_external)
    _wire_api(
        monkeypatch,
        api_storage,
        (providers["yandex"], True),
        (providers["zvuk"], False),
        (providers["kion"], False),
    )

    response = client.get("/rest/getSong", params={"id": requested_id})

    assert response.status_code == 200
    assert _song_id(response, "json") == f"{expected_provider}:{expected_external}"
    for name, provider in providers.items():
        expected_calls = [expected_external] if name == expected_provider else []
        assert provider.get_track_calls == expected_calls


@pytest.mark.parametrize(
    "requested_id",
    [
        "zvuk:missing",
        "song:zvuk:missing",
        "zvuk:song:missing",
        "track:zvuk:missing",
    ],
)
def test_get_song_provider_qualified_id_does_not_fall_back(
    client: TestClient,
    api_storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
    requested_id: str,
) -> None:
    yandex = _make_provider("yandex")
    zvuk = _make_provider("zvuk")
    yandex.tracks["missing"] = _track("yandex", "missing")
    _wire_api(monkeypatch, api_storage, (yandex, True), (zvuk, False))

    response = client.get("/rest/getSong", params={"id": requested_id})

    assert _error(response, "json") == (70, "Song not found")
    assert zvuk.get_track_calls == ["missing"]
    assert yandex.get_track_calls == []


@pytest.mark.parametrize("requested_id", ["zvuk:", "song:zvuk:", "track:zvuk:"])
def test_get_song_provider_qualified_empty_id_does_not_fall_back(
    client: TestClient,
    api_storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
    requested_id: str,
) -> None:
    yandex = _make_provider("yandex")
    zvuk = _make_provider("zvuk")
    yandex.tracks[""] = _track("yandex", "")
    _wire_api(monkeypatch, api_storage, (yandex, True), (zvuk, False))

    response = client.get("/rest/getSong", params={"id": requested_id})

    assert _error(response, "json") == (70, "Song not found")
    assert zvuk.get_track_calls == [""]
    assert yandex.get_track_calls == []


@pytest.mark.asyncio
async def test_prefixed_track_error_propagates_without_fallback() -> None:
    alpha = _make_provider("alpha")
    beta = _make_provider("beta")
    alpha.track_errors["tr-1"] = _FakeUpstreamError("boom")
    registry = ProviderRegistry()
    registry.register(alpha, default=True)
    registry.register(beta)
    storage = MagicMock()
    storage.get = AsyncMock(return_value=None)
    service = LibraryService(registry, storage)

    with pytest.raises(_FakeUpstreamError, match="boom"):
        await service.get_track("alpha:tr-1")
    assert alpha.get_track_calls == ["tr-1"]
    assert beta.get_track_calls == []


def test_bare_id_probe_order_is_default_then_registration_order(
    client: TestClient,
    api_storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alpha = _make_provider("alpha")
    beta = _make_provider("beta")
    gamma = _make_provider("gamma")
    alpha.tracks["dup"] = _track("alpha", "dup")
    beta.tracks["dup"] = _track("beta", "dup")
    _wire_api(
        monkeypatch,
        api_storage,
        (alpha, False),
        (beta, False),
        (gamma, True),
    )

    response = client.get("/rest/getSong", params={"id": "dup"})

    assert response.status_code == 200
    assert _song_id(response, "json") == "alpha:dup"
    assert gamma.get_track_calls == ["dup"]
    assert alpha.get_track_calls == ["dup"]
    assert beta.get_track_calls == []


def test_bare_id_default_provider_wins_collision(
    client: TestClient,
    api_storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alpha = _make_provider("alpha")
    beta = _make_provider("beta")
    alpha.tracks["dup"] = _track("alpha", "dup")
    beta.tracks["dup"] = _track("beta", "dup")
    _wire_api(monkeypatch, api_storage, (alpha, True), (beta, False))

    response = client.get("/rest/getSong", params={"id": "dup"})

    assert response.status_code == 200
    assert _song_id(response, "json") == "alpha:dup"
    assert beta.get_track_calls == []


@pytest.mark.parametrize("cover_id", ["al-1", "ar-1", "mf-1"])
def test_get_cover_art_bare_raw_id_falls_back_to_owner(
    client: TestClient,
    api_storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
    cover_id: str,
) -> None:
    alpha = _make_provider("alpha")
    beta = _make_provider("beta")
    beta.covers[cover_id] = PNG_B
    _wire_api(monkeypatch, api_storage, (alpha, True), (beta, False))

    response = client.get("/rest/getCoverArt", params={"id": cover_id})

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content == PNG_B
    assert alpha.get_cover_calls == [cover_id]
    assert beta.get_cover_calls == [cover_id]


@pytest.mark.parametrize("kind", ["album", "artist", "song", "track"])
def test_get_cover_art_bare_canonical_kind_falls_back_to_owner(
    client: TestClient,
    api_storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    alpha = _make_provider("alpha")
    beta = _make_provider("beta")
    raw_id = f"{kind}-raw"
    cover_ref = f"beta:cover-{kind}"
    if kind == "album":
        beta.albums[raw_id] = Album(
            id=f"beta:{raw_id}", provider="beta", title="Album", cover_url=cover_ref
        )
    elif kind == "artist":
        beta.artists[raw_id] = Artist(
            id=f"beta:{raw_id}", provider="beta", name="Artist", cover_url=cover_ref
        )
    else:
        track = Track(
            id=f"beta:{raw_id}",
            provider="beta",
            title="Track",
            artist="Artist",
            cover_url=cover_ref,
        )
        beta.tracks[raw_id] = track
    beta.covers[f"cover-{kind}"] = PNG_B
    _wire_api(monkeypatch, api_storage, (alpha, True), (beta, False))

    response = client.get("/rest/getCoverArt", params={"id": f"{kind}:{raw_id}"})

    assert response.status_code == 200
    assert response.content == PNG_B
    assert beta.get_cover_calls == [f"cover-{kind}"]
    if kind == "album":
        assert beta.get_album_calls == [raw_id]
    elif kind == "artist":
        assert beta.get_artist_calls == [raw_id]
    else:
        assert beta.get_track_calls == [raw_id]


@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_get_cover_art_unknown_bare_id_returns_404(
    client: TestClient,
    api_storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
    response_format: str,
) -> None:
    alpha = _make_provider("alpha")
    beta = _make_provider("beta")
    _wire_api(monkeypatch, api_storage, (alpha, True), (beta, False))

    response = client.get(
        "/rest/getCoverArt",
        params={"id": "missing-cover", "f": response_format},
    )

    assert response.status_code == 404
    assert _error(response, response_format) == (70, "Cover art not available")
    assert alpha.get_cover_calls == ["missing-cover"]
    assert beta.get_cover_calls == ["missing-cover"]


def test_get_cover_art_bare_default_provider_wins_collision(
    client: TestClient,
    api_storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alpha = _make_provider("alpha")
    beta = _make_provider("beta")
    alpha.covers["dup-cover"] = PNG_A
    beta.covers["dup-cover"] = PNG_B
    _wire_api(monkeypatch, api_storage, (alpha, True), (beta, False))

    response = client.get("/rest/getCoverArt", params={"id": "dup-cover"})

    assert response.status_code == 200
    assert response.content == PNG_A
    assert beta.get_cover_calls == []


def test_get_cover_art_bare_probe_error_falls_back(
    client: TestClient,
    api_storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alpha = _make_provider("alpha")
    beta = _make_provider("beta")
    alpha.cover_errors["al-err"] = _FakeUpstreamError("cover boom")
    beta.covers["al-err"] = PNG_B
    _wire_api(monkeypatch, api_storage, (alpha, True), (beta, False))

    response = client.get("/rest/getCoverArt", params={"id": "al-err"})

    assert response.status_code == 200
    assert response.content == PNG_B
    assert alpha.get_cover_calls == ["al-err"]
    assert beta.get_cover_calls == ["al-err"]


def test_get_cover_art_bare_error_envelope_falls_back(
    client: TestClient,
    api_storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alpha = _make_provider("alpha")
    beta = _make_provider("beta")
    alpha.covers["env-cover"] = (
        b'{"subsonic-response": {"status": "failed", '
        b'"error": {"code": 70, "message": "Not found"}}}'
    )
    beta.covers["env-cover"] = PNG_B
    _wire_api(monkeypatch, api_storage, (alpha, True), (beta, False))

    response = client.get("/rest/getCoverArt", params={"id": "env-cover"})

    assert response.status_code == 200
    assert response.content == PNG_B
    assert alpha.get_cover_calls == ["env-cover"]
    assert beta.get_cover_calls == ["env-cover"]


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b'{"subsonic-response": {"status": "failed"}}', True),
        (b"{not-json", False),
        (b"[]", False),
        (b'{"subsonic-response": {"status": "ok"}}', False),
        (PNG_A, False),
    ],
)
def test_cover_error_envelope_classification(data: bytes, expected: bool) -> None:
    assert StreamService._is_error_envelope(data) is expected


def test_resolve_provider_id_without_providers_raises() -> None:
    with pytest.raises(ValueError, match="No providers available"):
        resolve_provider_id("song:tr-1", ProviderRegistry())


@pytest.mark.parametrize(
    ("item_id", "provider_id"),
    [("unknown:123", "unknown"), ("song:unknown:123", "unknown")],
)
def test_resolve_provider_id_unknown_provider_prefix_raises(
    item_id: str, provider_id: str
) -> None:
    registry = ProviderRegistry()
    registry.register(_make_provider("yandex"), default=True)

    with pytest.raises(UnknownProviderError) as exc_info:
        resolve_provider_id(item_id, registry)

    assert exc_info.value.provider_id == provider_id


def test_resolve_provider_id_kind_first_preserves_kind_for_cover() -> None:
    provider = _make_provider("yandex")
    registry = ProviderRegistry()
    registry.register(provider)

    resolved, external_id, is_bare = resolve_provider_id(
        "song:yandex:123", registry, strip_track_kind=False
    )

    assert resolved is provider
    assert external_id == "song:123"
    assert is_bare is False


@pytest.mark.asyncio
async def test_scrobble_resolution_without_providers_keeps_kind_prefix() -> None:
    service = LibraryService(ProviderRegistry(), MagicMock())

    provider, provider_id, external_id = await service._resolve_scrobble_target(
        "song:tr-1"
    )

    assert provider is None
    assert provider_id == "song"
    assert external_id == "tr-1"


@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_scrobble_bare_probe_error_falls_back_to_owner(
    client: TestClient,
    api_storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
    response_format: str,
) -> None:
    alpha = _make_provider("alpha")
    beta = _make_provider("beta")
    alpha.track_errors["tr-err"] = _FakeUpstreamError("track boom")
    beta.tracks["tr-err"] = _track("beta", "tr-err")
    _wire_api(monkeypatch, api_storage, (alpha, True), (beta, False))

    response = client.get(
        "/rest/scrobble",
        params={"id": "tr-err", "f": response_format},
    )

    assert response.status_code == 200
    _assert_ok(response, response_format)
    assert alpha.get_track_calls == ["tr-err"]
    assert beta.get_track_calls == ["tr-err"]
    assert beta.scrobble_calls
    assert beta.scrobble_calls[0][0] == "tr-err"
    row = _flag_row(api_storage, "beta", "tr-err")
    assert row is not None and row["play_count"] == 1


@pytest.mark.asyncio
async def test_prefixed_cover_miss_and_unknown_provider_do_not_fall_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alpha = _make_provider("alpha")
    beta = _make_provider("beta")
    beta.covers["al-1"] = PNG_B
    registry = ProviderRegistry()
    registry.register(alpha, default=True)
    registry.register(beta)
    settings = SimpleNamespace(storage=SimpleNamespace(cover_cache_dir=""))
    monkeypatch.setattr(stream_module, "get_settings", lambda: settings)
    service = StreamService(registry, MagicMock())

    assert await service.get_cover("alpha:al-1") is None
    assert beta.get_cover_calls == []
    assert await service.get_cover("unknown-provider:al-1") is None
    assert alpha.get_cover_calls == ["al-1"]
    assert beta.get_cover_calls == []


@pytest.mark.asyncio
async def test_prefixed_cover_error_propagates_without_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alpha = _make_provider("alpha")
    beta = _make_provider("beta")
    alpha.cover_errors["al-1"] = _FakeUpstreamError("boom")
    beta.covers["al-1"] = PNG_B
    registry = ProviderRegistry()
    registry.register(alpha, default=True)
    registry.register(beta)
    settings = SimpleNamespace(storage=SimpleNamespace(cover_cache_dir=""))
    monkeypatch.setattr(stream_module, "get_settings", lambda: settings)
    service = StreamService(registry, MagicMock())

    with pytest.raises(_FakeUpstreamError, match="boom"):
        await service.get_cover("alpha:al-1")
    assert beta.get_cover_calls == []


@pytest.mark.parametrize("response_format", ["json", "xml"])
@pytest.mark.parametrize("bare_id", ["tr-bare", "song:tr-bare", "track:tr-bare"])
def test_scrobble_bare_id_proxies_raw_id_to_owner(
    client: TestClient,
    api_storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
    response_format: str,
    bare_id: str,
) -> None:
    alpha = _make_provider("alpha")
    beta = _make_provider("beta")
    beta.tracks["tr-bare"] = _track("beta", "tr-bare")
    _wire_api(monkeypatch, api_storage, (alpha, True), (beta, False))

    response = client.get(
        "/rest/scrobble",
        params={
            "id": bare_id,
            "submission": "false",
            "time": "1700000000000",
            "f": response_format,
        },
    )

    assert response.status_code == 200
    _assert_ok(response, response_format)
    assert alpha.scrobble_calls == []
    assert beta.scrobble_calls == [("tr-bare", False, 1700000000000)]
    row = _flag_row(api_storage, "beta", "tr-bare")
    assert row is not None and row["play_count"] == 1


@pytest.mark.parametrize("track_id", ["beta:tr-1", "beta:song:tr-1", "beta:track:tr-1"])
def test_scrobble_prefixed_id_forwards_raw_id_without_probing(
    client: TestClient,
    api_storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
    track_id: str,
) -> None:
    alpha = _make_provider("alpha")
    beta = _make_provider("beta")
    _wire_api(monkeypatch, api_storage, (alpha, True), (beta, False))

    response = client.get("/rest/scrobble", params={"id": track_id})

    assert response.status_code == 200
    assert beta.scrobble_calls == [("tr-1", True, None)]
    assert beta.get_track_calls == []
    assert alpha.scrobble_calls == []
    row = _flag_row(api_storage, "beta", "tr-1")
    assert row is not None and row["play_count"] == 1


@pytest.mark.parametrize("response_format", ["json", "xml"])
def test_scrobble_unknown_bare_id_is_lenient(
    client: TestClient,
    api_storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
    response_format: str,
) -> None:
    alpha = _make_provider("alpha")
    beta = _make_provider("beta")
    _wire_api(monkeypatch, api_storage, (alpha, True), (beta, False))

    response = client.get(
        "/rest/scrobble",
        params={"id": "ghost-bare", "f": response_format},
    )

    assert response.status_code == 200
    _assert_ok(response, response_format)
    assert alpha.get_track_calls == ["ghost-bare"]
    assert beta.get_track_calls == ["ghost-bare"]
    row = _flag_row(api_storage, "alpha", "ghost-bare")
    assert row is not None and row["play_count"] == 1
