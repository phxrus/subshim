"""Annotation endpoints: star, unstar, setRating, scrobble."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query, Request, Response

from subshim.api import routes
from subshim.api.auth import get_current_client
from subshim.api.errors import SubsonicError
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
from subshim.core.models import Album, Artist, Track

router: APIRouter = APIRouter()


def _child_from_track(track: Track) -> ChildEntry:
    """Map a Track to a Subsonic ChildEntry."""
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
    )


def _artist_entry(artist: Artist) -> ArtistEntry:
    return ArtistEntry(id=artist.id, name=artist.name)


def _album_entry(album: Album) -> AlbumEntry:
    return AlbumEntry(
        id=album.id,
        name=album.title,
        coverArt=album.cover_url or "",
        artist=album.artist or "",
        artistId=album.artist_id or "",
        songCount=album.track_count,
        duration=album.duration_seconds,
        year=album.year,
        genre=album.genre,
    )


def _split_ids(*values: list[str] | None) -> list[str]:
    """Flatten repeated and comma-separated Subsonic ID parameters."""
    result: list[str] = []
    for group in values:
        if not group:
            continue
        for raw in group:
            for item in raw.split(","):
                stripped = item.strip()
                if stripped:
                    result.append(stripped)
    return result


# --- Star / Unstar / SetRating ---
@router.get("/star")
@router.get("/star.view")
async def star(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    id: list[str] | None = Query(None),  # noqa: B008 - Subsonic optional ids
    ids: list[str] | None = Query(None),  # noqa: B008 - Subsonic optional ids
    albumId: list[str] | None = Query(None),  # noqa: B008 - Subsonic optional ids
    artistId: list[str] | None = Query(None),  # noqa: B008 - Subsonic optional ids
) -> Response:
    """Mark tracks, albums and/or artists as starred."""
    library = routes.get_library()
    song_ids = _split_ids(id, ids)
    album_ids = _split_ids(albumId)
    artist_ids = _split_ids(artistId)
    if not song_ids and not album_ids and not artist_ids:
        raise SubsonicError(
            code=10,
            message="At least one of id, albumId or artistId is required",
        )
    for one in song_ids:
        await library.star_track(one)
    for one in album_ids:
        await library.star_album(one)
    for one in artist_ids:
        await library.star_artist(one)
    return routes.render_response(SubsonicResponseBase(), f)


@router.get("/unstar")
@router.get("/unstar.view")
async def unstar(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    id: list[str] | None = Query(None),  # noqa: B008 - Subsonic optional ids
    ids: list[str] | None = Query(None),  # noqa: B008 - Subsonic optional ids
    albumId: list[str] | None = Query(None),  # noqa: B008 - Subsonic optional ids
    artistId: list[str] | None = Query(None),  # noqa: B008 - Subsonic optional ids
) -> Response:
    """Remove tracks, albums and/or artists from starred."""
    library = routes.get_library()
    song_ids = _split_ids(id, ids)
    album_ids = _split_ids(albumId)
    artist_ids = _split_ids(artistId)
    if not song_ids and not album_ids and not artist_ids:
        raise SubsonicError(
            code=10,
            message="At least one of id, albumId or artistId is required",
        )
    for one in song_ids:
        await library.unstar_track(one)
    for one in album_ids:
        await library.unstar_album(one)
    for one in artist_ids:
        await library.unstar_artist(one)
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
        raise SubsonicError(code=10, message="Rating must be between 0 and 5")
    await routes.get_library().set_rating(id, rating)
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
    starred = await routes.get_library().get_starred()
    return routes.render_response(
        Starred2Response(
            starred2=Starred2(
                song=[_child_from_track(t) for t in starred.tracks],
                artist=[_artist_entry(a) for a in starred.artists],
                album=[_album_entry(a) for a in starred.albums],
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
    starred = await routes.get_library().get_starred()
    return routes.render_response(
        StarredResponse(
            starred=Starred(
                song=[_child_from_track(t) for t in starred.tracks],
                artist=[_artist_entry(a) for a in starred.artists],
                album=[_album_entry(a) for a in starred.albums],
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
    """Accept a listening history entry (scrobble).

    For the MVP we record both submission=true (played to the end) and
    submission=false (started playing) - the counter grows the same way.
    The client time (ms) is accepted but unused: we store the server time.
    """
    library = routes.get_library()
    played_at = datetime.now(UTC).isoformat()
    for one in id.split(","):
        one = one.strip()
        if not one:
            continue
        await library.scrobble(
            one, played_at=played_at, submission=submission, time=time
        )
    return routes.render_response(SubsonicResponseBase(), f)
