"""Album list endpoints: getAlbumList, getRandomSongs, getSongsByGenre."""

from __future__ import annotations

import datetime

import structlog
from fastapi import APIRouter, Depends, Query, Request, Response

from subshim.api import routes
from subshim.api.auth import get_current_client
from subshim.api.errors import SubsonicError
from subshim.api.models import (
    AlbumEntry,
    AlbumList,
    AlbumList2Response,
    AlbumListResponse,
    GenreEntry,
    Genres,
    GenresResponse,
    RandomSongs,
    RandomSongsResponse,
    SongsByGenre,
    SongsByGenreResponse,
    SubsonicErrorResponse,
    album_entry_from_album,
    child_entry_from_track,
)
from subshim.api.models import SubsonicError as SubsonicErrorPayload
from subshim.api.routers.browse import _music_folder_ids
from subshim.core.provider import listing_providers
from subshim.core.singleflight import call_metadata
from subshim.services.library import ProviderUnavailableError

router: APIRouter = APIRouter()
logger = structlog.get_logger()

DEFAULT_BY_YEAR_FROM = 2000

ALBUM_LIST_TYPES = frozenset(
    {
        "newest",
        "random",
        "frequent",
        "recent",
        "alphabeticalByName",
        "alphabeticalByArtist",
        "highest",
        "starred",
        "byYear",
    }
)


def _resolve_year_bounds(from_year: int | None, to_year: int | None) -> tuple[int, int]:
    """Apply the Subsonic byYear defaults and reject negative years."""
    resolved_from = DEFAULT_BY_YEAR_FROM if from_year is None else from_year
    resolved_to = (
        datetime.datetime.now(datetime.UTC).year if to_year is None else to_year
    )
    if resolved_from < 0:
        raise SubsonicError(
            code=10, message="Invalid parameter 'fromYear': year must be non-negative"
        )
    if resolved_to < 0:
        raise SubsonicError(
            code=10, message="Invalid parameter 'toYear': year must be non-negative"
        )
    return resolved_from, resolved_to


async def _album_list_entries(
    list_type: str,
    size: int,
    offset: int,
    *,
    from_year: int | None = None,
    to_year: int | None = None,
    music_folder_ids: list[str] | None = None,
    genre: str | None = None,
    support_by_genre: bool = False,
) -> list[AlbumEntry]:
    if list_type == "byGenre":
        if not support_by_genre:
            # Legacy getAlbumList keeps the empty-list behavior.
            return []
        albums = await routes.get_library().get_albums_by_genre(
            genre,
            size=size,
            offset=offset,
            music_folder_ids=music_folder_ids,
        )
        return [album_entry_from_album(album) for album in albums]
    if list_type not in ALBUM_LIST_TYPES:
        raise SubsonicError(code=10, message=f"Invalid album list type: {list_type}")
    resolved_from: int | None = None
    resolved_to: int | None = None
    if list_type == "byYear":
        resolved_from, resolved_to = _resolve_year_bounds(from_year, to_year)
    albums = await routes.get_library().get_album_list(
        list_type,
        size=size,
        offset=offset,
        from_year=resolved_from,
        to_year=resolved_to,
        music_folder_ids=music_folder_ids,
    )
    return [album_entry_from_album(album) for album in albums]


def _provider_unavailable_response(f: str) -> Response:
    """Return the existing provider-unavailable Subsonic error envelope."""
    return routes.render_response(
        SubsonicErrorResponse(
            error=SubsonicErrorPayload(code=0, message="No search provider available")
        ),
        f,
    )


# --- Album List ---
@router.get("/getAlbumList")
@router.get("/getAlbumList.view")
async def get_album_list(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    type: str = Query("newest"),
    size: int = Query(10),
    offset: int = Query(0),
    musicFolderId: list[str] | None = Query(None),  # noqa: B008 - repeated Subsonic param
    fromYear: int | None = Query(None),
    toYear: int | None = Query(None),
) -> Response:
    try:
        entries = await _album_list_entries(
            type,
            size,
            offset,
            from_year=fromYear,
            to_year=toYear,
            music_folder_ids=_music_folder_ids(musicFolderId),
        )
    except ProviderUnavailableError as exc:
        logger.warning("get_album_list_failed", error=str(exc))
        return _provider_unavailable_response(f)
    return routes.render_response(
        AlbumListResponse(albumList=AlbumList(album=entries)), f
    )


@router.get("/getAlbumList2")
@router.get("/getAlbumList2.view")
async def get_album_list2(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    type: str = Query("newest"),
    size: int = Query(10),
    offset: int = Query(0),
    musicFolderId: list[str] | None = Query(None),  # noqa: B008 - repeated Subsonic param
    fromYear: int | None = Query(None),
    toYear: int | None = Query(None),
    genre: str | None = Query(None),
) -> Response:
    try:
        entries = await _album_list_entries(
            type,
            size,
            offset,
            from_year=fromYear,
            to_year=toYear,
            music_folder_ids=_music_folder_ids(musicFolderId),
            genre=genre,
            support_by_genre=True,
        )
    except ProviderUnavailableError as exc:
        logger.warning("get_album_list_failed", error=str(exc))
        return _provider_unavailable_response(f)
    return routes.render_response(
        AlbumList2Response(albumList2=AlbumList(album=entries)), f
    )


# --- Genres ---
@router.get("/getGenres")
@router.get("/getGenres.view")
async def get_genres(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
) -> Response:
    try:
        summaries = await routes.get_library().get_genres()
    except ProviderUnavailableError as exc:
        logger.warning("get_genres_failed", error=str(exc))
        return _provider_unavailable_response(f)
    return routes.render_response(
        GenresResponse(
            genres=Genres(
                genre=[
                    GenreEntry(
                        value=summary.value,
                        songCount=summary.song_count,
                        albumCount=summary.album_count,
                    )
                    for summary in summaries
                ]
            )
        ),
        f,
    )


# --- Random Songs ---
@router.get("/getRandomSongs")
@router.get("/getRandomSongs.view")
async def get_random_songs(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    size: int = Query(10),
    genre: str | None = Query(None),
    fromYear: int | None = Query(None),
    toYear: int | None = Query(None),
    musicFolderId: str | None = Query(None),
) -> Response:
    registry = routes.get_provider_registry()
    tracks = []
    for provider in listing_providers(registry, "get_random_songs"):
        tracks = await call_metadata(
            registry,
            provider,
            "get_random_songs",
            size=size,
            genre=genre,
            from_year=fromYear,
            to_year=toYear,
        )
        if tracks:
            break
    hires = await routes.get_hires_map(tracks)
    return routes.render_response(
        RandomSongsResponse(
            randomSongs=RandomSongs(
                song=[child_entry_from_track(t, hires=hires.get(t.id)) for t in tracks]
            )
        ),
        f,
    )


# --- Songs by Genre ---
@router.get("/getSongsByGenre")
@router.get("/getSongsByGenre.view")
async def get_songs_by_genre(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    genre: str = Query(...),
    count: int = Query(10),
    offset: int = Query(0),
) -> Response:
    registry = routes.get_provider_registry()
    tracks = []
    for provider in listing_providers(registry, "get_songs_by_genre"):
        tracks = await call_metadata(
            registry,
            provider,
            "get_songs_by_genre",
            genre,
            count=count,
            offset=offset,
        )
        if tracks:
            break
    hires = await routes.get_hires_map(tracks)
    return routes.render_response(
        SongsByGenreResponse(
            songsByGenre=SongsByGenre(
                song=[child_entry_from_track(t, hires=hires.get(t.id)) for t in tracks]
            )
        ),
        f,
    )
