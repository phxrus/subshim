"""Annotation endpoints: star, unstar, setRating, scrobble."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from subshim.api import routes
from subshim.api.auth import get_current_client
from subshim.api.models import (
    AlbumEntry,
    ArtistEntry,
    ChildEntry,
    Starred,
    Starred2,
    Starred2Response,
    StarredResponse,
    SubsonicResponseBase,
)
from subshim.core.storage import TrackMapping

router: APIRouter = APIRouter()


def _child_from_mapping(mapping: TrackMapping) -> ChildEntry:
    """Map an index record to a Subsonic ChildEntry."""
    return ChildEntry(
        id=f"{mapping.provider}:{mapping.external_id}",
        title=mapping.title,
        artist=mapping.artist,
        album=mapping.album,
        duration=mapping.duration_seconds,
        track=mapping.track_number,
        year=mapping.year,
        genre=mapping.genre,
        coverArt=mapping.cover_url,
        size=mapping.file_size,
        contentType=mapping.codec,
        suffix=mapping.codec,
        bitRate=mapping.bitrate,
    )


# --- Star / Unstar / SetRating ---
@router.get("/star")
@router.get("/star.view")
async def star(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    id: str = Query(...),
    albumId: str | None = Query(None),
    artistId: str | None = Query(None),
) -> Response:
    """Mark track as starred (starred=1)."""
    storage = routes.get_storage()
    provider, external_id = routes._resolve_track_id(id, storage)
    await storage.star_track(provider, external_id)
    library = routes.get_library()
    await library.promote_if_needed(provider, external_id)
    return routes.render_response(SubsonicResponseBase(), f)


@router.get("/unstar")
@router.get("/unstar.view")
async def unstar(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    id: str = Query(...),
) -> Response:
    """Unmark track as starred (starred=0)."""
    storage = routes.get_storage()
    provider, external_id = routes._resolve_track_id(id, storage)
    await storage.update_flags(provider, external_id, starred=False)
    return routes.render_response(SubsonicResponseBase(), f)


@router.get("/setRating")
@router.get("/setRating.view")
async def set_rating(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    id: str = Query(...),
    rating: int = Query(...),
) -> Response:
    """Set track rating (0-5)."""
    if rating < 0 or rating > 5:
        raise HTTPException(status_code=400, detail="Rating must be between 0 and 5")
    storage = routes.get_storage()
    provider, external_id = routes._resolve_track_id(id, storage)
    await storage.update_flags(provider, external_id, rating=rating)
    library = routes.get_library()
    await library.promote_if_needed(provider, external_id)
    return routes.render_response(SubsonicResponseBase(), f)


# --- Starred lists ---
@router.get("/getStarred2")
@router.get("/getStarred2.view")
async def get_starred2(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    musicFolderId: str | None = Query(None),
) -> Response:
    """List of starred tracks (OpenSubsonic starred2)."""
    storage = routes.get_storage()
    starred_records = await storage.list_starred()
    album_records = await storage.list_starred_albums()
    artist_records = await storage.list_starred_artists()
    return routes.render_response(
        Starred2Response(
            starred2=Starred2(
                song=[_child_from_mapping(m) for m in starred_records],
                artist=[
                    ArtistEntry(
                        id=f"{m.provider}:artist:{m.external_id}",
                        name=m.name,
                    )
                    for m in artist_records
                ],
                album=[
                    AlbumEntry(
                        id=f"{m.provider}:album:{m.external_id}",
                        name=m.title,
                        coverArt=m.cover_url or "",
                        artist=m.artist or "",
                        artistId=f"{m.provider}:artist:{m.artist_id}"
                        if m.artist_id
                        else "",
                        songCount=m.track_count,
                        duration=m.duration_seconds or 0,
                        year=m.year,
                        genre=m.genre,
                    )
                    for m in album_records
                ],
            )
        ),
        f,
    )


@router.get("/getStarred")
@router.get("/getStarred.view")
async def get_starred(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    musicFolderId: str | None = Query(None),
) -> Response:
    """List of starred tracks (legacy getStarred)."""
    storage = routes.get_storage()
    starred_records = await storage.list_starred()
    album_records = await storage.list_starred_albums()
    artist_records = await storage.list_starred_artists()
    return routes.render_response(
        StarredResponse(
            starred=Starred(
                song=[_child_from_mapping(m) for m in starred_records],
                artist=[
                    ArtistEntry(id=f"{m.provider}:artist:{m.external_id}", name=m.name)
                    for m in artist_records
                ],
                album=[
                    AlbumEntry(
                        id=f"{m.provider}:album:{m.external_id}",
                        name=m.title,
                        coverArt=m.cover_url or "",
                        artist=m.artist or "",
                        artistId=f"{m.provider}:artist:{m.artist_id}"
                        if m.artist_id
                        else "",
                        songCount=m.track_count,
                        duration=m.duration_seconds or 0,
                        year=m.year,
                        genre=m.genre,
                    )
                    for m in album_records
                ],
            )
        ),
        f,
    )


# --- Scrobble ---
@router.get("/scrobble")
@router.get("/scrobble.view")
async def scrobble(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    id: str = Query(...),
    submission: bool = Query(True),
    time: int | None = Query(None),
    musicFolderId: str | None = Query(None),
) -> Response:
    """Accept listening history (scrobble).

    For the MVP we record both submission=true (finished listening) and
    submission=false (started playing) — the counter grows the same. We
    accept `time` from the client (ms) but do not use it: the timestamp
    is set server-side.
    """
    storage = routes.get_storage()
    played_at = datetime.now(UTC).isoformat()
    for one in id.split(","):
        one = one.strip()
        if not one:
            continue
        provider, external_id = routes._resolve_track_id(one, storage)
        await storage.record_play(provider, external_id, played_at)
    return routes.render_response(SubsonicResponseBase(), f)
