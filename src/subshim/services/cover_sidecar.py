"""Album cover sidecar writer for saved tracks (1.6.0 B2).

When ``tagging.write_cover_sidecar`` is enabled, saved tracks get an album
cover file next to the audio: ``cover.jpg`` for JPEG or ``cover.png`` for PNG
(detected from magic bytes). Writes are atomic (temp file in the same folder +
``os.replace``), existing cover sidecars are never overwritten, and every
error is logged and swallowed so a cover problem never fails a download or
promotion.
"""

from __future__ import annotations

import os
import uuid
from contextlib import suppress
from pathlib import Path

import aiofiles
import aiofiles.os
import structlog

from subshim.core.media import guess_image_content_type

logger = structlog.get_logger()

COVER_SIDECAR_NAMES = ("cover.jpg", "cover.png")
_SIDECAR_BY_MIME = {
    "image/jpeg": "cover.jpg",
    "image/png": "cover.png",
}


def cover_sidecar_name(data: bytes) -> str | None:
    """Return the sidecar filename for image bytes, or ``None`` to skip it."""
    return _SIDECAR_BY_MIME.get(guess_image_content_type(data))


def has_cover_sidecar(directory: Path) -> bool:
    """Whether a supported cover sidecar already exists in ``directory``.

    Uses ``lexists`` so a symlink (even a broken one) is treated as existing
    and never followed or replaced.
    """
    return any(os.path.lexists(directory / name) for name in COVER_SIDECAR_NAMES)


async def write_cover_sidecar(
    audio_path: Path,
    data: bytes | None,
    *,
    cover_max_size: int,
    provider: str,
    external_id: str,
) -> Path | None:
    """Atomically write an album cover sidecar next to ``audio_path``.

    Best-effort: any format or filesystem error is logged and swallowed,
    returning ``None``. Only JPEG (``cover.jpg``) and PNG (``cover.png``) are
    written, identified by magic bytes; other formats are skipped. Covers
    larger than ``cover_max_size`` bytes, or any cover when ``cover_max_size``
    is ``<= 0``, are skipped. If either cover sidecar file already exists in
    the album folder, nothing is written or replaced.

    Returns the sidecar path when a file was written.
    """
    if not data:
        return None
    try:
        if cover_max_size <= 0 or len(data) > cover_max_size:
            logger.debug(
                "cover_sidecar_skipped_size",
                provider=provider,
                external_id=external_id,
                path=str(audio_path),
                size=len(data),
                cover_max_size=cover_max_size,
            )
            return None
        name = cover_sidecar_name(data)
        if name is None:
            logger.debug(
                "cover_sidecar_skipped_format",
                provider=provider,
                external_id=external_id,
                path=str(audio_path),
            )
            return None
        directory = audio_path.parent
        if has_cover_sidecar(directory):
            return None
        target = directory / name
        tmp_path = directory / f".{name}.{uuid.uuid4().hex}.tmp"
        try:
            async with aiofiles.open(tmp_path, "wb") as handle:
                await handle.write(data)
            os.replace(tmp_path, target)
        except BaseException:
            with suppress(OSError):
                await aiofiles.os.remove(tmp_path)
            raise
        logger.debug(
            "cover_sidecar_written",
            provider=provider,
            external_id=external_id,
            path=str(target),
        )
        return target
    except Exception as exc:  # noqa: BLE001 - cover sidecars must never fail a save
        logger.warning(
            "cover_sidecar_write_failed",
            provider=provider,
            external_id=external_id,
            path=str(audio_path),
            error=str(exc) or type(exc).__name__,
        )
        return None
