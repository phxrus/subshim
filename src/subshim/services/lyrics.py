"""LRC parsing and LRCLIB result selection; HTTP lives in ``adapters.lrclib``."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Protocol

from subshim.core.models import Track

_STAMP = re.compile(r"^\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
_METADATA = re.compile(
    r"(?:[ \t]*\[(?:ar|ti|al|by|offset|length|re|ve):[^\]]*\][ \t]*)+",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ParsedLine:
    """One lyric line; ``start`` is milliseconds for synced lyrics."""

    value: str
    start: int | None = None


@dataclass(frozen=True)
class LyricsResult:
    """Parsed lyrics returned by LRCLIB."""

    synced: bool
    lines: list[ParsedLine]
    artist: str | None = None
    artist_provided: bool = False


class LyricsFetcher(Protocol):
    """Port for the LRCLIB adapter; the service never sees HTTP types."""

    async def fetch(self, track: Track) -> dict[str, Any] | None: ...

    async def aclose(self) -> None: ...


def _fraction_to_ms(fraction: str | None) -> int:
    if not fraction:
        return 0
    return int(fraction.ljust(3, "0")[:3])


def parse_lrc(text: str) -> list[ParsedLine]:
    """Parse LRC text into ``(value, start)`` lines in ascending start order.

    Every timestamp on a line emits its own entry; metadata tags and untimed
    lines are skipped, and exact duplicate entries are collapsed.
    """
    lines: list[ParsedLine] = []
    seen: set[tuple[int, str]] = set()
    for raw in text.splitlines():
        rest = raw
        starts: list[int] = []
        while (match := _STAMP.match(rest)) is not None:
            minutes, seconds, fraction = match.groups()
            start = (int(minutes) * 60 + int(seconds)) * 1000 + _fraction_to_ms(
                fraction
            )
            starts.append(start)
            rest = rest[match.end() :].lstrip()
        value = _METADATA.sub(" ", rest).strip()
        if not starts or not value:
            continue
        for start in dict.fromkeys(starts):
            if (start, value) in seen:
                continue
            seen.add((start, value))
            lines.append(ParsedLine(value=value, start=start))
    lines.sort(key=lambda line: line.start or 0)
    return lines


class LyricsService:
    """Turn a track into parsed lyrics via an injected LRCLIB port."""

    def __init__(self, fetcher: LyricsFetcher) -> None:
        self._fetcher = fetcher

    async def aclose(self) -> None:
        await self._fetcher.aclose()

    async def fetch(self, track: Track) -> LyricsResult | None:
        payload = await self._fetcher.fetch(track)
        if payload is None:
            return None

        artist = payload.get("artistName")
        if artist is not None and not isinstance(artist, str):
            artist = None

        synced_text = payload.get("syncedLyrics")
        if isinstance(synced_text, str) and synced_text.strip():
            synced_lines = parse_lrc(synced_text)
            if synced_lines:
                return LyricsResult(
                    synced=True,
                    lines=synced_lines,
                    artist=artist,
                    artist_provided="artistName" in payload,
                )

        plain_text = payload.get("plainLyrics")
        if isinstance(plain_text, str) and plain_text.strip():
            plain_lines = [
                ParsedLine(value=line.strip())
                for line in plain_text.splitlines()
                if line.strip()
            ]
            return LyricsResult(
                synced=False,
                lines=plain_lines,
                artist=artist,
                artist_provided="artistName" in payload,
            )

        return None
