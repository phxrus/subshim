"""Built-in MusicBrainz enricher (ADR-0025).

Metadata-only :class:`~subshim.core.enricher.EnricherProvider` that looks up
recording, release, and artist metadata on MusicBrainz. It ships with core and
is registered by :class:`~subshim.core.enricher_registry.EnricherCandidateRegistry`
as a built-in (not as a ``subshim.enrichers`` entry point), so plugin
conformance stays provider-only unless an external enricher is installed.
"""

from __future__ import annotations

import asyncio
import importlib.metadata
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import structlog

from subshim.core.enricher import AudioSource, EnricherProvider, MetadataPatch
from subshim.core.models import Track
from subshim.core.negative_cache import NegativeTTLCache
from subshim.core.provider import ProviderFeature

logger = structlog.get_logger(__name__)

MATCH_SCORE_CUTOFF = 75
BASE_URL = "https://musicbrainz.org/ws/2"
USER_AGENT_TEMPLATE = "Subshim/{version} ( https://github.com/phxrus/subshim )"
DEFAULT_MIN_INTERVAL_SECONDS = 1.0
DEFAULT_NEGATIVE_TTL_SECONDS = 300.0
REQUEST_TIMEOUT_SECONDS = 10.0


class RateLimitError(RuntimeError):
    """MusicBrainz returned HTTP 429; the core runner backs off on this."""

    def __init__(self, retry_after: float | None = None) -> None:
        self.retry_after = retry_after
        suffix = f", Retry-After={retry_after:g}s" if retry_after is not None else ""
        super().__init__(f"MusicBrainz rate limit (429){suffix}")


def _load_version() -> str:
    """Package version for the User-Agent header."""
    try:
        return importlib.metadata.version("subshim")
    except importlib.metadata.PackageNotFoundError:
        return "0.0.0"


