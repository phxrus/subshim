"""System endpoints: ping, license, music folders."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel

from subshim.api import routes
from subshim.api.auth import GUEST_USERNAME, get_current_client
from subshim.api.models import (
    LicenseInfo,
    LicenseResponse,
    MusicFolder,
    MusicFolders,
    MusicFoldersResponse,
    OpenSubsonicExtension,
    OpenSubsonicExtensionsResponse,
    PingResponse,
    SubsonicResponseBase,
)

router: APIRouter = APIRouter()


class User(BaseModel):
    """Subsonic user object returned by ``getUser``."""

    username: str
    email: str = ""
    scrobblingEnabled: bool = True
    adminRole: bool = True
    settingsRole: bool = True
    downloadRole: bool = True
    uploadRole: bool = True
    playlistRole: bool = True
    coverArtRole: bool = True
    commentRole: bool = True
    podcastRole: bool = True
    shareRole: bool = True
    videoConversionRole: bool = True
    folder: list[int] = [1]


class GetUserResponse(SubsonicResponseBase):
    user: User


class AuthenticateResponse(SubsonicResponseBase):
    user: User


def _current_user(username: str) -> User:
    if username == GUEST_USERNAME:
        return User(
            username=username,
            adminRole=False,
            settingsRole=False,
            downloadRole=False,
            uploadRole=False,
            playlistRole=False,
            coverArtRole=False,
            commentRole=False,
            podcastRole=False,
            shareRole=False,
            videoConversionRole=False,
        )
    return User(username=username)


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


# --- Get User ---
@router.get("/getUser")
@router.get("/getUser.view")
async def get_user(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
) -> Response:
    return routes.render_response(GetUserResponse(user=_current_user(client)), f)


# --- Authenticate ---
@router.get("/authenticate")
@router.get("/authenticate.view")
async def authenticate(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
) -> Response:
    """Validate credentials locally and return the authenticated user object."""
    return routes.render_response(AuthenticateResponse(user=_current_user(client)), f)


class TranscodeDecision(SubsonicResponseBase):
    """Transcode decision: subshim does not transcode (code 0 clean error)."""

    code: int = 0


class SubsonicTranscodeDecisionResponse(TranscodeDecision):
    pass


OPEN_SUBSONIC_EXTENSIONS = [
    OpenSubsonicExtension(name="songLyrics", versions=[1]),
]


@router.get("/getOpenSubsonicExtensions")
@router.get("/getOpenSubsonicExtensions.view")
async def get_open_subsonic_extensions(
    request: Request,
    f: str = Depends(routes.get_format),
) -> Response:
    """List OpenSubsonic extensions supported by this server."""
    return routes.render_response(
        OpenSubsonicExtensionsResponse(openSubsonicExtensions=OPEN_SUBSONIC_EXTENSIONS),
        f,
    )


@router.get("/getTranscodeDecision")
@router.get("/getTranscodeDecision.view")
@router.post("/getTranscodeDecision")
@router.post("/getTranscodeDecision.view")
async def get_transcode_decision(
    request: Request,
    f: str = Depends(routes.get_format),
) -> Response:
    """Transcode decision: subshim does not transcode."""
    return routes.render_response(TranscodeDecision(code=0), f)


@router.get("/getTranscodeStream")
@router.get("/getTranscodeStream.view")
async def get_transcode_stream(
    request: Request,
    f: str = Depends(routes.get_format),
) -> Response:
    """Transcode stream: subshim does not transcode."""
    return routes.render_response(TranscodeDecision(code=0), f)
