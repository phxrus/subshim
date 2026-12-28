"""Enricher plugin contract (ADR-0025).

Enrichers are a separate plugin type from :class:`subshim.core.provider.MusicProvider`.
`MusicProvider` gains no methods or attributes; this module is purely additive.

Surface:

* :class:`AudioSource` — audio access for fingerprinting and analysis enrichers.
* :class:`EnricherProvider` — ABC for enricher plugins.
* :class:`MetadataPatch` — the patch form of :class:`subshim.core.models.TrackMetadata`
  plus the enrichment fields from the ADR-0025 patch-key table.
* :data:`ENRICHER_CAPABILITY_MAP` — maps each enricher feature to ``["enrich"]``.
* :data:`ENRICHER_FEATURES` — frozenset of the eight enricher features.
* :data:`ENRICHER_PATCH_KEYS` — ADR-0025 normative table of patch keys each
  enricher feature may populate.
* :func:`select_enrichers_for_audio` — enrichers applicable for the audio
  available for a track (skips ``requires_audio`` enrichers when audio is
  unavailable).

The eight enricher-only :class:`subshim.core.provider.ProviderFeature` members
(``ACOUSTID``, ``BPM``, ``MOOD``, ``GENRE``, ``ISRC``, ``ARTIST_GENRES``,
``YEAR``, ``MUSICBRAINZ``) live in :mod:`subshim.core.provider`; they are not
in :data:`CAPABILITY_METHOD_MAP` (the ``MusicProvider`` map per ADR-0017), so
a ``MusicProvider`` that declares one of them still fails its existing load
check ("no mapped method").
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Iterable
from dataclasses import field
from typing import Any, ClassVar

from pydantic import BaseModel

from subshim.core.models import Track
from subshim.core.provider import ProviderFeature

__all__ = [
    "AudioSource",
    "ENRICHER_CAPABILITY_MAP",
    "ENRICHER_FEATURES",
    "ENRICHER_PATCH_KEYS",
    "EnricherProvider",
    "MetadataPatch",
    "select_enrichers_for_audio",
]

# Enricher-only features (ADR-0025). Declared in ProviderFeature (core/provider.py)
# but intentionally absent from CAPABILITY_METHOD_MAP: they are enricher
# capabilities, mapped here instead.
ENRICHER_CAPABILITY_MAP: dict[ProviderFeature, list[str]] = {
    ProviderFeature.ACOUSTID: ["enrich"],
    ProviderFeature.BPM: ["enrich"],
    ProviderFeature.MOOD: ["enrich"],
    ProviderFeature.GENRE: ["enrich"],
    ProviderFeature.ISRC: ["enrich"],
    ProviderFeature.ARTIST_GENRES: ["enrich"],
    ProviderFeature.YEAR: ["enrich"],
    ProviderFeature.MUSICBRAINZ: ["enrich"],
}

ENRICHER_FEATURES: frozenset[ProviderFeature] = frozenset(ENRICHER_CAPABILITY_MAP)

# ADR-0025 normative patch-key table: enricher feature -> patch keys.
ENRICHER_PATCH_KEYS: dict[ProviderFeature, frozenset[str]] = {
    ProviderFeature.ACOUSTID: frozenset({"acoustid_id", "acoustid_fingerprint"}),
    ProviderFeature.BPM: frozenset({"bpm"}),
    ProviderFeature.MOOD: frozenset({"mood"}),
    ProviderFeature.GENRE: frozenset({"genre"}),
    ProviderFeature.ISRC: frozenset({"isrc"}),
    ProviderFeature.ARTIST_GENRES: frozenset({"artist_genres"}),
    ProviderFeature.YEAR: frozenset({"year"}),
    ProviderFeature.MUSICBRAINZ: frozenset(
        {
            "musicbrainz_trackid",
            "musicbrainz_albumid",
            "musicbrainz_artistid",
            "musicbrainz_albumartistid",
        }
    ),
}


class AudioSource:
    """Audio access for fingerprinting and analysis enrichers.

    The core supplies an :class:`AudioSource` when it can make a track's audio
    available (a local/downloaded file path, or a stream from the track's
    provider). Metadata-only enrichers ignore it.
    """

    track_id: str
    local_path: str | None
    content_type: str | None

    async def open_stream(self) -> AsyncIterator[bytes]:
        """Yield the track's audio bytes.

        Subclasses implement this to open the audio stream for fingerprinting
        or analysis. The base implementation yields nothing.
        """
        if False:  # pragma: no cover - abstract hook, body never runs
            yield b""
        return
        yield  # pragma: no cover - makes this a generator function


class MetadataPatch(BaseModel):
    """Patch form of :class:`subshim.core.models.TrackMetadata`.

    Carries the same fields as :class:`TrackMetadata`, all optional/unset by
    default, plus the four enrichment fields from the ADR-0025 patch-key table
    (``bpm``, ``mood``, ``acoustid_id``, ``acoustid_fingerprint``). Only fields
    the enricher supplies are populated; absent or ``None`` fields mean "no
    value" and never clear an existing value.
    """

    title: str | None = None
    artist: str | None = None
    album: str | None = None
    album_artist: str | None = None
    duration_seconds: int | None = None
    track_number: int | None = None
    total_tracks: int | None = None
    disc_number: int | None = None
    total_discs: int | None = None
    year: int | None = None
    genre: str | None = None
    artist_genres: list[str] | None = None
    isrc: str | None = None
    explicit: bool | None = None
    cover_url: str | None = None
    composer: str | None = None
    lyricist: str | None = None
    conductor: str | None = None
    bpm: int | None = None
    mood: str | None = None
    comment: str | None = None
    musicbrainz_trackid: str | None = None
    musicbrainz_albumid: str | None = None
    musicbrainz_artistid: str | None = None
    musicbrainz_albumartistid: str | None = None
    acoustid_fingerprint: str | None = None
    acoustid_id: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class EnricherProvider(ABC):
    """Base contract for enricher plugins.

    Not a subclass of :class:`subshim.core.provider.MusicProvider`.
    """

    # Provider identifier (unique).
    id: ClassVar[str]
    # Human-readable name.
    name: ClassVar[str]

    # Features this enricher supplies, drawn from ENRICHER_FEATURES.
    capabilities: ClassVar[frozenset[ProviderFeature]]

    # Lower number wins; default 100. Operator config may override.
    priority: ClassVar[int] = 100
    # When true the core serializes calls to this enricher and backs off on
    # rate-limit responses; declared by the plugin, not set in config.
    rate_limited: ClassVar[bool] = False
    # Freshness window for enriched values, default 90 days.
    refresh_interval_seconds: ClassVar[int] = 90 * 24 * 60 * 60
    # When true the core skips this enricher for tracks it cannot supply audio
    # for rather than failing.
    requires_audio: ClassVar[bool] = False

    @abstractmethod
    async def enrich(
        self,
        track: Track,
        *,
        audio: AudioSource | None = None,
    ) -> MetadataPatch:
        """Return a metadata patch for ``track`` (not a mutated track).

        Must not mutate ``track``. ``audio`` is supplied by the core when it
        can make the track's audio available; metadata-only enrichers ignore it.
        """

    async def close(self) -> None:  # noqa: B027 - optional no-op hook by design
        """Close connections/resources. Called on shutdown."""


def check_enricher_capabilities(cls: type[EnricherProvider]) -> None:
    """Validate an enricher's declared capabilities.

    Rejects:

    * a missing or non-``frozenset`` ``capabilities`` attribute;
    * an empty capability set;
    * an unknown feature (not a :class:`ProviderFeature` member);
    * a provider-only feature (not in :data:`ENRICHER_FEATURES`);
    * a declared enricher feature whose mapped method (``enrich``) is not
      implemented on the enricher class itself.

    Raises :class:`AssertionError` naming the enricher and the problem.
    """
    name = getattr(cls, "id", cls.__name__)
    capabilities = getattr(cls, "capabilities", None)
    if capabilities is None:
        raise AssertionError(
            f"{name}: enricher does not declare 'capabilities' class attribute"
        )
    if not isinstance(capabilities, frozenset):
        raise AssertionError(
            f"{name}: 'capabilities' must be frozenset[ProviderFeature], "
            f"got {type(capabilities).__name__}"
        )
    if not capabilities:
        raise AssertionError(f"{name}: enricher declares empty capabilities")
    for cap in capabilities:
        if not isinstance(cap, ProviderFeature):
            raise AssertionError(
                f"{name}: capability {cap!r} is not a ProviderFeature member"
            )
        if cap not in ENRICHER_FEATURES:
            raise AssertionError(
                f"{name}: capability {cap.value} is not an enricher feature "
                f"(declared enricher features are "
                f"{sorted(c.value for c in ENRICHER_FEATURES)})"
            )
        method_names = ENRICHER_CAPABILITY_MAP[cap]
        if not method_names:
            raise AssertionError(
                f"{name}: capability {cap.value} has no mapped method in "
                "ENRICHER_CAPABILITY_MAP"
            )
        missing = [mn for mn in method_names if mn not in cls.__dict__]
        if missing:
            raise AssertionError(
                f"{name}: declared capability {cap.value} requires method(s) "
                f"{missing!r}, but enricher does not implement them"
            )


def select_enrichers_for_audio[E: EnricherProvider](
    enrichers: Iterable[E], audio: AudioSource | None
) -> list[E]:
    """Return the enrichers applicable to the audio available for a track.

    A ``requires_audio = True`` enricher is skipped when ``audio`` is ``None``
    (the core skips it instead of calling it without audio); when audio is
    available, every enricher applies.
    """
    if audio is not None:
        return list(enrichers)
    return [
        enricher
        for enricher in enrichers
        if not getattr(enricher, "requires_audio", False)
    ]
