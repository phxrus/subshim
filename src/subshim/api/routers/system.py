"""System endpoints: ping, license, music folders."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response

from subshim.api import routes
from subshim.api.auth import get_current_client
from subshim.api.models import (
    LicenseInfo,
    LicenseResponse,
    MusicFolder,
    MusicFolders,
    MusicFoldersResponse,
    PingResponse,
)

router: APIRouter = APIRouter()


# --- Ping ---
@router.get("/ping")
@router.get("/ping.view")
async def ping(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
) -> Response:
    return routes.render_response(PingResponse(), f)


# --- Get License ---
@router.get("/getLicense")
@router.get("/getLicense.view")
async def get_license(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
) -> Response:
    return routes.render_response(LicenseResponse(license=LicenseInfo()), f)


# --- Music Folders ---
@router.get("/getMusicFolders")
@router.get("/getMusicFolders.view")
async def get_music_folders(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
) -> Response:
    registry = routes.get_provider_registry()
    folders = [MusicFolder(id=p.id, name=p.name) for p in registry.all()]
    return routes.render_response(
        MusicFoldersResponse(musicFolders=MusicFolders(musicFolder=folders)), f
    )
