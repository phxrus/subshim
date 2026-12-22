"""E2E tests for the enrichment service wiring (epic 1.2.0 E6b)."""

from __future__ import annotations

from typing import Any, AsyncIterator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from subshim.core.enricher import AudioSource, EnricherProvider, MetadataPatch
from subshim.core.models import Track
from subshim.core.provider import ProviderFeature
from subshim.services.enrichment_service import EnrichmentService


class _FakeAudio(AudioSource):
    track_id = "t1"
    local_path: str | None = None
    content_type: str | None = None

    async def open_stream(self) -> AsyncIterator[bytes]:
        if False:  # pragma: no cover - abstract hook
            yield b""
        return


def _make_track(track_id: str = "t1") -> Track:
    return Track(
        id=track_id,
        provider="test",
        title="Song",
        artist="Artist",
        album=None,
        duration_seconds=None,
        track_number=None,
        total_tracks=None,
        disc_number=None,
        total_discs=None,
        year=None,
        genre=None,
        artist_genres=None,
        isrc=None,
        explicit=None,
        cover_url=None,
        composer=None,
        lyricist=None,
        conductor=None,
        bpm=None,
        mood=None,
        comment=None,
        musicbrainz_trackid=None,
        musicbrainz_albumid=None,
        musicbrainz_artistid=None,
        musicbrainz_albumartistid=None,
        acoustid_fingerprint=None,
        acoustid_id=None,
        extra={},
    )


class _OkEnricher(EnricherProvider):
    id = "ok"
    name = "OK"
    capabilities = frozenset({ProviderFeature.BPM})
    rate_limited = False

    async def enrich(
        self, track: Track, *, audio: AudioSource | None = None
    ) -> MetadataPatch:
        return MetadataPatch(bpm=120)


def _make_candidate(name: str, enricher_class: Any) -> MagicMock:
    candidate = MagicMock()
    candidate.name = name
    candidate.id = enricher_class.id
    candidate.status = "loaded"
    candidate.enabled = True
    candidate.instance = enricher_class
    return candidate


@pytest.fixture
def service() -> EnrichmentService:
    return EnrichmentService()


@pytest.mark.asyncio
async def test_enrich_track_persists_patch(service: EnrichmentService) -> None:
    track = _make_track()
    candidate = _make_candidate("ok", _OkEnricher)

    with patch(
        "subshim.services.enrichment_service.EnricherCandidateRegistry"
    ) as registry_cls:
        registry = registry_cls.return_value
        registry.load_discovered = AsyncMock()
        registry.candidates.return_value = [candidate]

        await service.start()

    assert service.is_enabled
    service.enrich_track("t1", track, audio=_FakeAudio())

    # Give the background task time to run.
    import asyncio

    await asyncio.sleep(0)

    # Wait until the background task completes.
    while service._background_tasks:
        await asyncio.sleep(0.01)

    enrichment = track.extra["enrichment"]
    assert enrichment["version"] == 1
    assert enrichment["fields"] == {"bpm": 120}


@pytest.mark.asyncio
async def test_enrich_track_noop_when_disabled(service: EnrichmentService) -> None:
    track = _make_track()

    with patch(
        "subshim.services.enrichment_service.EnricherCandidateRegistry"
    ) as registry_cls:
        registry = registry_cls.return_value
        registry.load_discovered = AsyncMock()
        registry.candidates.return_value = []

        await service.start()

    assert not service.is_enabled
    service.enrich_track("t1", track, audio=_FakeAudio())
    assert track.extra == {}
    assert service._background_tasks == set()


@pytest.mark.asyncio
async def test_close_cancels_background_tasks(service: EnrichmentService) -> None:
    track = _make_track()
    candidate = _make_candidate("ok", _OkEnricher)

    with patch(
        "subshim.services.enrichment_service.EnricherCandidateRegistry"
    ) as registry_cls:
        registry = registry_cls.return_value
        registry.load_discovered = AsyncMock()
        registry.candidates.return_value = [candidate]

        await service.start()

    service.enrich_track("t1", track, audio=_FakeAudio())
    assert service._background_tasks

    await service.close()
    assert not service._background_tasks
