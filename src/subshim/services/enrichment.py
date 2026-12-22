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
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import structlog

from subshim.core.config import get_settings
from subshim.core.enricher import MetadataPatch
from subshim.core.models import TrackMetadata
from subshim.core.provider import ProviderFeature
from subshim.core.storage import TrackIndex

logger = structlog.get_logger(__name__)

# ADR-0025 normative patch-key table: enricher feature -> patch keys.
ENRICHER_PATCH_KEYS: dict[ProviderFeature, frozenset[str]] = {
    ProviderFeature.ACOUSTID: frozenset({"acoustid_id", "acoustid_fingerprint"}),
    ProviderFeature.BPM: frozenset({"bpm"}),
    ProviderFeature.MOOD: frozenset({"mood"}),
    ProviderFeature.GENRE: frozenset({"genre"}),
}

# Reverse map: patch field -> enricher feature.
FIELD_TO_FEATURE: dict[str, ProviderFeature] = {
    field: feature
    for feature, fields in ENRICHER_PATCH_KEYS.items()
    for field in fields
}

# Canonical patch field names (ADR-0025).
PATCH_FIELDS = (
    "acoustid_id",
    "acoustid_fingerprint",
    "bpm",
    "mood",
    "genre",
)

ENRICHMENT_SCHEMA_VERSION = 1
ENRICHMENT_KEY = "enrichment"


def _is_json_compatible(value: Any) -> bool:
    """Return True if ``value`` is JSON-compatible (scalar, list, dict, None)."""
    if value is None:
        return True
    if isinstance(value, (str, int, float, bool)):
        return True
    if isinstance(value, list):
        return all(_is_json_compatible(item) for item in value)
    if isinstance(value, dict):
        return all(
            isinstance(k, str) and _is_json_compatible(v) for k, v in value.items()
        )
    return False


def validate_patch(
    patch: MetadataPatch, allowed_features: frozenset[ProviderFeature]
) -> dict[str, Any]:
    """Validate a :class:`MetadataPatch` and return its field dict.

    Only patch keys mapped to the enricher's declared capabilities (ADR-0025
    table) are kept. None values mean "no value" and are dropped. Malformed
    or out-of-scope keys are logged and rejected, never raised into the
    request path.

    Returns a normalized dict of field name -> JSON-compatible value.
    """
    fields: dict[str, Any] = {}
    patch_data = patch.model_dump(exclude_none=False, exclude={"extra"})

    for field, value in patch_data.items():
        feature = FIELD_TO_FEATURE.get(field)
        if feature is None:
            # Not an ADR-0025 enrichment field (e.g. title, bpm outside scope).
            logger.debug("enrichment patch field out of scope", field=field)
            continue
        if feature not in allowed_features:
            logger.debug(
                "enrichment patch field not declared by enricher",
                field=field,
                feature=feature.value,
                enricher_id=getattr(patch, "id", None),
            )
            continue
        if value is None:
            # None means "no value": never clears an existing field.
            continue
        if not _is_json_compatible(value):
            logger.warning(
                "enrichment patch value malformed, dropping",
                field=field,
                value=type(value).__name__,
            )
            continue
        fields[field] = value

    return fields


def merge_candidates(
    candidates: list[tuple[str, int, bool, Any]],
) -> tuple[Any, str | None]:
    """Pure helper: pick the winning value among candidate enrichers.

    Each candidate is ``(enricher_id, priority, fresh, value)`` where
    ``fresh`` is True when the value came from a successful current enrich
    run (stale cached values are ``fresh=False``). For each feature
    independently the fresh value from the highest-priority enricher
    (lowest priority number, then lowest id) wins; lower-priority enrichers
    only fill a field when no fresh higher-priority value exists, and never
    overwrite a fresh higher-priority value. Stale candidates are only
    considered when no fresh candidate supplies a value.

    Returns ``(winning_value, winning_enricher_id)`` or ``(None, None)`` when
    no candidate has a value.
    """
    fresh = [c for c in candidates if c[2] and c[3] is not None]
    stale = [c for c in candidates if not c[2] and c[3] is not None]

    def best(group: list[tuple[str, int, bool, Any]]) -> tuple[Any, str | None] | None:
        if not group:
            return None
        winner = min(group, key=lambda c: (c[1], c[0]))
        return winner[3], winner[0]

    result = best(fresh) or best(stale)
    if result is None:
        return None, None
    return result


def _utc_iso(dt: datetime) -> str:
    """Return an ISO-8601 UTC timestamp with a trailing Z."""
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def merge_patch(
    existing_enrichment: dict[str, Any] | None,
    patch_fields: dict[str, Any],
    *,
    enricher_id: str,
    capability_feature: ProviderFeature,
    now: datetime,
    refresh_interval_seconds: int,
) -> dict[str, Any]:
    """Merge one enricher's validated patch fields into an enrichment dict.

    Writes the ADR-0025 schema exactly:

        extra["enrichment"] = {
            "version": 1,
            "fields": {field: value, ...},
            "sources": {
                field: {
                    "enricher": enricher_id,
                    "enriched_at": enriched_at,
                    "refresh_after": refresh_after,
                }
            },
        }

    Per-feature priority merge: within ``patch_fields`` (a single feature's
    fields), each field's fresh value wins if no fresh higher-priority value
    exists; the caller is responsible for priority ordering across enrichers
    (see :func:`merge_candidates`). This function never touches other
    ``extra`` keys, never writes provider-owned keys, and keeps ``version=1``.
    """
    enriched_at = _utc_iso(now)
    refresh_after = _utc_iso(now + timedelta(seconds=refresh_interval_seconds))

    enrichment: dict[str, Any] = {}
    if existing_enrichment is not None:
        enrichment = dict(existing_enrichment)

    fields = dict(enrichment.get("fields", {})) if enrichment.get("fields") else {}
    sources = dict(enrichment.get("sources", {})) if enrichment.get("sources") else {}

    allowed_keys = ENRICHER_PATCH_KEYS.get(capability_feature, frozenset())
    for field, value in patch_fields.items():
        if field not in allowed_keys:
            logger.debug(
                "enrichment field not mapped to capability feature, skipping",
                field=field,
                feature=capability_feature.value,
                enricher_id=enricher_id,
            )
            continue
        fields[field] = value
        sources[field] = {
            "enricher": enricher_id,
            "enriched_at": enriched_at,
            "refresh_after": refresh_after,
        }

    enrichment["version"] = ENRICHMENT_SCHEMA_VERSION
    enrichment["fields"] = fields
    enrichment["sources"] = sources
    return enrichment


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
