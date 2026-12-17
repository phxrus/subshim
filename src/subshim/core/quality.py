"""Per-provider track quality and the one common comparison.

A provider reports what it honestly has: a local file knows its bitrate,
codec and container, while an upstream such as Yandex names a quality
(``MP3_320``). Both become a :class:`TrackQuality` and are compared against
the configured threshold here, so no command re-implements "below the
threshold" as its own string compare.
"""

from __future__ import annotations

from dataclasses import dataclass

#: Lossless codecs a provider can report: any of them outranks every lossy one.
LOSSLESS_CODECS: frozenset[str] = frozenset(
    {"flac", "alac", "ape", "wav", "aiff", "dsd", "wv", "tta"}
)

#: Named qualities we actually see, as provider names rather than numbers: the
#: Yandex ladder plus the generic lossless name. Value is (lossless, kbps).
_NAMED_QUALITIES: dict[str, tuple[bool, int]] = {
    "AAC_64": (False, 64),
    "AAC_192": (False, 192),
    "AAC_256": (False, 256),
    "MP3_128": (False, 128),
    "MP3_192": (False, 192),
    "MP3_256": (False, 256),
    "MP3_320": (False, 320),
    "FLAC": (True, 0),
    "LOSSLESS": (True, 0),
}

QUALITY_NAMES: frozenset[str] = frozenset(_NAMED_QUALITIES)


def quality_rank(name: str) -> tuple[int, int] | None:
    """Return the position of a named quality in the common total order.

    ``None`` means the name is unknown, so it compares as "not a candidate"
    and never as "worse than everything".
    """
    entry = _NAMED_QUALITIES.get(name.strip().upper())
    if entry is None:
        return None
    lossless, kbps = entry
    return (1, 0) if lossless else (0, kbps * 1000)


@dataclass(frozen=True, slots=True)
class TrackQuality:
    """What one provider can honestly report about a track's audio.

    A missing field means "not reported", never "worst": a provider that knows
    only a codec does not turn into a stream of upgrade candidates.
    """

    bitrate: int | None = None  # bits per second
    codec: str | None = None
    container: str | None = None

    @property
    def is_lossless(self) -> bool:
        """True when the reported codec is lossless."""
        return self.codec is not None and self.codec.lower() in LOSSLESS_CODECS

    def rank(self) -> tuple[int, int] | None:
        """Return the comparable key, or ``None`` when nothing was reported."""
        if self.is_lossless:
            return (1, self.bitrate or 0)
        if not self.bitrate:
            return None
        return (0, self.bitrate)

    @classmethod
    def from_quality_name(cls, name: str) -> TrackQuality:
        """Translate a provider quality name into a descriptor at its boundary.

        An upstream that reports ``MP3_320`` hands over a descriptor here and
        the comparison stays in core; an unknown name becomes unreported.
        """
        rank = quality_rank(name)
        if rank is None:
            return cls()
        lossless, bits = rank
        if lossless:
            return cls(codec="flac")
        return cls(bitrate=bits, codec=name.strip().split("_", 1)[0].lower())


def is_upgrade_candidate(quality: TrackQuality, threshold: str | None) -> bool:
    """Return True when the track ranks strictly below the threshold.

    A candidate is never an automatic action: 3.2.3 keeps the explicit
    ``--apply``. An unset threshold yields no candidates at all, and an unknown
    or unreported quality on either side is not a candidate, so a provider that
    reports nothing cannot flood an upgrade list.
    """
    if threshold is None:
        return False
    limit = quality_rank(threshold)
    rank = quality.rank()
    if limit is None or rank is None:
        return False
    return rank < limit
