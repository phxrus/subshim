"""Media endpoints: stream, download, cover art."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator

import structlog
from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import StreamingResponse

from subshim.api import routes
from subshim.api.auth import get_current_client
from subshim.api.errors import (
    SubsonicError,
    parse_error_envelope,
    upstream_error,
)
from subshim.core.media import guess_image_content_type
from subshim.core.models import Quality, StreamHandle
from subshim.services.stream import RangeNotSatisfiableError

router: APIRouter = APIRouter()
logger = structlog.get_logger()

_DOWNLOAD_EXTENSION_BY_CONTENT_TYPE = {"audio/mpeg": "mp3"}


def _download_extension(content_type: str) -> str:
    """Return the download filename extension for a media content type."""
    media_type = content_type.split(";", 1)[0].strip().lower()
    mapped = _DOWNLOAD_EXTENSION_BY_CONTENT_TYPE.get(media_type)
    if mapped is not None:
        return mapped
    return content_type.split("/")[-1]


async def _logged_stream(
    handle: StreamHandle,
    *,
    track_id: str,
    range_header: str | None,
    status_code: int = 200,
) -> AsyncIterator[bytes]:
    started = time.perf_counter()
    total = 0
    try:
        async for chunk in handle:
            total += len(chunk)
            yield chunk
    finally:
        logger.debug(
            "stream_finished",
            track_id=track_id,
            range=range_header,
            status=status_code,
            bytes=total,
            duration_ms=round((time.perf_counter() - started) * 1000, 1),
        )
        await handle.close()


def _media_error(prefix: str, exc: Exception) -> SubsonicError:
    expected = upstream_error(exc)
    if expected is not None:
        return SubsonicError(*expected)
    if isinstance(exc, FileNotFoundError):
        # Orphaned track: local_path recorded but the file is missing on disk.
        # Answer 404 with a Subsonic failed envelope, never 200 + JSON. No
        # path is leaked to the client.
        return SubsonicError(code=70, message="Local file not found", status_code=404)
    error = str(exc)
    return SubsonicError(
        code=0,
        message=f"{prefix}: {error or type(exc).__name__}",
        status_code=502,
    )


def _cover_error(code: int, message: str) -> SubsonicError:
    """Cover not-found errors answer HTTP 404; other errors keep the envelope."""
    return SubsonicError(
        code=code,
        message=message,
        status_code=404 if code == 70 else 200,
    )


# --- Stream ---
@router.get("/stream")
@router.get("/stream.view")
async def stream(
    request: Request,
    client: str = Depends(get_current_client),
    id: str = Query(...),
    format_: str | None = Query(
        None, alias="format"
    ),  # Subsonic format param (mp3, flac, etc.)
    f: str = Depends(routes.get_format),
    bitRate: int | None = Query(None),
    timeOffset: str | None = Query(None),
    size: int | None = Query(None),
    maxBitRate: int | None = Query(None),
) -> Response:
    stream_service = routes.get_stream()

    quality = None
    target_bitrate = bitRate or maxBitRate
    if target_bitrate:
        if target_bitrate >= 1411:
            quality = Quality.LOSSLESS
        elif target_bitrate >= 320:
            quality = Quality.HIGH
        elif target_bitrate >= 160:
            quality = Quality.MEDIUM
        else:
            quality = Quality.LOW

    range_header = request.headers.get("Range")
    handle = None
    failure: Exception | None = None
    for attempt in range(2):
        try:
            handle = await stream_service.open_stream(
                id, quality=quality, range_header=range_header
            )
            break
        except RangeNotSatisfiableError as exc:
            headers = (
                {"Content-Range": f"bytes */{exc.total}"}
                if exc.total is not None
                else None
            )
            return Response(status_code=416, headers=headers)
        except Exception as exc:  # noqa: BLE001 - API layer must never crash the request
            # Expected provider errors and missing files are final; a bare
            # connection failure to the signed CDN url is transient - retry once.
            if (
                upstream_error(exc) is not None
                or isinstance(exc, FileNotFoundError)
                or attempt == 1
            ):
                raise _media_error("Stream failed", exc) from exc
            failure = exc
            logger.warning(
                "stream_open_retry",
                track_id=id,
                error=str(exc) or type(exc).__name__,
            )
            await asyncio.sleep(0.5)
    if handle is None:
        raise _media_error("Stream failed", failure or RuntimeError("stream failed"))

    status_code = int(getattr(handle, "status_code", 200))
    logger.debug("stream_started", track_id=id, range=range_header, status=status_code)
    headers = {
        "Content-Type": handle.content_type,
        "Accept-Ranges": "bytes",
    }
    content_range = getattr(handle, "content_range", None)
    if content_range:
        headers["Content-Range"] = str(content_range)
    if handle.content_length is not None:
        headers["Content-Length"] = str(handle.content_length)
    etag = getattr(handle, "etag", None)
    if etag:
        headers["ETag"] = str(etag)
    last_modified = getattr(handle, "last_modified", None)
    if last_modified:
        headers["Last-Modified"] = str(last_modified)

    # Enrichment runs off the request path: fire and forget, never await.
    asyncio.create_task(_enrich_after_stream(id))
    asyncio.create_task(_quality_after_stream(id))

    return StreamingResponse(
        _logged_stream(
            handle,
            track_id=id,
            range_header=range_header,
            status_code=status_code,
        ),
        status_code=status_code,
        headers=headers,
        media_type=handle.content_type,
    )


# --- Download ---
@router.get("/download")
@router.get("/download.view")
async def download(
    request: Request,
    client: str = Depends(get_current_client),
    id: str = Query(...),
) -> Response:
    stream_service = routes.get_stream()
    try:
        handle = await stream_service.open_stream(id)
    except Exception as exc:  # noqa: BLE001 - API layer must never crash the request
        raise _media_error("Download failed", exc) from exc

    headers = {
        "Content-Type": handle.content_type,
        "Content-Disposition": (
            f'attachment; filename="track.{_download_extension(handle.content_type)}"'
        ),
        "Accept-Ranges": "bytes",
    }
    if handle.content_length:
        headers["Content-Length"] = str(handle.content_length)
    etag = getattr(handle, "etag", None)
    if etag:
        headers["ETag"] = str(etag)
    last_modified = getattr(handle, "last_modified", None)
    if last_modified:
        headers["Last-Modified"] = str(last_modified)

    # Enrichment runs off the request path: fire and forget, never await.
    asyncio.create_task(_enrich_after_stream(id))
    asyncio.create_task(_quality_after_stream(id))

    return StreamingResponse(
        handle,
        headers=headers,
        media_type=handle.content_type,
    )


# --- Get Cover Art ---
@router.get("/getCoverArt")
@router.get("/getCoverArt.view")
async def get_cover_art(
    request: Request,
    client: str = Depends(get_current_client),
    id: str = Query(...),
    size: int | None = Query(None),
) -> Response:
    stream_service = routes.get_stream()
    try:
        cover_bytes = await stream_service.get_cover(id)
    except NotImplementedError:
        raise _cover_error(70, "Cover art not available") from None
    except Exception as exc:  # noqa: BLE001 - API layer must never crash the request
        expected = upstream_error(exc)
        if expected is not None:
            raise _cover_error(*expected) from exc
        raise _media_error("Cover failed", exc) from exc

    if cover_bytes is None:
        raise _cover_error(70, "Cover art not available")

    # Some upstreams return a 200 JSON error envelope instead of image bytes.
    upstream_failure = parse_error_envelope(cover_bytes)
    if upstream_failure is not None:
        raise _cover_error(*upstream_failure)

    content_type = guess_image_content_type(cover_bytes)
    if content_type == "application/octet-stream":
        # Subsonic clients expect a valid image/*; unknown data is treated as jpeg
        content_type = "image/jpeg"

    headers = {
        "Content-Type": content_type,
        "Content-Length": str(len(cover_bytes)),
        "Cache-Control": "public, max-age=31536000",
    }

    return Response(content=cover_bytes, headers=headers, media_type=content_type)


async def _enrich_after_stream(track_id: str) -> None:
    """Fire-and-forget enrichment after a track is streamed or downloaded.

    Runs off the request path: errors are logged, never raised.
    """
    try:
        from subshim.api.main import get_enrichment_service

        await get_enrichment_service().enrich_track(track_id)
    except Exception as exc:  # noqa: BLE001 - must not affect the request
        logger.warning(
            "enrichment_after_stream_failed",
            track_id=track_id,
            error=str(exc),
        )


async def _quality_after_stream(track_id: str) -> None:
    """Fire-and-forget quality-upgrade trigger after a track is served."""
    try:
        from subshim.api.main import get_quality_upgrade_service

        await get_quality_upgrade_service().trigger_after_playback(track_id)
    except Exception as exc:  # noqa: BLE001 - must not affect the request
        logger.warning(
            "quality_upgrade_after_stream_failed",
            track_id=track_id,
            error=str(exc) or type(exc).__name__,
        )