def _parse_retry_after(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        seconds = float(value.strip())
    except ValueError:
        return None
    return seconds if seconds >= 0 else None


def _coerce_year(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.isdigit():
            parsed = int(stripped)
            return parsed if parsed > 0 else None
    return None


def _non_empty_str(value: Any) -> str | None:
    if isinstance(value, str) and value:
        return value
    return None


class MusicBrainzEnricher(EnricherProvider):
    """Enrich track metadata from the MusicBrainz web service.

    Flow per call:

    1. Search recordings by title + artist (+ album when available).
    2. Pick the best hit at or above :data:`MATCH_SCORE_CUTOFF`.
    3. Look up the recording by MBID to fill recording/release fields.
    4. Look up the artist by MBID to fill ``artist_genres``.

    Requests are throttled to at most one per second. Misses and non-429
    lookup failures are negative-cached for 300 seconds. Timeout, transport,
    HTTP (non-429), and parse failures degrade to an empty patch; HTTP 429
    raises :class:`RateLimitError` so the core runner applies its backoff.
    """

    id = "musicbrainz"
    name = "MusicBrainz"
    capabilities = frozenset(
        {
            ProviderFeature.ISRC,
            ProviderFeature.ARTIST_GENRES,
            ProviderFeature.YEAR,
            ProviderFeature.MUSICBRAINZ,
        }
    )
    priority = 100
    rate_limited = True
    refresh_interval_seconds = 90 * 24 * 60 * 60
    requires_audio = False

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        min_interval_seconds: float = DEFAULT_MIN_INTERVAL_SECONDS,
        negative_ttl_seconds: float = DEFAULT_NEGATIVE_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._client = client
        self._transport = transport
        self._owns_client = client is None
        self._min_interval_seconds = float(min_interval_seconds)
        self._clock = clock
        self._sleep = sleep or asyncio.sleep
        self._lock = asyncio.Lock()
        self._last_request_time: float | None = None
        self._negative = NegativeTTLCache(
            ttl_seconds=negative_ttl_seconds,
            clock=clock,
        )
        self._version = _load_version()

    async def enrich(
        self,
        track: Track,
        *,
        audio: AudioSource | None = None,
    ) -> MetadataPatch:
        del audio  # metadata-only enricher
        title = _non_empty_str(track.title)
        artist = _non_empty_str(track.artist)
        if title is None or artist is None:
            return MetadataPatch()

        patch = MetadataPatch()
        mbid = await self._search_recording(title, artist, track.album)
        if mbid is None:
            return patch

        recording = await self._get_json(
            "/recording/" + mbid,
            cache_key=f"recording:{mbid}",
        )
        if recording is None:
            return patch

        self._apply_recording(patch, recording)
        if patch.musicbrainz_trackid is None:
            patch.musicbrainz_trackid = mbid

        artist_credit = recording.get("artist-credit")
        artist_id = (
            self._artist_id_from_credit(artist_credit)
            if isinstance(artist_credit, list)
            else None
        )
        if artist_id is not None:
            artist_data = await self._get_json(
                "/artist/" + artist_id,
                cache_key=f"artist:{artist_id}",
            )
            if artist_data is not None:
                self._apply_artist(patch, artist_data)

        return patch

    async def close(self) -> None:
        """Close the HTTP client if this provider created it (idempotent)."""
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None

    # ------------------------------------------------------------------ #
    # HTTP
    # ------------------------------------------------------------------ #

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                transport=self._transport,
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
        return self._client

    async def _search_recording(
        self, title: str, artist: str, album: str | None
    ) -> str | None:
        query = self._build_query(title, artist, album)
        cache_key = f"search:{query}"
        data = await self._get_json(
            "/recording/",
            params={"query": query, "fmt": "json", "limit": "5"},
            cache_key=cache_key,
        )
        if data is None:
            return None
        best = self._best_hit(data)
        if best is None:
            self._negative.set(cache_key)
            return None
        mbid = _non_empty_str(best.get("id"))
        if mbid is None:
            self._negative.set(cache_key)
        return mbid

    @staticmethod
    def _build_query(title: str, artist: str, album: str | None) -> str:
        parts = [f'recording:"{title}"', f'artist:"{artist}"']
        if album:
            parts.append(f'release:"{album}"')
        return " AND ".join(parts)

    @staticmethod
    def _best_hit(data: dict[str, Any]) -> dict[str, Any] | None:
        recordings = data.get("recordings")
        if not isinstance(recordings, list):
            return None
        best: dict[str, Any] | None = None
        best_score = 0
        for rec in recordings:
            if not isinstance(rec, dict):
                continue
            try:
                score = int(rec.get("score") or 0)
            except (TypeError, ValueError):
                continue
            if score < MATCH_SCORE_CUTOFF:
                continue
            if best is None or score > best_score:
                best = rec
                best_score = score
        return best

    async def _get_json(
        self,
        path: str,
        *,
        params: dict[str, str] | None = None,
        cache_key: str,
    ) -> dict[str, Any] | None:
        if self._negative.get(cache_key):
            logger.debug("musicbrainz negative cache hit", key=cache_key)
            return None

        response = await self._request_with_retry(path, params)
        if response is None:
            self._negative.set(cache_key)
            return None

        if response.status_code == 429:
            raise RateLimitError(
                _parse_retry_after(response.headers.get("Retry-After"))
            )

        if response.status_code != 200:
            logger.warning(
                "musicbrainz request failed",
                path=path,
                status_code=response.status_code,
            )
            self._negative.set(cache_key)
            return None

        try:
            data = response.json()
        except ValueError as exc:
            logger.warning(
                "musicbrainz response parse failed", path=path, error=str(exc)
            )
            self._negative.set(cache_key)
            return None
        if not isinstance(data, dict):
            logger.warning("musicbrainz response malformed", path=path)
            self._negative.set(cache_key)
            return None
        return data

    async def _request_with_retry(
        self,
        path: str,
        params: dict[str, str] | None,
    ) -> httpx.Response | None:
        """GET with the 1 req/s throttle and one bounded retry on 503."""
        client = self._get_client()
        headers = {
            "User-Agent": USER_AGENT_TEMPLATE.format(version=self._version),
            "Accept": "application/json",
        }
        response: httpx.Response | None = None
        for attempt in range(2):
            await self._throttle()
            try:
                response = await client.get(
                    BASE_URL + path,
                    params=params,
                    headers=headers,
                    timeout=REQUEST_TIMEOUT_SECONDS,
                )
            except httpx.HTTPError as exc:
                logger.warning(
                    "musicbrainz request error",
                    path=path,
                    error=str(exc),
                    attempt=attempt + 1,
                )
                return None
            if response.status_code == 503 and attempt == 0:
                logger.info("musicbrainz 503, retrying once", path=path)
                continue
            return response
        return response

    async def _throttle(self) -> None:
        """Ensure at most one request per ``min_interval_seconds``."""
        if self._min_interval_seconds <= 0:
            return
        async with self._lock:
            now = self._clock()
            if self._last_request_time is not None:
                elapsed = now - self._last_request_time
                if elapsed < self._min_interval_seconds:
                    await self._sleep(self._min_interval_seconds - elapsed)
                    now = self._clock()
            self._last_request_time = now

    # ------------------------------------------------------------------ #
    # Patch building
    # ------------------------------------------------------------------ #

    @staticmethod
    def _apply_recording(patch: MetadataPatch, recording: dict[str, Any]) -> None:
        isrc = _non_empty_str(recording.get("isrc"))
        if isrc is not None:
            patch.isrc = isrc

        track_id = _non_empty_str(recording.get("id"))
        if track_id is not None:
            patch.musicbrainz_trackid = track_id

        releases = recording.get("releases")
        release: dict[str, Any] = {}
        if isinstance(releases, list) and releases and isinstance(releases[0], dict):
            release = releases[0]

        album_id = _non_empty_str(release.get("id"))
        if album_id is not None:
            patch.musicbrainz_albumid = album_id

        release_credit = release.get("artist-credit")
        if isinstance(release_credit, list):
            album_artist_id = MusicBrainzEnricher._artist_id_from_credit(release_credit)
            if album_artist_id is not None:
                patch.musicbrainz_albumartistid = album_artist_id

        year = _coerce_year(recording.get("first-release-year"))
        if year is None:
            year = _coerce_year(release.get("first-release-year"))
        if year is not None:
            patch.year = year

        artist_credit = recording.get("artist-credit")
        if isinstance(artist_credit, list):
            artist_id = MusicBrainzEnricher._artist_id_from_credit(artist_credit)
            if artist_id is not None:
                patch.musicbrainz_artistid = artist_id

    @staticmethod
    def _apply_artist(patch: MetadataPatch, artist: dict[str, Any]) -> None:
        genres = artist.get("genres")
        if not isinstance(genres, list):
            return
        names = [
            name
            for item in genres
            if isinstance(item, dict)
            and (name := _non_empty_str(item.get("name"))) is not None
        ]
        if names:
            patch.artist_genres = names

    @staticmethod
    def _artist_id_from_credit(credit: list[Any]) -> str | None:
        if not credit:
            return None
        first = credit[0]
        artist = first.get("artist") if isinstance(first, dict) else None
        if isinstance(artist, dict):
            return _non_empty_str(artist.get("id"))
        return None
