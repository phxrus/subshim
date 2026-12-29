"""Read consumer-visible values from ``Track.extra["enrichment"]`` (ADR-0025).

Tag writing and Subsonic response mapping consume enrichment data only from
this reserved namespace. The wrapper is validated defensively: absent,
invalid, or partially malformed data yields no values instead of raising into
the request or download path.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

ENRICHMENT_KEY = "enrichment"
ENRICHMENT_SCHEMA_VERSION = 1


@dataclass(frozen=True, slots=True)
class EnrichmentValues:
    """Validated enrichment values exposed to tag and Subsonic consumers."""

    musicbrainz_trackid: str | None = None
    musicbrainz_albumid: str | None = None
    isrc: str | None = None
    year: int | None = None
    artist_genres: tuple[str, ...] = ()

    @property
    def has_tag_values(self) -> bool:
        """Whether any enrichment field consumed by the tag writer is present."""
        return bool(
            self.musicbrainz_trackid
            or self.musicbrainz_albumid
            or self.isrc
            or self.year is not None
            or self.artist_genres
        )

    @property
    def has_subsonic_values(self) -> bool:
        """Whether any enrichment field consumed by Subsonic mapping is present."""
        return bool(self.musicbrainz_trackid or self.isrc or self.artist_genres)


def _text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _year(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _genres(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    cleaned: list[str] = []
    for item in value:
        text = _text(item)
        if text is not None:
            cleaned.append(text)
    return tuple(cleaned)


def read_enrichment_values(extra: Any) -> EnrichmentValues:
    """Return validated consumer values from ``extra["enrichment"]``.

    The schema version, ``fields`` map, and ``sources`` map are validated per
    ADR-0025. Malformed individual field values are ignored while other valid
    fields remain usable, so partial enrichment never breaks consumers.
    """
    if not isinstance(extra, dict):
        return EnrichmentValues()
    payload = extra.get(ENRICHMENT_KEY)
    if not isinstance(payload, dict):
        return EnrichmentValues()
    version = payload.get("version")
    if (
        isinstance(version, bool)
        or not isinstance(version, int)
        or version != ENRICHMENT_SCHEMA_VERSION
    ):
        return EnrichmentValues()
    fields = payload.get("fields")
    sources = payload.get("sources")
    if not isinstance(fields, dict) or not isinstance(sources, dict):
        return EnrichmentValues()
    if not all(isinstance(source, dict) for source in sources.values()):
        return EnrichmentValues()

    return EnrichmentValues(
        musicbrainz_trackid=_text(fields.get("musicbrainz_trackid")),
        musicbrainz_albumid=_text(fields.get("musicbrainz_albumid")),
        isrc=_text(fields.get("isrc")),
        year=_year(fields.get("year")),
        artist_genres=_genres(fields.get("artist_genres")),
    )
