"""Album list endpoints: getAlbumList, getRandomSongs, getSongsByGenre."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, Response

from subshim.api import routes
from subshim.api.auth import get_current_client
from subshim.api.models import (
    AlbumEntry,
    AlbumList,
    AlbumListResponse,
    ChildEntry,
    RandomSongs,
    RandomSongsResponse,
    SongsByGenre,
    SongsByGenreResponse,
    SubsonicError,
    SubsonicErrorResponse,
)
from subshim.core.models import Track

router: APIRouter = APIRouter()

ALBUM_LIST_TYPES = frozenset(
    {
        "newest",
        "random",
        "frequent",
        "recent",
        "alphabeticalByName",
        "alphabeticalByArtist",
        "starred",
    }
)


def child_entry_from_track(track: Track) -> ChildEntry:
    """Map an internal track to a Subsonic ChildEntry."""
    return ChildEntry(
        id=track.id,
        title=track.title,
        artist=track.artist,
        album=track.album,
        duration=track.duration_seconds,
        track=track.track_number,
        year=track.year,
        genre=track.genre,
        coverArt=track.cover_url,
        size=track.file_size,
        contentType=track.codec,
        suffix=track.codec,
        bitRate=track.bitrate,
        path=track.local_path,
    )


# --- Album List ---
@router.get("/getAlbumList")
@router.get("/getAlbumList.view")
@router.get("/getAlbumList2")
@router.get("/getAlbumList2.view")
async def get_album_list(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    type: str = Query("newest"),
    size: int = Query(10),
    offset: int = Query(0),
    musicFolderId: str | None = Query(None),
) -> Response:
    if type not in ALBUM_LIST_TYPES:
        return routes.render_response(
            SubsonicErrorResponse(
                error=SubsonicError(code=0, message=f"Invalid album list type: {type}")
            ),
            f,
        )

    provider = routes.get_provider_registry().get_default()
    albums = (
        await provider.get_album_list(type, size=size, offset=offset)
        if provider is not None
        else []
    )

    entries = [
        AlbumEntry(
            id=album.id,
            name=album.title,
            coverArt=album.cover_url,
            artist=album.artist or "",
            artistId=album.artist_id or "",
            songCount=album.track_count,
            duration=album.duration_seconds,
            year=album.year,
            genre=album.genre,
        )
        for album in albums
    ]
    return routes.render_response(
        AlbumListResponse(albumList=AlbumList(album=entries)), f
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
    provider = routes.get_provider_registry().get_default()
    tracks = (
        await provider.get_random_songs(
            size=size, genre=genre, from_year=fromYear, to_year=toYear
        )
        if provider is not None
        else []
    )
    return routes.render_response(
        RandomSongsResponse(
            randomSongs=RandomSongs(song=[child_entry_from_track(t) for t in tracks])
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
    provider = routes.get_provider_registry().get_default()
    tracks = (
        await provider.get_songs_by_genre(genre, count=count, offset=offset)
        if provider is not None
        else []
    )
    return routes.render_response(
        SongsByGenreResponse(
            songsByGenre=SongsByGenre(song=[child_entry_from_track(t) for t in tracks])
        ),
        f,
    )
