"""Tests for MusicBrainz enrichment (httpx.MockTransport, no network)."""

from __future__ import annotations

import time
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest

from subshim.core.models import TrackMetadata
from subshim.core.storage import TrackIndex
from subshim.services.enrichment import MusicBrainzEnricher

RECORDING = {
    "id": "rec-mbid",
    "title": "Track One",
    "isrc": "ABC123456789",
    "first-release-year": 2020,
    "artist-credit": [
        {"artist": {"id": "artist-mbid", "name": "Artist One"}},
    ],
    "releases": [
        {
            "id": "release-mbid",
            "artist-credit": [
                {"artist": {"id": "albumartist-mbid", "name": "Album Artist"}},
            ],
            "first-release-year": 2020,
        }
    ],
}

ARTIST = {
    "id": "artist-mbid",
    "name": "Artist One",
    "genres": [{"name": "Rock"}, {"name": "Alternative"}],
}

SEARCH_RESPONSE = {
    "recordings": [
        {"id": "rec-mbid", "score": 95, "title": "Track One"},
        {"id": "rec-low", "score": 10, "title": "Other"},
    ]
}


def _make_storage() -> MagicMock:
    """TrackIndex stand-in whose only meaningful methods are cache_get/cache_set."""
    storage = MagicMock(spec=TrackIndex)

    cache: dict[tuple[str, str, str], tuple[str, float]] = {}

    async def cache_get(
        provider: str, entity_type: str, external_id: str
    ) -> str | None:
        entry = cache.get((provider, entity_type, external_id))
        if entry is None:
            return None
        payload, expires_at = entry
        if expires_at <= time.time():
            return None
        return payload

    async def cache_set(
        provider: str,
        entity_type: str,
        external_id: str,
        payload: str,
        ttl_seconds: int,
    ) -> None:
        cache[(provider, entity_type, external_id)] = (
            payload,
            time.time() + ttl_seconds,
        )

    storage.cache_get = cache_get
    storage.cache_set = cache_set
    storage._cache = cache
    return storage


def _enabled_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Monkeypatch get_settings (bound at import in enrichment) to enabled."""
    monkeypatch.setattr(
        "subshim.services.enrichment.get_settings",
        lambda: _settings(enabled=True),
    )


def _disabled_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Monkeypatch get_settings (bound at import in enrichment) to disabled."""
    monkeypatch.setattr(
        "subshim.services.enrichment.get_settings",
        lambda: _settings(enabled=False),
    )


def _settings(*, enabled: bool) -> Any:
    import subshim.core.config as config_module

    return config_module.Settings(
        _env_file=None,  # type: ignore[call-arg]
        upstreams=[
            config_module.UpstreamConfig(
                name="test",
                type="local",
                default=True,
                priority=10,
            )
        ],
        clients=[
            config_module.ClientConfig(
                username="testuser",
                password="testpass",
            )
        ],
        enrichment=config_module.EnrichmentConfig(enabled=enabled),
    )


def _make_transport(handler: Any) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


async def _run_enrich(
    transport: httpx.MockTransport,
    metadata: TrackMetadata,
) -> TrackMetadata:
    storage = _make_storage()
    client = httpx.AsyncClient(transport=transport)
    enricher = MusicBrainzEnricher(storage, client)
    try:
        return await enricher.enrich(metadata)
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_disabled_no_http_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    """Disabled enricher: never constructs the client, zero HTTP calls."""
    _disabled_settings(monkeypatch)

    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, json={}, request=request)

    result = await _run_enrich(
        _make_transport(handler), TrackMetadata(title="T", artist="A")
    )
    assert calls == []
    assert result.isrc is None
    assert result.musicbrainz_trackid is None


