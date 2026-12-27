"""LRC parsing and LRCLIB result selection; HTTP lives in ``adapters.lrclib``."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Protocol

from subshim.core.models import Track
from subshim.services.negative_cache import NegativeTTLCache

_STAMP = re.compile(r"^\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
_METADATA = re.compile(
    r"(?:[ \t]*\[(?:ar|ti|al|by|offset|length|re|ve):[^\]]*\][ \t]*)+",
    re.IGNORECASE,
)

_YEAR = r"(?:19|20)\d{2}"
_QUALITY = r"(?:hd|hq|4k|1080p|720p)"
_REMASTER = (
    rf"(?:(?:digital(?:ly)?\s+)?remaster(?:ed)?(?:\s+{_YEAR})?"
    rf"|{_YEAR}\s+remaster(?:ed)?)"
)
_AUDIO_VIDEO = r"(?:official\s+)?(?:(?:music|lyric)\s+video|video|audio)"
_TITLE_SUFFIX_MARKER = (
    rf"(?:{_REMASTER}(?:\s+{_QUALITY})?"
    rf"|{_AUDIO_VIDEO}(?:\s+{_QUALITY})?|{_QUALITY})"
)
_TRAILING_TITLE_SUFFIX = re.compile(
    rf"(?:\s*(?:\[\s*{_TITLE_SUFFIX_MARKER}\s*\]|\(\s*{_TITLE_SUFFIX_MARKER}\s*\))"
    rf"|(?:\s+[-–—]\s*|\s*[-–—]\s+){_TITLE_SUFFIX_MARKER}"
    rf"|\s+{_TITLE_SUFFIX_MARKER})\Z",
    re.IGNORECASE,
)


def clean_title(title: str) -> str:
    """Strip trailing non-title markers such as ``[Official Audio]``.

    Only known suffix markers are removed, in bracket, parenthetical,
    trailing-dash, or bare trailing form; a title that consists solely of a
    marker (for example a song named ``Audio``) is left unchanged.
    """
    cleaned = title.strip()
    while True:
        match = _TRAILING_TITLE_SUFFIX.search(cleaned)
        if match is None:
            break
        base = cleaned[: match.start()].rstrip()
        if not base:
            break
        cleaned = base
    return cleaned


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


def escape_au_tag(artist: str) -> str:
    """Sanitize an artist string for safe embedding in an ``[au:...]`` LRC tag.

    Strips control characters (including ``\r``, ``\n``) and ``]`` so the tag
    can never span multiple lines or be closed early by the artist string
    itself. The result is always a single line with no raw newlines.
    """
    return "".join(ch for ch in artist if ch != "]" and ord(ch) >= 0x20)


def render_lrc(result: LyricsResult) -> str:
    """Render parsed lyrics as LRC text.

    Synced lines carry stamps that LRCLIB returned; plain lyrics are left as
    plain lines so no timestamps are invented. When LRCLIB gives an artist,
    emit an ``[au:...]`` metadata tag at the top.
    """
    rendered: list[str] = []
    if result.artist:
        rendered.append(f"[au:{escape_au_tag(result.artist)}]")
    if not result.synced:
        rendered.extend(line.value for line in result.lines)
        return "\n".join(rendered) + "\n"
    for line in result.lines:
        start = line.start or 0
        minutes, remainder = divmod(start, 60_000)
        seconds, millis = divmod(remainder, 1000)
        rendered.append(
            f"[{minutes:02d}:{seconds:02d}.{millis // 10:02d}] {line.value}"
        )
    return "\n".join(rendered) + "\n"


def lyrics_plain_text(result: LyricsResult) -> str | None:
    """Join line texts for tag embedding; ``None`` when there are no lines."""
    text = "\n".join(line.value for line in result.lines)
    return text if text else None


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


def lyrics_from_text(text: str) -> LyricsResult | None:
    """Parse a sidecar ``.lrc`` file's text into structured lyrics.

    Synced stamped lines win; when parsing yields nothing, fall back to plain
    per-line text (blank lines and metadata-only lines skipped). Returns
    ``None`` when the text has no usable lines at all.
    """
    synced = parse_lrc(text)
    if synced:
        return LyricsResult(synced=True, lines=synced)
    plain = [
        ParsedLine(value=line.strip())
        for line in text.splitlines()
        if line.strip() and not line.strip().startswith("[")
    ]
    if plain:
        return LyricsResult(synced=False, lines=plain)
    return None


class LyricsService:
    """Turn a track into parsed lyrics via an injected LRCLIB port."""

    def __init__(
        self,
        fetcher: LyricsFetcher,
        *,
        miss_cache: NegativeTTLCache | None = None,
    ) -> None:
        self._fetcher = fetcher
        self._miss_cache = miss_cache

    async def aclose(self) -> None:
        await self._fetcher.aclose()

    async def fetch(self, track: Track) -> LyricsResult | None:
        """Fetch lyrics for ``track``, caching definitive misses.

        The cache key is ``get_lyrics`` + provider + track id so misses are
        isolated per operation, provider, and track. Provider/transient
        errors (timeouts, 4xx/5xx, cancellations) propagate and are never
        cached. A ``None``/empty payload is a definitive miss and is cached.
        If the exact title misses, a cleaned title (common non-title suffixes
        removed) is tried once; a fallback hit is not cached as a miss.
        """
        key = f"get_lyrics:{track.provider}:{track.id}"
        if self._miss_cache is not None and self._miss_cache.get(key):
            return None
        try:
            payload = await self._fetcher.fetch(track)
            result = self._parse(payload)
            if result is None:
                cleaned = clean_title(track.title)
                if cleaned and cleaned != track.title:
                    cleaned_track = track.model_copy(update={"title": cleaned})
                    payload = await self._fetcher.fetch(cleaned_track)
                    result = self._parse(payload)
        except Exception:
            # Transient/uncertain failure: never populate the negative cache.
            raise
        if result is None and self._miss_cache is not None:
            self._miss_cache.set(key)
        return result

    @staticmethod
    def _parse(payload: dict[str, Any] | None) -> LyricsResult | None:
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
