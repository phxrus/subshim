"""Browse endpoints: indexes, music directory, album, artist, song."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable

import structlog
from fastapi import APIRouter, Depends, Query, Request, Response

from subshim.api import routes
from subshim.api.auth import get_current_client
from subshim.api.models import (
    AlbumArtists,
    AlbumArtistsResponse,
    AlbumDetail,
    AlbumResponse,
    ArtistDetail,
    ArtistResponse,
    ArtistsResponse,
    ChildEntry,
    Directory,
    DirectoryResponse,
    IndexEntry,
    Indexes,
    IndexesResponse,
    SimilarSongs,
    SimilarSongs2Response,
    SimilarSongsResponse,
    SongResponse,
    SubsonicError,
    SubsonicErrorResponse,
    album_entry_from_album,
    artist_entry_from_artist,
    child_entry_from_track,
)
from subshim.api.relay_info import relay_fallback_request_id
from subshim.api.routers.relay import relay
from subshim.core.dates import iso_created
from subshim.core.models import ArtistIndex, Track, canonical_entity_id
from subshim.core.provider import (
    CAPABILITY_METHOD_MAP,
    MusicProvider,
    ProviderFeature,
)
from subshim.core.singleflight import call_metadata
from subshim.services.library import LibraryService, ProviderUnavailableError

router: APIRouter = APIRouter()
logger = structlog.get_logger()

_FALLBACK_LAST_MODIFIED = "2026-01-01T00:00:00Z"


def _implements_capability(
    provider: MusicProvider | None, feature: ProviderFeature
) -> bool:
    """Return whether *provider* declares *feature* with its own mapped method."""
    if provider is None:
        return False
    capabilities: object = getattr(provider, "capabilities", frozenset())
    if not isinstance(capabilities, Iterable) or feature not in capabilities:
        return False
    methods = CAPABILITY_METHOD_MAP[feature]
    for method in methods:
        base_method = getattr(MusicProvider, method, None)
        provider_method = getattr(type(provider), method, None)
        if provider_method is not None and provider_method is not base_method:
            return True
        if method in getattr(provider, "__dict__", {}):
            return True
    return False


async def _starred_map(tracks: list[Track]) -> dict[str, str | None]:
    """One batch starred check for all tracks of the list.

    Returns a dict track_id -> updated_at | None. Non-starred tracks map to None.
    """
    storage = routes.get_storage()
    keys: list[tuple[str, str]] = []
    track_keys: list[tuple[str, tuple[str, str]]] = []
    for t in tracks:
        key = routes._resolve_track_id(t.id, storage)
        keys.append(key)
        track_keys.append((t.id, key))
    starred_map = await storage.get_starred_map(keys)
    return {track_id: starred_map.get(key) for track_id, key in track_keys}


def _index_entries(indexes_data: list[ArtistIndex]) -> list[IndexEntry]:
    return [
        IndexEntry(
            name=idx.name,
            artist=[artist_entry_from_artist(a) for a in idx.artists],
        )
        for idx in indexes_data
    ]


def _music_folder_ids(values: list[str] | None) -> list[str] | None:
    """Normalize repeated musicFolderId query params; empty means absent."""
    ids = [value.strip() for value in (values or []) if value.strip()]
    return ids or None


async def _index_snapshot(
    library: LibraryService, music_folder_ids: list[str] | None
) -> tuple[list[IndexEntry], str]:
    """Load the getIndexes list and last-modified concurrently."""
    indexes, last_modified = await asyncio.gather(
        library.get_indexes(music_folder_ids=music_folder_ids),
        library.get_library_last_modified(),
    )
    return (
        _index_entries(indexes),
        last_modified or _FALLBACK_LAST_MODIFIED,
    )


async def _artists_snapshot(
    library: LibraryService, music_folder_ids: list[str] | None
) -> tuple[list[IndexEntry], str]:
    """Load the aggregated artist index and last-modified time concurrently."""
    indexes, last_modified = await asyncio.gather(
        library.get_artists(music_folder_ids=music_folder_ids),
        library.get_library_last_modified(),
    )
    return (
        _index_entries(indexes),
        last_modified or _FALLBACK_LAST_MODIFIED,
    )


def _provider_unavailable_response(f: str) -> Response:
    """Return the existing provider-unavailable Subsonic error envelope."""
    return routes.render_response(
        SubsonicErrorResponse(
            error=SubsonicError(code=0, message="No search provider available")
        ),
        f,
    )


# --- Indexes (Artists) ---
@router.get("/getIndexes")
@router.get("/getIndexes.view")
async def get_indexes(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    ifModifiedSince: str | None = Query(None),
    musicFolderId: list[str] | None = Query(None),  # noqa: B008 - repeated Subsonic param
) -> Response:
    library = routes.get_library()
    index_entries, last_modified = await _index_snapshot(
        library, _music_folder_ids(musicFolderId)
    )
    return routes.render_response(
        IndexesResponse(
            indexes=Indexes(lastModified=last_modified, index=index_entries)
        ),
        f,
    )


# --- ID3 artist index ---
@router.get("/getArtists")
@router.get("/getArtists.view")
async def get_artists(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    musicFolderId: list[str] | None = Query(None),  # noqa: B008 - repeated Subsonic param
) -> Response:
    library = routes.get_library()
    try:
        index_entries, last_modified = await _artists_snapshot(
            library, _music_folder_ids(musicFolderId)
        )
    except ProviderUnavailableError as exc:
        logger.warning("get_artists_failed", error=str(exc))
        return _provider_unavailable_response(f)
    return routes.render_response(
        ArtistsResponse(
            artists=Indexes(lastModified=last_modified, index=index_entries)
        ),
        f,
    )


# --- ID3 album artist index ---
@router.get("/getAlbumArtists")
@router.get("/getAlbumArtists.view")
async def get_album_artists(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    musicFolderId: list[str] | None = Query(None),  # noqa: B008 - repeated Subsonic param
) -> Response:
    library = routes.get_library()
    try:
        indexes = await library.get_album_artists(
            music_folder_ids=_music_folder_ids(musicFolderId)
        )
    except ProviderUnavailableError as exc:
        logger.warning("get_album_artists_failed", error=str(exc))
        return _provider_unavailable_response(f)
    return routes.render_response(
        AlbumArtistsResponse(
            albumArtists=AlbumArtists(
                ignoredArticles="",
                index=_index_entries(indexes),
            )
        ),
        f,
    )


# --- Music Directory ---
@router.get("/getMusicDirectory")
@router.get("/getMusicDirectory.view")
async def get_music_directory(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    id: str = Query(...),
) -> Response:
    library = routes.get_library()
    directory = await library.get_music_directory(id)
    if not directory:
        return routes.render_response(
            SubsonicErrorResponse(
                error=SubsonicError(code=70, message="Directory not found")
            ),
            f,
        )
    if directory.degraded:
        return routes.render_response(
            SubsonicErrorResponse(
                error=SubsonicError(
                    code=0, message="Upstream provider error: album list unavailable"
                )
            ),
            f,
        )

    children: list[ChildEntry] = []
    for subdir in directory.subdirectories:
        children.append(
            ChildEntry(
                id=subdir.id,
                title=subdir.name,
                artist=subdir.artist,
                album=subdir.name if ":album:" in subdir.id else None,
                year=subdir.year,
                coverArt=subdir.cover_url,
                isDir=True,
                parent=directory.id,
                albumId=subdir.id if ":album:" in subdir.id else None,
                artistId=subdir.id if ":artist:" in subdir.id else None,
            )
        )

    starred = await _starred_map(directory.children)
    hires = await routes.get_hires_map(directory.children)
    for track in directory.children:
        children.append(
            child_entry_from_track(
                track,
                parent=directory.id,
                starred=starred.get(track.id),
                hires=hires.get(track.id),
            )
        )

    return routes.render_response(
        DirectoryResponse(
            directory=Directory(
                id=directory.id,
                name=directory.name,
                parent=directory.parent,
                coverArt=directory.cover_url,
                albumCount=directory.album_count,
                roles=directory.roles,
                sortName=directory.sort_name,
                musicBrainzId=directory.musicbrainz_id,
                artistImageUrl=directory.artist_image_url,
                child=children,
            )
        ),
        f,
    )


# --- Album ---
@router.get("/getAlbum")
@router.get("/getAlbum.view")
async def get_album(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    id: str = Query(...),
) -> Response:
    library = routes.get_library()
    album = await library.get_album(id)
    if not album:
        return routes.render_response(
            SubsonicErrorResponse(
                error=SubsonicError(code=70, message="Album not found")
            ),
            f,
        )

    starred = await _starred_map(album.tracks)
    hires = await routes.get_hires_map(album.tracks)
    songs = [
        child_entry_from_track(
            track, starred=starred.get(track.id), hires=hires.get(track.id)
        )
        for track in album.tracks
    ]
    raw_artist_id = album.artist_id
    if raw_artist_id is None and album.artist:
        raw_artist_id = f"{album.provider}:{album.artist}"
    artist_id = canonical_entity_id(raw_artist_id, "artist") if raw_artist_id else None

    return routes.render_response(
        AlbumResponse(
            album=AlbumDetail(
                id=canonical_entity_id(album.id, "album"),
                name=album.title,
                coverArt=album.cover_url,
                artist=album.artist,
                artistId=artist_id,
                songCount=album.track_count,
                duration=album.duration_seconds,
                created=iso_created(
                    album.created,
                    album.year,
                    downloaded_at=album.downloaded_at,
                    added_at=album.added_at,
                    changed=album.changed,
                ),
                year=album.year,
                genre=album.genre,
                song=songs,
            )
        ),
        f,
    )


# --- Artist ---
@router.get("/getArtist")
@router.get("/getArtist.view")
async def get_artist(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    id: str = Query(...),
) -> Response:
    library = routes.get_library()
    artist = await library.get_artist(id)
    if not artist:
        return routes.render_response(
            SubsonicErrorResponse(
                error=SubsonicError(code=70, message="Artist not found")
            ),
            f,
        )

    artist_id = canonical_entity_id(artist.id, "artist")
    return routes.render_response(
        ArtistResponse(
            artist=ArtistDetail(
                id=artist_id,
                name=artist.name,
                coverArt=artist.cover_url,
                artistId=artist_id,
                albumCount=artist.album_count,
                roles=artist.roles,
                sortName=artist.sort_name,
                musicBrainzId=artist.musicbrainz_id,
                artistImageUrl=artist.artist_image_url,
                created=iso_created(
                    artist.created,
                    downloaded_at=artist.downloaded_at,
                    added_at=artist.added_at,
                    changed=artist.changed,
                ),
                album=[album_entry_from_album(a) for a in artist.albums],
            )
        ),
        f,
    )


# --- Song ---
@router.get("/getSong")
@router.get("/getSong.view")
async def get_song(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    id: str = Query(...),
) -> Response:
    track = await routes.get_library().get_track(id)
    if track is None:
        return routes.render_response(
            SubsonicErrorResponse(
                error=SubsonicError(code=70, message="Song not found")
            ),
            f,
        )
    hires = await routes.get_hires_map([track])
    return routes.render_response(
        SongResponse(song=child_entry_from_track(track, hires=hires.get(track.id))),
        f,
    )


# --- Similar Songs (radio) ---
async def _similar_songs(
    request: Request, f: str, item_id: str, count: int, field: str
) -> Response:
    provider_id, sep, external_id = item_id.partition(":")
    registry = routes.get_provider_registry()
    provider = registry.get(provider_id) if sep else None
    if not _implements_capability(provider, ProviderFeature.SIMILAR_SONGS):
        from subshim.api.routers.relay import _select_upstream

        upstream = _select_upstream()
        if upstream is None:
            return routes.render_response(
                SimilarSongsResponse(similarSongs=SimilarSongs(song=[])),
                f,
            )
        from urllib.parse import urlencode

        from starlette.requests import Request as StarletteRequest

        items = [(k, v) for k, v in request.query_params.multi_items() if k != "id"]
        items.append(("id", relay_fallback_request_id(item_id)))
        scope = dict(request.scope)
        scope["query_string"] = urlencode(items).encode("utf-8")
        # Upstreams only implement the get-prefixed endpoints, so the no-get
        # aliases must relay the canonical path (keeping a .view suffix).
        path = "getSimilarSongs2" if field == "similarSongs2" else "getSimilarSongs"
        if request.url.path.endswith(".view"):
            path = f"{path}.view"
        return await relay(StarletteRequest(scope, request.receive), path)
    tracks: list[Track] = []
    if provider is None:
        return routes.render_response(
            SimilarSongsResponse(similarSongs=SimilarSongs(song=[])),
            f,
        )
    try:
        tracks = await call_metadata(
            registry, provider, "get_similar_songs", external_id, count=count
        )
    except Exception:
        tracks = []
    hires = await routes.get_hires_map(tracks)
    songs = [child_entry_from_track(t, hires=hires.get(t.id)) for t in tracks]
    if field == "similarSongs2":
        envelope: SimilarSongs2Response | SimilarSongsResponse = SimilarSongs2Response(
            similarSongs2=SimilarSongs(song=songs)
        )
    else:
        envelope = SimilarSongsResponse(similarSongs=SimilarSongs(song=songs))
    return routes.render_response(envelope, f)


@router.get("/getSimilarSongs")
@router.get("/getSimilarSongs.view")
@router.get("/similarSongs")
@router.get("/similarSongs.view")
async def get_similar_songs(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    id: str = Query(...),
    count: int = Query(50),
) -> Response:
    return await _similar_songs(request, f, id, count, "similarSongs")


@router.get("/getSimilarSongs2")
@router.get("/getSimilarSongs2.view")
@router.get("/similarSongs2")
@router.get("/similarSongs2.view")
async def get_similar_songs2(
    request: Request,
    f: str = Depends(routes.get_format),
    client: str = Depends(get_current_client),
    id: str = Query(...),
    count: int = Query(50),
) -> Response:
    return await _similar_songs(request, f, id, count, "similarSongs2")