@pytest.mark.asyncio
async def test_enabled_fills_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    _enabled_settings(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/artist/" in url:
            return httpx.Response(200, json=ARTIST, request=request)
        if "/recording/rec-mbid" in url:
            return httpx.Response(200, json=RECORDING, request=request)
        return httpx.Response(200, json=SEARCH_RESPONSE, request=request)

    result = await _run_enrich(
        _make_transport(handler),
        TrackMetadata(title="Track One", artist="Artist One", album="Album One"),
    )

    assert result.musicbrainz_trackid == "rec-mbid"
    assert result.isrc == "ABC123456789"
    assert result.musicbrainz_albumid == "release-mbid"
    assert result.musicbrainz_artistid == "artist-mbid"
    assert result.musicbrainz_albumartistid == "albumartist-mbid"
    assert result.year == 2020
    assert result.artist_genres == ["Rock", "Alternative"]


@pytest.mark.asyncio
async def test_second_call_served_from_cache_no_http(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enabled_settings(monkeypatch)
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        url = str(request.url)
        if "/artist/" in url:
            return httpx.Response(200, json=ARTIST, request=request)
        if "/recording/rec-mbid" in url:
            return httpx.Response(200, json=RECORDING, request=request)
        return httpx.Response(200, json=SEARCH_RESPONSE, request=request)

    storage = _make_storage()
    client = httpx.AsyncClient(transport=_make_transport(handler))
    enricher = MusicBrainzEnricher(storage, client)
    try:
        await enricher.enrich(
            TrackMetadata(title="Track One", artist="Artist One", album="Album One")
        )
        await enricher.enrich(
            TrackMetadata(title="Track One", artist="Artist One", album="Album One")
        )
    finally:
        await client.aclose()
    # First call: search + recording + artist. Second call: none (all cached).
    assert len(calls) == 3


@pytest.mark.asyncio
async def test_negative_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    _enabled_settings(monkeypatch)
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append("hit")
        return httpx.Response(200, json={"recordings": []}, request=request)

    storage = _make_storage()
    client = httpx.AsyncClient(transport=_make_transport(handler))
    enricher = MusicBrainzEnricher(storage, client)
    try:
        await enricher.enrich(TrackMetadata(title="Nope", artist="Nobody"))
        await enricher.enrich(TrackMetadata(title="Nope", artist="Nobody"))
    finally:
        await client.aclose()
    assert calls == ["hit"]


@pytest.mark.asyncio
async def test_timeout_degrades_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    _enabled_settings(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timeout")

    result = await _run_enrich(
        _make_transport(handler), TrackMetadata(title="T", artist="A")
    )
    assert result.isrc is None
    assert result.musicbrainz_trackid is None


@pytest.mark.asyncio
async def test_503_degrades_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    _enabled_settings(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "rate limited"}, request=request)

    result = await _run_enrich(
        _make_transport(handler), TrackMetadata(title="T", artist="A")
    )
    assert result.isrc is None
    assert result.musicbrainz_trackid is None


@pytest.mark.asyncio
async def test_rate_limited_degrades_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    _enabled_settings(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": "rate limited"}, request=request)

    result = await _run_enrich(
        _make_transport(handler), TrackMetadata(title="T", artist="A")
    )
    assert result.isrc is None
    assert result.musicbrainz_trackid is None


@pytest.mark.asyncio
async def test_non_200_degrades_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    _enabled_settings(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "boom"}, request=request)

    result = await _run_enrich(
        _make_transport(handler), TrackMetadata(title="T", artist="A")
    )
    assert result.isrc is None
    assert result.musicbrainz_trackid is None


@pytest.mark.asyncio
async def test_ttl_expired_refetches(monkeypatch: pytest.MonkeyPatch) -> None:
    _enabled_settings(monkeypatch)
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append("hit")
        url = str(request.url)
        if "/artist/" in url:
            return httpx.Response(200, json=ARTIST, request=request)
        if "/recording/rec-mbid" in url:
            return httpx.Response(200, json=RECORDING, request=request)
        return httpx.Response(200, json=SEARCH_RESPONSE, request=request)

    storage = _make_storage()
    client = httpx.AsyncClient(transport=_make_transport(handler))
    enricher = MusicBrainzEnricher(storage, client)
    try:
        await enricher.enrich(TrackMetadata(title="Track One", artist="Artist One"))
        first = len(calls)
        # Expire the cached search payload; recording + artist stay cached.
        key = (
            "musicbrainz",
            "recording",
            'recording:recording:"Track One" AND artist:"Artist One"',
        )
        payload, _ = storage._cache[key]
        storage._cache[key] = (payload, time.time() - 1)
        await enricher.enrich(TrackMetadata(title="Track One", artist="Artist One"))
        second = len(calls)
    finally:
        await client.aclose()
    # First call: search + recording + artist. After TTL expiry only the search
    # refetches (recording and artist come from cache).
    assert first == 3
    assert second == first + 1
