from __future__ import annotations

from typing import Any, ClassVar

import httpx

from subshim.core.models import Album, Artist, Playlist, Quality, Track
from subshim.core.provider import (
    MusicProvider,
    ProviderFeature,
    SearchResult,
    StreamHandle,
)
from subshim.providers.subsonic.api import SubsonicAPI, SubsonicError
from subshim.providers.subsonic.models import (
    to_album,
    to_artist,
    to_playlist,
    to_track,
)

_ALBUM_LIST_KEYS = ("albumList2", "albumList")
_SEARCH_RESULT_KEYS = ("searchResult3", "searchResult2", "searchResult")


def _nested_dict(resp: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    """Return the first nested response object under *keys*.

    Falls back to the whole response for legacy flat payloads.
    """
    for key in keys:
        value = resp.get(key)
        if isinstance(value, dict):
            return value
    return resp


def _dict_list(container: dict[str, Any], key: str) -> list[dict[str, Any]]:
    """Return the dict entries of ``container[key]``, or an empty list."""
    value = container.get(key, [])
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


class SubsonicUpstreamProvider(MusicProvider):
    """Provider for connecting to another Subsonic-compatible server."""

    id: ClassVar[str] = "subsonic_upstream"
    name: ClassVar[str] = "Subsonic Upstream"
    transport: ClassVar[str | None] = "http"
    capabilities: ClassVar[frozenset[ProviderFeature]] = frozenset(
        {
            ProviderFeature.SEARCH,
            ProviderFeature.GET_TRACK,
            ProviderFeature.GET_ALBUM,
            ProviderFeature.GET_ARTIST,
            ProviderFeature.STREAM,
            ProviderFeature.COVER_ART,
            ProviderFeature.PLAYLISTS,
            ProviderFeature.STARRED,
            ProviderFeature.RATINGS,
            ProviderFeature.SEARCH_OFFSETS,
            ProviderFeature.ALBUM_LIST_BY_YEAR,
        }
    )

    def __init__(self, config: dict[str, Any]) -> None:
        self._api = SubsonicAPI(
            url=config["url"],
            username=config.get("username"),
            password=config.get("password"),
            token=config.get("token"),
            salt=config.get("salt"),
            verify=config.get("verify", True),
            ca_bundle=config.get("ca_bundle", ""),
        )

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        raw_results = await self._api.search3(query, limit=limit)
        result = _nested_dict(raw_results, _SEARCH_RESULT_KEYS)
        return [to_track(t, self.id) for t in _dict_list(result, "song")]

    async def search_all(
        self,
        query: str,
        *,
        limit: int = 20,
        artist_count: int = 10,
        album_count: int = 10,
    ) -> SearchResult:
        raw_results = await self._api.search3(
            query,
            limit=limit,
            artist_count=artist_count,
            album_count=album_count,
        )
        result = _nested_dict(raw_results, _SEARCH_RESULT_KEYS)
        tracks = [to_track(t, self.id) for t in _dict_list(result, "song")]
        artists = [to_artist(a, self.id) for a in _dict_list(result, "artist")]
        albums = [to_album(a, self.id) for a in _dict_list(result, "album")]
        return SearchResult(tracks=tracks, artists=artists, albums=albums)

    async def search_page(
        self,
        query: str,
        *,
        song_count: int = 20,
        song_offset: int = 0,
        artist_count: int = 10,
        artist_offset: int = 0,
        album_count: int = 10,
        album_offset: int = 0,
    ) -> SearchResult:
        """Page-aware full-text search over the upstream search3 endpoint.

        Forwards songCount/songOffset, artistCount/artistOffset and
        albumCount/albumOffset upstream, honoring all three per-type offsets.
        """
        raw_results = await self._api.search3(
            query,
            limit=song_count,
            song_offset=song_offset,
            artist_count=artist_count,
            artist_offset=artist_offset,
            album_count=album_count,
            album_offset=album_offset,
        )
        result = _nested_dict(raw_results, _SEARCH_RESULT_KEYS)
        tracks = [to_track(t, self.id) for t in _dict_list(result, "song")]
        artists = [to_artist(a, self.id) for a in _dict_list(result, "artist")]
        albums = [to_album(a, self.id) for a in _dict_list(result, "album")]
        return SearchResult(tracks=tracks, artists=artists, albums=albums)

    async def get_track(self, track_id: str) -> Track | None:
        raw = await self._api.get_track(track_id)
        return to_track(raw, self.id) if raw else None

    async def get_album(self, album_id: str) -> Album | None:
        raw = await self._api.get_album(album_id)
        return to_album(raw, self.id) if raw else None

    async def get_artist(self, artist_id: str) -> Artist | None:
        raw = await self._api.get_artist(artist_id)
        return to_artist(raw, self.id) if raw else None

    async def get_all_artists(self) -> list[Artist]:
        """All artists via the upstream getArtists, with getIndexes fallback.

        getArtists returns ArtistID3 entries, which carry the optional
        coverArt/roles/albumCount/sortName/musicBrainzId/artistImageUrl fields;
        older servers that do not implement it fall back to getIndexes.
        """
        payload: dict[str, Any] | None
        try:
            payload = await self._api.get_artists()
        except (SubsonicError, httpx.HTTPError):
            payload = None
        if payload is None:
            payload = await self._api.get_indexes()
        if not payload:
            return []
        artists: list[Artist] = []
        for index in payload.get("index", []):
            if not isinstance(index, dict):
                continue
            raw_artists = index.get("artist", [])
            if not isinstance(raw_artists, list):
                continue
            artists.extend(
                to_artist(a, self.id) for a in raw_artists if isinstance(a, dict)
            )
        return artists

    async def get_library_last_modified(self) -> str | None:
        """Internal optional hook: upstream last scan time.

        Not part of ``MusicProvider`` or plugin_api v1.0; consumed by core
        with ``getattr``. Returns ``getScanStatus.lastScan`` when it is a
        non-empty string, otherwise ``None``.
        """
        status = await self._api.get_scan_status()
        if status is None:
            return None
        last_scan = status.get("lastScan")
        return last_scan if isinstance(last_scan, str) and last_scan else None

    async def get_album_list(
        self, list_type: str, *, size: int = 10, offset: int = 0
    ) -> list[Album]:
        resp = await self._api.get_album_list2(list_type, size, offset)
        result = _nested_dict(resp, _ALBUM_LIST_KEYS)
        return [to_album(a, self.id) for a in _dict_list(result, "album")]

    async def get_album_list_by_year(
        self,
        *,
        from_year: int | None = None,
        to_year: int | None = None,
        size: int = 10,
        offset: int = 0,
    ) -> list[Album]:
        """Album list filtered by release year (Subsonic byYear).

        Forwards type=byYear plus fromYear/toYear only when set to the upstream
        getAlbumList2 endpoint.
        """
        resp = await self._api.get_album_list2(
            "byYear",
            size,
            offset,
            from_year=from_year,
            to_year=to_year,
        )
        result = _nested_dict(resp, _ALBUM_LIST_KEYS)
        return [to_album(a, self.id) for a in _dict_list(result, "album")]

    async def get_random_songs(
        self,
        *,
        size: int = 10,
        genre: str | None = None,
        from_year: int | None = None,
        to_year: int | None = None,
    ) -> list[Track]:
        resp = await self._api.get_random_songs(size, genre, from_year, to_year)
        result = _nested_dict(resp, ("randomSongs",))
        return [to_track(t, self.id) for t in _dict_list(result, "song")]

    async def get_songs_by_genre(
        self, genre: str, *, count: int = 10, offset: int = 0
    ) -> list[Track]:
        resp = await self._api.get_songs_by_genre(genre, count, offset)
        result = _nested_dict(resp, ("songsByGenre",))
        return [to_track(t, self.id) for t in _dict_list(result, "song")]

    async def get_playlists(self) -> list[Playlist]:
        resp = await self._api.get_playlists()
        return [
            to_playlist(p, self.id)
            for p in resp.get("playlists", {}).get("playlist", [])
        ]

    async def get_playlist(self, playlist_id: str) -> Playlist | None:
        resp = await self._api.get_playlist(playlist_id)
        raw = resp.get("playlist")
        return to_playlist(raw, self.id) if raw else None

    def _external_id(self, song_id: str) -> str:
        """Drop this provider's own prefix and song kind from a client track id."""
        prefix = f"{self.id}:"
        if not song_id.startswith(prefix):
            return song_id
        external_id = song_id[len(prefix) :]
        for kind in ("song:", "track:"):
            if external_id.startswith(kind):
                return external_id[len(kind) :]
        return external_id

    def _external_ids(self, song_ids: list[str] | None) -> list[str] | None:
        """Drop this provider's own prefix and song kind from client track ids."""
        if song_ids is None:
            return None
        return [self._external_id(song_id) for song_id in song_ids]

    async def create_playlist(
        self, name: str, *, song_ids: list[str] | None = None
    ) -> Playlist:
        resp = await self._api.create_playlist(name, self._external_ids(song_ids) or [])
        raw = resp.get("playlist")
        if raw is None:
            raise ValueError("Playlist not returned from API")
        return to_playlist(raw, self.id)

    async def update_playlist(
        self,
        playlist_id: str,
        *,
        name: str | None = None,
        comment: str | None = None,
        song_ids: list[str] | None = None,
        song_indexes_to_add: list[int] | None = None,
        remove_song_ids: list[str] | None = None,
        remove_song_indexes: list[int] | None = None,
    ) -> None:
        if remove_song_ids:
            wanted = {self._external_id(song_id) for song_id in remove_song_ids}
            playlist = await self.get_playlist(playlist_id)
            derived = [
                index
                for index, entry in enumerate(playlist.entries if playlist else [])
                if self._external_id(entry.id) in wanted
            ]
            derived.reverse()
            if derived:
                remove_song_indexes = derived + (remove_song_indexes or [])
                remove_song_ids = None
        kwargs: dict[str, Any] = {
            "name": name,
            "comment": comment,
            "song_ids": self._external_ids(song_ids),
        }
        if song_indexes_to_add is not None:
            kwargs["song_indexes_to_add"] = song_indexes_to_add
        if remove_song_ids is not None:
            kwargs["remove_song_ids"] = self._external_ids(remove_song_ids)
        if remove_song_indexes is not None:
            kwargs["remove_song_indexes"] = remove_song_indexes
        await self._api.update_playlist(playlist_id, **kwargs)

    async def delete_playlist(self, playlist_id: str) -> None:
        await self._api.delete_playlist(playlist_id)

    async def get_starred_all(self) -> SearchResult:
        """Starred songs, albums and artists from the upstream getStarred2."""
        raw = await self._api.get_starred2()
        tracks = [to_track(t, self.id) for t in raw.get("song", [])]
        artists = [to_artist(a, self.id) for a in raw.get("artist", [])]
        albums = [to_album(a, self.id) for a in raw.get("album", [])]
        return SearchResult(tracks=tracks, artists=artists, albums=albums)

    async def get_starred(self) -> list[Track]:
        return (await self.get_starred_all()).tracks

    async def star(self, track_id: str) -> None:
        await self._api.star(song_ids=[track_id])

    async def unstar(self, track_id: str) -> None:
        await self._api.unstar(song_ids=[track_id])

    async def star_album(self, album_id: str) -> None:
        await self._api.star(album_ids=[album_id])

    async def unstar_album(self, album_id: str) -> None:
        await self._api.unstar(album_ids=[album_id])

    async def star_artist(self, artist_id: str) -> None:
        await self._api.star(artist_ids=[artist_id])

    async def unstar_artist(self, artist_id: str) -> None:
        await self._api.unstar(artist_ids=[artist_id])

    async def set_rating(self, track_id: str, rating: int) -> None:
        await self._api.set_rating(track_id, rating)

    async def scrobble(
        self, track_id: str, *, submission: bool = True, time: int | None = None
    ) -> None:
        await self._api.scrobble(track_id, submission=submission, time=time)

    async def open_stream(
        self,
        track_id: str,
        *,
        quality: Quality | None = None,
        range_header: str | None = None,
    ) -> StreamHandle:
        # Subsonic stream endpoint supports bitRate parameter for transcoding
        bitrate = None
        if quality == Quality.LOW:
            bitrate = 96
        elif quality == Quality.MEDIUM:
            bitrate = 160
        elif quality == Quality.HIGH:
            bitrate = 320
        # LOSSLESS = no transcoding (bitrate=0 or omit)

        return await self._api.stream(
            track_id, bitrate=bitrate, range_header=range_header
        )

    async def get_cover(self, cover_id: str) -> bytes:
        return await self._api.get_cover(cover_id)

    async def close(self) -> None:
        await self._api.close()
