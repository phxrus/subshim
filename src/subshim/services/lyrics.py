"""LRCLIB lyrics client and LRC parsing (epic 2.8, first half)."""

from __future__ import annotations

import re
from dataclasses import dataclass

import httpx
import structlog

from subshim.core.models import Track

logger = structlog.get_logger()

LRCLIB_BASE_URL = "https://lrclib.net/api"
# Bounded on purpose: a lyrics lookup must never stall a Subsonic response.
LRCLIB_TIMEOUT_SECONDS = 3.0

_TIMED_LINE = re.compile(r"^\[(\d+):(\d{1,2})(?:[.:](\d{1,3}))?\]\s?(.*)$")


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


def _fraction_to_ms(fraction: str | None) -> int:
    if not fraction:
        return 0
    return int(fraction.ljust(3, "0")[:3])


def parse_lrc(text: str) -> list[ParsedLine]:
    """Parse LRC text into lines with millisecond start timestamps.

    Metadata tags (``[ar:...]``, ``[ti:...]``) and untimed lines are skipped.
    When a line carries several timestamps the first one is used.
    """
    lines: list[ParsedLine] = []
    for raw in text.splitlines():
        match = _TIMED_LINE.match(raw)
        if match is None:
            continue
        minutes, seconds, fraction, value = match.groups()
        start = (int(minutes) * 60 + int(seconds)) * 1000 + _fraction_to_ms(fraction)
        lines.append(ParsedLine(value=value.strip(), start=start))
    return lines


class LyricsService:
    """Best-effort LRCLIB lookup. Failures yield ``None``, never an exception."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client

    @classmethod
    def create_default(cls) -> LyricsService:
        return cls(
            httpx.AsyncClient(
                base_url=LRCLIB_BASE_URL,
                timeout=LRCLIB_TIMEOUT_SECONDS,
                headers={"User-Agent": "Subshim/0.1.0"},
            )
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def fetch(self, track: Track) -> LyricsResult | None:
        params: dict[str, str | int] = {
            "artist_name": track.artist,
            "track_name": track.title,
            "album_name": track.album or "",
            "duration": track.duration_seconds or 0,
        }
        try:
            response = await self._client.get("/get", params=params)
        except Exception as exc:  # noqa: BLE001 - lyrics must never break the request
            logger.warning(
                "lrclib_request_failed",
                error=str(exc) or type(exc).__name__,
                error_type=type(exc).__name__,
            )
            return None

        if response.status_code == 404:
            return None
        if response.status_code >= 400:
            logger.warning("lrclib_bad_status", status=response.status_code)
            return None

        try:
            payload = response.json()
        except ValueError:
            logger.warning("lrclib_invalid_json")
            return None
        if not isinstance(payload, dict):
            return None

        synced_text = payload.get("syncedLyrics")
        if isinstance(synced_text, str) and synced_text.strip():
            return LyricsResult(synced=True, lines=parse_lrc(synced_text))

        plain_text = payload.get("plainLyrics")
        if isinstance(plain_text, str) and plain_text.strip():
            lines = [
                ParsedLine(value=line.strip())
                for line in plain_text.splitlines()
                if line.strip()
            ]
            return LyricsResult(synced=False, lines=lines)

        return None
