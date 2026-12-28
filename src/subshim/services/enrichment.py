"""Enrichment patch validation and merge helpers (ADR-0025).

Shared pure helpers used by the enrichment runner and service to validate
enricher patches against declared capabilities and persist merged values in
``Track.extra["enrichment"]``. The built-in MusicBrainz provider lives in
:mod:`subshim.enrichers.musicbrainz`.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import structlog

from subshim.core.enricher import (
    ENRICHER_PATCH_KEYS as ENRICHER_PATCH_KEYS,
)
from subshim.core.enricher import MetadataPatch
from subshim.core.provider import ProviderFeature

logger = structlog.get_logger(__name__)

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
    "isrc",
    "artist_genres",
    "year",
    "musicbrainz_trackid",
    "musicbrainz_albumid",
    "musicbrainz_artistid",
    "musicbrainz_albumartistid",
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
