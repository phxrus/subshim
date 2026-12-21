"""Media endpoints: stream, download, cover art."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from subshim.api import routes
from subshim.api.auth import get_current_client
from subshim.api.models import (
    SubsonicError,
    SubsonicErrorResponse,
)
from subshim.core.media import guess_image_content_type
from subshim.core.models import Quality
from subshim.services.stream import RangeNotSatisfiableError

router: APIRouter = APIRouter()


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

    try:
        handle = await stream_service.open_stream(
            id, quality=quality, range_header=request.headers.get("Range")
        )
    except RangeNotSatisfiableError as exc:
        headers = (
            {"Content-Range": f"bytes */{exc.total}"} if exc.total is not None else None
        )
        return Response(status_code=416, headers=headers)
    except Exception as e:  # noqa: BLE001 - API layer must never crash the request
        code = getattr(e, "code", None)
        message = getattr(e, "message", None)
        if isinstance(code, int) and isinstance(message, str):
            return routes.render_response(
                SubsonicErrorResponse(error=SubsonicError(code=code, message=message)),
                f,
            )
        return JSONResponse(
            content=SubsonicErrorResponse(
                error=SubsonicError(code=0, message=f"Stream failed: {e}")
            ).model_dump(),
            status_code=500,
        )

    headers = {
        "Content-Type": handle.content_type,
        "Accept-Ranges": "bytes",
    }
    content_range = getattr(handle, "content_range", None)
    if content_range:
        headers["Content-Range"] = str(content_range)
    if handle.content_length is not None:
        headers["Content-Length"] = str(handle.content_length)

    return StreamingResponse(
        handle,
        status_code=int(getattr(handle, "status_code", 200)),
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
    except Exception as e:  # noqa: BLE001 - API layer must never crash the request
        return JSONResponse(
            content=SubsonicErrorResponse(
                error=SubsonicError(code=0, message=f"Download failed: {e}")
            ).model_dump(),
            status_code=500,
        )

    headers = {
        "Content-Type": handle.content_type,
        "Content-Disposition": (
            f'attachment; filename="track.{handle.content_type.split("/")[-1]}"'
        ),
        "Accept-Ranges": "bytes",
    }
    if handle.content_length:
        headers["Content-Length"] = str(handle.content_length)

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
        return JSONResponse(
            content=SubsonicErrorResponse(
                error=SubsonicError(code=70, message="Cover art not available")
            ).model_dump(),
            status_code=404,
        )
    except Exception as e:  # noqa: BLE001 - API layer must never crash the request
        return JSONResponse(
            content=SubsonicErrorResponse(
                error=SubsonicError(code=0, message=f"Cover failed: {e}")
            ).model_dump(),
            status_code=500,
        )

    if cover_bytes is None:
        return JSONResponse(
            content=SubsonicErrorResponse(
                error=SubsonicError(code=70, message="Cover art not available")
            ).model_dump(),
            status_code=404,
        )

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
