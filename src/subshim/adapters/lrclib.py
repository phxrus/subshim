"""LRCLIB HTTP adapter: the only module that talks to lrclib.net."""

from __future__ import annotations

import time
from importlib.metadata import version
from typing import Any

import httpx
import structlog

from subshim.core.config import get_settings
from subshim.core.models import Track

logger = structlog.get_logger()


def _package_version() -> str:
    """Installed package version, matching the enrichment User-Agent source."""
    try:
        return version("subshim")
    except Exception:  # pragma: no cover - dev installs may lack metadata
        return "0.0.0"


class LrclibClient:
    """Narrow HTTP port consumed by ``services.lyrics.LyricsService``."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client

    @classmethod
    def create_default(cls) -> LrclibClient:
        lyrics = get_settings().lyrics
        user_agent = lyrics.user_agent or f"Subshim/{_package_version()}"
        return cls(
            httpx.AsyncClient(
                base_url=lyrics.base_url,
                timeout=lyrics.timeout_seconds,
                headers={"User-Agent": user_agent},
                # lrclib/Cloudflare stops answering on a reused keep-alive
                # connection (ReadTimeout); disable reuse so every request
                # opens a fresh socket and answers in ~0.2s.
                limits=httpx.Limits(max_keepalive_connections=0),
            )
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def fetch(self, track: Track) -> dict[str, Any] | None:
        params: dict[str, str | int] = {
            "artist_name": track.artist,
            "track_name": track.title,
            "album_name": track.album or "",
            "duration": track.duration_seconds or 0,
        }
        started = time.perf_counter()
        try:
            response = await self._client.get("/get", params=params)
        except httpx.HTTPError as exc:
            logger.warning(
                "lrclib_request_failed",
                provider="lrclib",
                error=str(exc) or type(exc).__name__,
                error_type=type(exc).__name__,
                duration_ms=round((time.perf_counter() - started) * 1000),
            )
            return None

        duration_ms = round((time.perf_counter() - started) * 1000)
        if response.status_code == 404:
            return None
        if response.status_code >= 400:
            logger.warning(
                "lrclib_bad_status",
                provider="lrclib",
                status=response.status_code,
                duration_ms=duration_ms,
            )
            return None

        try:
            payload: Any = response.json()
        except ValueError:
            logger.warning(
                "lrclib_invalid_json", provider="lrclib", duration_ms=duration_ms
            )
            return None
        return payload if isinstance(payload, dict) else None
