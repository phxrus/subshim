"""Annotation endpoints: star, unstar, setRating."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from subshim.api import routes
from subshim.api.auth import get_current_client
from subshim.api.models import SubsonicResponseBase

router: APIRouter = APIRouter()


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
    await storage.update_flags(provider, external_id, starred=True)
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
