"""Tests for the built-in MusicBrainz enricher (httpx.MockTransport, no network)."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from subshim.core.enricher import MetadataPatch
from subshim.core.models import Track
from subshim.core.provider import ProviderFeature
from subshim.enrichers.musicbrainz import (
    BASE_URL,
    MATCH_SCORE_CUTOFF,
    MusicBrainzEnricher,
    RateLimitError,
)
from subshim.services.enrichment_runner import EnrichmentRunner
from subshim.testkit.plugin import (
    check_enricher_close,
    check_enricher_contract,
    check_enricher_enrich,
    check_enricher_requires_audio,
)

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


class _FakeClock:
    """Deterministic monotonic clock whose sleep advances time."""

    def __init__(self, start: float = 0.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class _OfflineMusicBrainz(MusicBrainzEnricher):
    """Provider subclass with an offline transport for conformance checks."""

    def __init__(self) -> None:
        super().__init__(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(
                    200, json={"recordings": []}, request=request
                )
            ),
            min_interval_seconds=0.0,
        )


def _track(
    *,
    title: str = "Track One",
    artist: str = "Artist One",
    album: str | None = "Album One",
) -> Track:
    return Track(
        id="test:t1",
        provider="test",
        title=title,
        artist=artist,
        album=album,
    )


def _make_enricher(
    handler: Any,
    *,
    min_interval_seconds: float = 0.0,
    negative_ttl_seconds: float = 300.0,
    clock: Any = None,
    sleep: Any = None,
) -> MusicBrainzEnricher:
    return MusicBrainzEnricher(
        transport=httpx.MockTransport(handler),
        min_interval_seconds=min_interval_seconds,
        negative_ttl_seconds=negative_ttl_seconds,
        clock=clock or time.monotonic,
        sleep=sleep,
    )


def _full_handler(
    calls: list[httpx.Request] | None = None,
) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(request)
        path = request.url.path
        if path.endswith("/artist/artist-mbid"):
            return httpx.Response(200, json=ARTIST, request=request)
        if path.endswith("/recording/rec-mbid"):
            return httpx.Response(200, json=RECORDING, request=request)
        return httpx.Response(200, json=SEARCH_RESPONSE, request=request)

    return handler


def test_provider_metadata_and_attributes() -> None:
    assert MusicBrainzEnricher.id == "musicbrainz"
    assert MusicBrainzEnricher.name == "MusicBrainz"
    assert MusicBrainzEnricher.capabilities == frozenset(
        {
            ProviderFeature.ISRC,
            ProviderFeature.ARTIST_GENRES,
            ProviderFeature.YEAR,
            ProviderFeature.MUSICBRAINZ,
        }
    )
    assert MusicBrainzEnricher.priority == 100
    assert MusicBrainzEnricher.rate_limited is True
    assert MusicBrainzEnricher.requires_audio is False
    assert MusicBrainzEnricher.refresh_interval_seconds == 90 * 24 * 60 * 60
    assert isinstance(MusicBrainzEnricher(), MusicBrainzEnricher)


@pytest.mark.asyncio
async def test_enrich_fills_patch_with_parity_fields() -> None:
    calls: list[httpx.Request] = []
    enricher = _make_enricher(_full_handler(calls))
    track = _track()
    before = track.model_dump()

    patch = await enricher.enrich(track)

    assert isinstance(patch, MetadataPatch)
    assert patch.musicbrainz_trackid == "rec-mbid"
    assert patch.isrc == "ABC123456789"
    assert patch.musicbrainz_albumid == "release-mbid"
    assert patch.musicbrainz_artistid == "artist-mbid"
    assert patch.musicbrainz_albumartistid == "albumartist-mbid"
    assert patch.year == 2020
    assert patch.artist_genres == ["Rock", "Alternative"]
    assert track.model_dump() == before  # input track is not mutated

    assert [r.url.path for r in calls] == [
        "/ws/2/recording/",
        "/ws/2/recording/rec-mbid",
        "/ws/2/artist/artist-mbid",
    ]
    search = calls[0]
    assert search.url.params["query"] == (
        'recording:"Track One" AND artist:"Artist One" AND release:"Album One"'
    )
    assert search.url.params["fmt"] == "json"
    assert search.url.params["limit"] == "5"
    for request in calls:
        assert request.headers["User-Agent"].startswith("Subshim/")
        assert "https://github.com/phxrus/subshim" in request.headers["User-Agent"]
        assert str(request.url).startswith(BASE_URL)
    await enricher.close()
    await enricher.close()  # idempotent


@pytest.mark.asyncio
async def test_search_query_omits_album_when_missing() -> None:
    calls: list[httpx.Request] = []
    enricher = _make_enricher(_full_handler(calls))
    await enricher.enrich(_track(album=None))
    assert calls[0].url.params["query"] == (
        'recording:"Track One" AND artist:"Artist One"'
    )


@pytest.mark.asyncio
async def test_score_cutoff_rejects_low_match() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200,
            json={
                "recordings": [
                    {"id": "rec-low", "score": MATCH_SCORE_CUTOFF - 1},
                ]
            },
            request=request,
        )

    enricher = _make_enricher(handler)
    patch = await enricher.enrich(_track())
    assert patch.model_dump(exclude_none=True, exclude={"extra"}) == {}
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_score_cutoff_accepts_exact_threshold_and_picks_best() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        path = request.url.path
        if path.endswith("/artist/artist-mbid"):
            return httpx.Response(200, json=ARTIST, request=request)
        if path.endswith("/recording/rec-best"):
            return httpx.Response(
                200,
                json={**RECORDING, "id": "rec-best"},
                request=request,
            )
        if path.endswith("/recording/"):
            return httpx.Response(
                200,
                json={
                    "recordings": [
                        {"id": "rec-threshold", "score": MATCH_SCORE_CUTOFF},
                        {"id": "rec-best", "score": 88},
                        {"id": "rec-below", "score": 10},
                    ]
                },
                request=request,
            )
        raise AssertionError(f"unexpected path {path}")

    enricher = _make_enricher(handler)
    patch = await enricher.enrich(_track())
    assert patch.musicbrainz_trackid == "rec-best"
    assert calls[1].url.path.endswith("/recording/rec-best")


@pytest.mark.asyncio
async def test_year_falls_back_to_release_and_coerces_string() -> None:
    recording = {
        "id": "rec-mbid",
        "artist-credit": [],
        "releases": [
            {
                "id": "release-mbid",
                "first-release-year": "1999",
                "artist-credit": [],
            }
        ],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/recording/rec-mbid"):
            return httpx.Response(200, json=recording, request=request)
        return httpx.Response(200, json=SEARCH_RESPONSE, request=request)

    enricher = _make_enricher(handler)
    patch = await enricher.enrich(_track())
    assert patch.year == 1999
    assert patch.musicbrainz_albumid == "release-mbid"


@pytest.mark.asyncio
async def test_timeout_degrades_to_empty_patch() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timeout", request=request)

    enricher = _make_enricher(handler)
    track = _track()
    before = track.model_dump()
    patch = await enricher.enrich(track)
    assert patch.model_dump(exclude_none=True, exclude={"extra"}) == {}
    assert track.model_dump() == before


@pytest.mark.asyncio
async def test_http_500_degrades_to_empty_patch_and_negative_caches() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(500, json={"error": "boom"}, request=request)

    clock = _FakeClock(10.0)
    enricher = _make_enricher(handler, clock=clock)
    patch = await enricher.enrich(_track())
    assert patch.model_dump(exclude_none=True, exclude={"extra"}) == {}
    assert len(calls) == 1

    # Negative cached for 300s: no further HTTP request.
    patch = await enricher.enrich(_track())
    assert patch.model_dump(exclude_none=True, exclude={"extra"}) == {}
    assert len(calls) == 1

    clock.now += 300.0
    await enricher.enrich(_track())
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_malformed_json_degrades_to_empty_patch() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"<html>not json</html>", request=request)

    enricher = _make_enricher(handler)
    patch = await enricher.enrich(_track())
    assert patch.model_dump(exclude_none=True, exclude={"extra"}) == {}


@pytest.mark.asyncio
async def test_503_retries_once_then_degrades() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(503, json={"error": "unavailable"}, request=request)

    enricher = _make_enricher(handler)
    patch = await enricher.enrich(_track())
    assert patch.model_dump(exclude_none=True, exclude={"extra"}) == {}
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_503_then_success_returns_patch() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(503, json={"error": "unavailable"}, request=request)
        return _full_handler()(request)

    enricher = _make_enricher(handler)
    patch = await enricher.enrich(_track())
    assert patch.musicbrainz_trackid == "rec-mbid"
    assert len(calls) == 4  # 2 search attempts + recording + artist


@pytest.mark.asyncio
async def test_artist_lookup_failure_keeps_recording_fields() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/artist/artist-mbid"):
            return httpx.Response(500, json={"error": "boom"}, request=request)
        if path.endswith("/recording/rec-mbid"):
            return httpx.Response(200, json=RECORDING, request=request)
        return httpx.Response(200, json=SEARCH_RESPONSE, request=request)

    enricher = _make_enricher(handler)
    patch = await enricher.enrich(_track())
    assert patch.musicbrainz_trackid == "rec-mbid"
    assert patch.isrc == "ABC123456789"
    assert patch.artist_genres is None


@pytest.mark.asyncio
async def test_empty_search_result_negative_cached_for_300s() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"recordings": []}, request=request)

    clock = _FakeClock(5.0)
    enricher = _make_enricher(handler, clock=clock)
    await enricher.enrich(_track(title="Nope", artist="Nobody"))
    await enricher.enrich(_track(title="Nope", artist="Nobody"))
    assert len(calls) == 1

    clock.now += 299.0
    await enricher.enrich(_track(title="Nope", artist="Nobody"))
    assert len(calls) == 1

    clock.now += 1.0
    await enricher.enrich(_track(title="Nope", artist="Nobody"))
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_429_raises_rate_limit_error_for_runner_backoff() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            429,
            json={"error": "rate limited"},
            headers={"Retry-After": "7"},
            request=request,
        )

    enricher = _make_enricher(handler)
    with pytest.raises(RateLimitError) as exc_info:
        await enricher.enrich(_track())
    message = str(exc_info.value).lower()
    assert "rate limit" in message
    assert "429" in message
    assert exc_info.value.retry_after == 7.0
    # 429 is not negative-cached for 300s: the runner controls backoff.
    with pytest.raises(RateLimitError):
        await enricher.enrich(_track())
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_throttle_paces_one_request_per_second() -> None:
    clock = _FakeClock(100.0)
    calls: list[httpx.Request] = []
    enricher = _make_enricher(
        _full_handler(calls),
        min_interval_seconds=1.0,
        clock=clock,
        sleep=clock.sleep,
    )

    await enricher.enrich(_track())

    assert len(calls) == 3
    assert clock.sleeps == [1.0, 1.0]
    assert clock.now == 102.0


def test_conformance_checks_with_offline_transport() -> None:
    check_enricher_contract(MusicBrainzEnricher)
    check_enricher_enrich(_OfflineMusicBrainz)
    check_enricher_requires_audio(_OfflineMusicBrainz)
    check_enricher_close(_OfflineMusicBrainz)


@pytest.mark.asyncio
async def test_runner_backs_off_on_429_rate_limit_error() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            429,
            headers={"Retry-After": "30"},
            request=request,
        )

    provider = _make_enricher(handler)
    runner = EnrichmentRunner(
        get_enrichment=lambda _track_id: None,
        set_enrichment=lambda _track_id, _enrichment: None,
        min_backoff=30.0,
        max_backoff=30.0,
    )
    track = _track()
    try:
        first = await runner.enrich(track, enrichers=[provider])
        assert first.patch["fields"] == {}
        assert "musicbrainz" in first.errors
        assert "rate limit" in first.errors["musicbrainz"].lower()
        assert len(calls) == 1

        # Still inside the exponential backoff window: skipped, no new HTTP.
        second = await runner.enrich(track, enrichers=[provider])
        assert second.patch.get("fields", {}) == {}
        assert second.errors == {}
        assert len(calls) == 1
    finally:
        await runner.close()
        await provider.close()
