"""MusicBrainz metadata enrichment service.

A standalone component that enriches :class:`~subshim.core.models.TrackMetadata`
from the MusicBrainz API. It is not a provider: provider code is untouched.

The enricher is gated by ``Settings.enrichment.enabled``. When disabled it is
never constructed and never called — zero HTTP calls are made.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import httpx

from subshim.core.config import get_settings
from subshim.core.models import TrackMetadata
from subshim.core.storage import TrackIndex

# MusicBrainz search score cutoff. A recording match below this score is
# treated as unresolved: we cannot trust that the recording is the same track,
# so no fields are written. Chosen conservatively (75/100) to avoid
# false-positive enrichment of the wrong recording while still matching the
# common case where title + artist identify the recording precisely.
MATCH_SCORE_CUTOFF = 75

# User-Agent must carry a contact URL (MusicBrainz policy) and the package
# version. Do not copy the provider UA — it has no contact.
USER_AGENT = "Subshim/{version} ( https://github.com/phxrus/subshim )"

BASE_URL = "https://musicbrainz.org/ws/2"

# At most one request per second (MusicBrainz rate limit is per IP).
_MIN_INTERVAL_SECONDS = 1.0

# Explicit sentinel payload cached when a lookup resolves to nothing, so a
# repeated call does not re-hit MusicBrainz. Stored with a shorter TTL than
# positive results.
_NEGATIVE_PAYLOAD = json.dumps({"negative": True})
_NEGATIVE_TTL_SECONDS = 300
_POSITIVE_TTL_SECONDS = 86400


class MusicBrainzEnricher:
    """Enrich track metadata from MusicBrainz.

    Flow per enrichment call:

    1. Search recordings by title + artist (+ album when available).
    2. Pick the best hit at or above :data:`MATCH_SCORE_CUTOFF`.
    3. Look up the recording by MBID to fill recording-level fields.
    4. Look up the artist by MBID (second request) to fill ``artist_genres``.

    All HTTP failures degrade gracefully: the :class:`TrackMetadata` is left
    unchanged and the caller's request never fails.
    """

    def __init__(self, storage: TrackIndex, client: httpx.AsyncClient) -> None:
        self._storage = storage
        self._client = client
        self._version = self._load_version()
        self._lock = asyncio.Lock()
        self._last_request_time: float = 0.0

    @staticmethod
    def _load_version() -> str:
        """Package version for the User-Agent header."""
        from importlib.metadata import version

        try:
            return version("subshim")
        except Exception:  # pragma: no cover - dev installs may lack metadata
            return "0.0.0"

    async def enrich(self, metadata: TrackMetadata) -> TrackMetadata:
        """Enrich ``metadata`` in place and return it.

        No exception propagates: on any failure the metadata is returned as-is
        and the caller's request is not failed.
        """
        settings = get_settings()
        if not settings.enrichment.enabled:
            return metadata

        try:
            return await self._enrich(metadata)
        except Exception:  # noqa: BLE001 - degradation boundary
            return metadata

    async def _enrich(self, metadata: TrackMetadata) -> TrackMetadata:
        mbid = await self._search_recording(
            metadata.title, metadata.artist, metadata.album
        )
        if mbid is None:
            return metadata

        recording = await self._get_json(
            "/recording/" + mbid,
            entity_type="recording",
            external_id=mbid,
        )
        if recording is None:
            return metadata

        self._apply_recording(metadata, recording)

        artist_id = MusicBrainzEnricher._artist_id_from_credit(
            recording.get("artist-credit") or []
        )
        if artist_id is not None:
            artist = await self._get_json(
                "/artist/" + artist_id,
                entity_type="artist",
                external_id=artist_id,
            )
            if artist is not None:
                self._apply_artist(metadata, artist)

        return metadata

    async def _search_recording(
        self, title: str, artist: str, album: str | None
    ) -> str | None:
        """Search recordings and return the best MBID above the cutoff."""
        query = self._build_query(title, artist, album)
        cache_key = f"recording:{query}"
        data = await self._get_json(
            "/recording/",
            params={"query": query, "fmt": "json", "limit": "5"},
            entity_type="recording",
            external_id=cache_key,
        )
        if data is None:
            return None

        best = self._best_hit(data)
        if best is None:
            return None
        return best["id"]  # type: ignore[no-any-return]

    @staticmethod
    def _build_query(title: str, artist: str, album: str | None) -> str:
        parts = [f'recording:"{title}"', f'artist:"{artist}"']
        if album:
            parts.append(f'release:"{album}"')
        return " AND ".join(parts)

    @staticmethod
    def _best_hit(data: dict[str, Any]) -> dict[str, Any] | None:
        recordings = data.get("recordings") or []
        best: dict[str, Any] | None = None
        for rec in recordings:
            score = int(rec.get("score") or 0)
            if score < MATCH_SCORE_CUTOFF:
                continue
            if best is None or score > int(best.get("score") or 0):
                best = rec
        return best

    async def _get_json(
        self,
        path: str,
        *,
        params: dict[str, str] | None = None,
        entity_type: str,
        external_id: str,
    ) -> dict[str, Any] | None:
        """Fetch JSON from MusicBrainz with cache + single bounded retry.

        Returns None on any failure (timeout, 503, rate limit) so the caller
        degrades without failing. Negative results are cached as an explicit
        sentinel with a shorter TTL.
        """
        cached = await self._storage.cache_get("musicbrainz", entity_type, external_id)
        if cached is not None:
            if cached == _NEGATIVE_PAYLOAD:
                return None
            return json.loads(cached)  # type: ignore[no-any-return]

        await self._throttle()
        headers = {"User-Agent": USER_AGENT.format(version=self._version)}
        response = await self._request_once(path, params, headers)
        if response is None:
            # Cache the negative result so we do not retry on the next call.
            await self._storage.cache_set(
                "musicbrainz",
                entity_type,
                external_id,
                _NEGATIVE_PAYLOAD,
                ttl_seconds=_NEGATIVE_TTL_SECONDS,
            )
            return None

        if response.status_code != 200:
            await self._storage.cache_set(
                "musicbrainz",
                entity_type,
                external_id,
                _NEGATIVE_PAYLOAD,
                ttl_seconds=_NEGATIVE_TTL_SECONDS,
            )
            return None

        try:
            data = response.json()
        except ValueError:  # noqa: BLE001 - bad JSON degrades
            await self._storage.cache_set(
                "musicbrainz",
                entity_type,
                external_id,
                _NEGATIVE_PAYLOAD,
                ttl_seconds=_NEGATIVE_TTL_SECONDS,
            )
            return None

        await self._storage.cache_set(
            "musicbrainz",
            entity_type,
            external_id,
            json.dumps(data, ensure_ascii=False),
            ttl_seconds=_POSITIVE_TTL_SECONDS,
        )
        return data  # type: ignore[no-any-return]

    async def _request_once(
        self,
        path: str,
        params: dict[str, str] | None,
        headers: dict[str, str],
    ) -> httpx.Response | None:
        """One GET attempt with one bounded retry on 503.

        Returns None on transport failure or non-200 after retry.
        """
        try:
            response = await self._client.get(
                BASE_URL + path,
                params=params,
                headers=headers,
                timeout=10,
            )
        except Exception:  # noqa: BLE001 - timeout/connect failure degrades
            return None

        if response.status_code == 503:
            # One bounded retry honouring the 503.
            try:
                response = await self._client.get(
                    BASE_URL + path,
                    params=params,
                    headers=headers,
                    timeout=10,
                )
            except Exception:  # noqa: BLE001 - retry failure degrades to the first response
                return None

        if response.status_code != 200:
            return None
        return response

    async def _throttle(self) -> None:
        """Ensure at most one request per second."""
        async with self._lock:
            now = time.monotonic()
            elapsed = now - self._last_request_time
            if elapsed < _MIN_INTERVAL_SECONDS:
                await asyncio.sleep(_MIN_INTERVAL_SECONDS - elapsed)
            self._last_request_time = time.monotonic()

    @staticmethod
    def _apply_recording(metadata: TrackMetadata, recording: dict[str, Any]) -> None:
        metadata.isrc = recording.get("isrc")
        metadata.musicbrainz_trackid = recording.get("id")

        releases = recording.get("releases") or []
        release = releases[0] if releases else {}
        metadata.musicbrainz_albumid = release.get("id")

        release_credit = release.get("artist-credit") or []
        album_artist_id = MusicBrainzEnricher._artist_id_from_credit(release_credit)
        if album_artist_id is not None:
            metadata.musicbrainz_albumartistid = album_artist_id

        metadata.year = recording.get("first-release-year") or release.get(
            "first-release-year"
        )

        artist_credit = recording.get("artist-credit") or []
        artist_id = MusicBrainzEnricher._artist_id_from_credit(artist_credit)
        if artist_id is not None:
            metadata.musicbrainz_artistid = artist_id

    @staticmethod
    def _apply_artist(metadata: TrackMetadata, artist: dict[str, Any]) -> None:
        genres = artist.get("genres") or []
        if genres:
            metadata.artist_genres = [g.get("name") for g in genres if g.get("name")]

    @staticmethod
    def _artist_id_from_credit(credit: list[Any]) -> str | None:
        if not credit:
            return None
        first = credit[0]
        artist = first.get("artist") if isinstance(first, dict) else None
        if isinstance(artist, dict):
            return artist.get("id")
        return None
