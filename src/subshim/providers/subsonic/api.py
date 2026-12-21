from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from collections.abc import AsyncIterator, Sequence
from typing import Any

import httpx

from subshim.core.models import StreamHandle


def _parse_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _subsonic_error_from_json(payload: dict[str, Any]) -> tuple[int, str] | None:
    response = payload.get("subsonic-response")
    if not isinstance(response, dict):
        return None
    error = response.get("error")
    if isinstance(error, dict):
        return (
            _parse_int(error.get("code"), 0),
            str(error.get("message", "Unknown error")),
        )
    if response.get("status") == "failed":
        return 0, "Upstream Subsonic error"
    return None


def _subsonic_error_from_payload(body: bytes) -> tuple[int, str] | None:
    """Extract (code, message) from a JSON or XML Subsonic error body."""
    text = body.decode("utf-8", errors="replace").strip()
    if not text:
        return None
    if text.startswith("{"):
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict):
            return _subsonic_error_from_json(payload)
    try:
        root = ET.fromstring(text)  # noqa: S314 - upstream error XML, no entity expansion
    except ET.ParseError:
        return None
    error = root.find("error")
    if error is None:
        for child in root:
            if child.tag == "error" or child.tag.endswith("}error"):
                error = child
                break
    if error is not None:
        return (
            _parse_int(error.get("code"), 0),
            error.get("message", "Unknown error"),
        )
    if root.get("status") == "failed":
        return 0, "Upstream Subsonic error"
    return None


async def _empty_iterator() -> AsyncIterator[bytes]:
    if False:  # pragma: no cover - makes this an async generator
        yield b""


class SubsonicAPI:
    """Client for the Subsonic/OpenSubsonic API."""

    def __init__(
        self,
        url: str,
        username: str | None = None,
        password: str | None = None,
        token: str | None = None,
        salt: str | None = None,
    ) -> None:
        self.base_url = url.rstrip("/")
        self.username = username
        self.password = password
        self.token = token
        self.salt = salt

        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=30.0,
            headers={"User-Agent": "Subshim/0.1.0"},
        )

    def _auth_params(self) -> dict[str, str | int | list[str]]:
        """Authentication parameters for requests."""
        params: dict[str, str | int | list[str]] = {
            "v": "1.16.1",
            "c": "subshim",
            "f": "json",
        }

        if self.token and self.salt:
            params["t"] = self.token
            params["s"] = self.salt
        elif self.username and self.password:
            params["u"] = self.username
            params["p"] = self.password
        elif self.token:
            # Token-only (non-standard, but some servers support it)
            params["t"] = self.token

        return params

    async def _request(
        self,
        method: str,
        params: dict[str, str | int | list[str]] | None = None,
        http_method: str = "GET",
    ) -> dict[str, Any]:
        """Execute a request against the Subsonic API."""
        all_params = self._auth_params()
        if params:
            for key, value in params.items():
                if isinstance(value, list):
                    # For repeated parameters (songId) we reuse the same key,
                    # httpx supports lists in params
                    all_params[key] = value
                else:
                    all_params[key] = value

        if http_method == "GET":
            response = await self._client.get(f"/rest/{method}", params=all_params)
        elif http_method == "POST":
            response = await self._client.post(f"/rest/{method}", data=all_params)
        else:
            raise ValueError(f"Unsupported HTTP method: {http_method}")

        response.raise_for_status()
        data = response.json()

        subsonic_resp = data.get("subsonic-response", {})
        if subsonic_resp.get("status") == "failed":
            error = subsonic_resp.get("error", {})
            raise SubsonicError(
                error.get("code", 0), error.get("message", "Unknown error")
            )

        return dict(subsonic_resp)

    async def ping(self) -> bool:
        try:
            await self._request("ping")
            return True
        except (httpx.HTTPError, SubsonicError):
            return False

    async def search3(
        self, query: str, limit: int = 20, artist_count: int = 10, album_count: int = 10
    ) -> dict[str, Any]:
        return await self._request(
            "search3",
            {
                "query": query,
                "songCount": limit,
                "artistCount": artist_count,
                "albumCount": album_count,
            },
        )

    async def get_track(self, track_id: str) -> dict[str, Any] | None:
        resp = await self._request("getSong", {"id": track_id})
        song = resp.get("song")
        if song is None:
            song = resp.get("track")
        return song

    async def get_album(self, album_id: str) -> dict[str, Any] | None:
        resp = await self._request("getAlbum", {"id": album_id})
        return resp.get("album")

    async def get_artist(self, artist_id: str) -> dict[str, Any] | None:
        resp = await self._request("getArtist", {"id": artist_id})
        return resp.get("artist")

    async def get_music_directory(self, dir_id: str) -> dict[str, Any] | None:
        resp = await self._request("getMusicDirectory", {"id": dir_id})
        return resp.get("directory")

    async def get_indexes(self) -> dict[str, Any] | None:
        resp = await self._request("getIndexes")
        return resp.get("indexes")

    async def get_album_list2(
        self, list_type: str, size: int, offset: int
    ) -> dict[str, Any]:
        """Fetch the album list (getAlbumList2)."""
        return await self._request(
            "getAlbumList2",
            {"type": list_type, "size": size, "offset": offset},
        )

    async def get_random_songs(
        self,
        size: int,
        genre: str | None = None,
        from_year: int | None = None,
        to_year: int | None = None,
    ) -> dict[str, Any]:
        """Fetch random tracks (getRandomSongs)."""
        params: dict[str, Any] = {"size": size}
        if genre is not None:
            params["genre"] = genre
        if from_year is not None:
            params["fromYear"] = from_year
        if to_year is not None:
            params["toYear"] = to_year
        return await self._request("getRandomSongs", params)

    async def get_songs_by_genre(
        self, genre: str, count: int, offset: int = 0
    ) -> dict[str, Any]:
        """Fetch the tracks of a genre (getSongsByGenre)."""
        return await self._request(
            "getSongsByGenre", {"genre": genre, "count": count, "offset": offset}
        )

    async def get_playlists(self) -> dict[str, Any]:
        """Fetch the playlist list (getPlaylists)."""
        return await self._request("getPlaylists", {})

    async def get_playlist(self, playlist_id: str) -> dict[str, Any]:
        """Fetch a playlist by ID (getPlaylist)."""
        return await self._request("getPlaylist", {"id": playlist_id})

    async def get_starred2(self) -> dict[str, Any]:
        """Fetch starred songs, albums and artists (getStarred2)."""
        resp = await self._request("getStarred2")
        starred = resp.get("starred2")
        return dict(starred) if isinstance(starred, dict) else {}

    async def _star(
        self,
        method: str,
        *,
        song_ids: Sequence[str] = (),
        album_ids: Sequence[str] = (),
        artist_ids: Sequence[str] = (),
    ) -> None:
        params: dict[str, str | int | list[str]] = {}
        if song_ids:
            params["id"] = list(song_ids)
        if album_ids:
            params["albumId"] = list(album_ids)
        if artist_ids:
            params["artistId"] = list(artist_ids)
        await self._request(method, params)

    async def star(
        self,
        *,
        song_ids: Sequence[str] = (),
        album_ids: Sequence[str] = (),
        artist_ids: Sequence[str] = (),
    ) -> None:
        """Add songs, albums and/or artists to favourites (star)."""
        await self._star(
            "star",
            song_ids=song_ids,
            album_ids=album_ids,
            artist_ids=artist_ids,
        )

    async def unstar(
        self,
        *,
        song_ids: Sequence[str] = (),
        album_ids: Sequence[str] = (),
        artist_ids: Sequence[str] = (),
    ) -> None:
        """Remove songs, albums and/or artists from favourites (unstar)."""
        await self._star(
            "unstar",
            song_ids=song_ids,
            album_ids=album_ids,
            artist_ids=artist_ids,
        )

    async def set_rating(self, track_id: str, rating: int) -> None:
        """Set the user rating (0-5) of a song (setRating)."""
        await self._request("setRating", {"id": track_id, "rating": rating})

    async def scrobble(
        self, track_id: str, *, submission: bool = True, time: int | None = None
    ) -> None:
        """Submit a play or now-playing entry (scrobble)."""
        params: dict[str, str | int | list[str]] = {
            "id": track_id,
            "submission": "true" if submission else "false",
        }
        if time is not None:
            params["time"] = time
        await self._request("scrobble", params)

    async def create_playlist(self, name: str, song_ids: list[str]) -> dict[str, Any]:
        """Create a playlist (createPlaylist)."""
        params: dict[str, Any] = {"name": name}
        for sid in song_ids:
            params.setdefault("songId", []).append(sid)
        return await self._request("createPlaylist", params, http_method="POST")

    async def update_playlist(
        self,
        playlist_id: str,
        *,
        name: str | None = None,
        comment: str | None = None,
        song_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """Update a playlist (updatePlaylist)."""
        params: dict[str, Any] = {"playlistId": playlist_id}
        if name is not None:
            params["name"] = name
        if comment is not None:
            params["comment"] = comment
        if song_ids is not None:
            for sid in song_ids:
                params.setdefault("songId", []).append(sid)
        return await self._request("updatePlaylist", params, http_method="POST")

    async def delete_playlist(self, playlist_id: str) -> dict[str, Any]:
        """Delete a playlist (deletePlaylist)."""
        return await self._request("deletePlaylist", {"id": playlist_id})

    async def stream(
        self,
        track_id: str,
        bitrate: int | None = None,
        range_header: str | None = None,
    ) -> StreamHandle:
        """Open a streaming response with a single GET request.

        The response is inspected before returning the handle: upstream
        Subsonic error envelopes become ``SubsonicError``, and Range headers
        are forwarded and relayed when honoured by the upstream.
        """
        params: dict[str, Any] = {"id": track_id}
        if bitrate:
            params["bitRate"] = str(bitrate)

        all_params = self._auth_params()
        all_params.update(params)
        headers = {"Range": range_header} if range_header else None
        request = self._client.build_request(
            "GET", "/rest/stream", params=all_params, headers=headers
        )
        response = await self._client.send(request, stream=True)

        if response.status_code == 416:
            content_range = response.headers.get("Content-Range")
            await response.aclose()
            handle = StreamHandle(_empty_iterator(), "audio/mpeg", 0)
            handle.status_code = 416  # type: ignore[attr-defined]
            handle.content_range = content_range  # type: ignore[attr-defined]
            return handle

        if response.status_code not in (200, 206):
            status_code = response.status_code
            body = await response.aread()
            await response.aclose()
            error = _subsonic_error_from_payload(body)
            if error is not None:
                raise SubsonicError(*error)
            raise SubsonicError(
                0, f"Upstream stream request failed (HTTP {status_code})"
            )

        raw_content_type = response.headers.get("Content-Type")
        media_type = (
            raw_content_type.split(";", 1)[0].strip().lower()
            if raw_content_type
            else ""
        )
        is_audio = (
            not raw_content_type
            or media_type.startswith("audio/")
            or (media_type in {"application/ogg", "video/mp4"})
        )
        if not is_audio:
            body = await response.aread()
            await response.aclose()
            error = _subsonic_error_from_payload(body)
            if error is not None:
                raise SubsonicError(*error)
            raise SubsonicError(
                0,
                "Upstream stream returned non-audio content "
                f"({raw_content_type or 'unknown content type'})",
            )

        raw_length = _parse_int(response.headers.get("Content-Length"), -1)
        content_length = raw_length if raw_length >= 0 else None
        status_code = response.status_code
        content_range = (
            response.headers.get("Content-Range") if status_code == 206 else None
        )
        content_type = raw_content_type or "audio/mpeg"

        async def byte_iterator() -> AsyncIterator[bytes]:
            try:
                async for chunk in response.aiter_bytes(8192):
                    yield chunk
            finally:
                await response.aclose()

        handle = StreamHandle(byte_iterator(), content_type, content_length)
        if status_code == 206:
            handle.status_code = 206  # type: ignore[attr-defined]
            if content_range is not None:
                handle.content_range = content_range  # type: ignore[attr-defined]
        return handle

    async def get_cover(self, cover_id: str) -> bytes:
        """Fetch the cover art."""
        resp = await self._client.get(
            "/rest/getCoverArt",
            params={**self._auth_params(), "id": cover_id},
        )
        resp.raise_for_status()
        return resp.content

    async def close(self) -> None:
        await self._client.aclose()


class SubsonicError(Exception):
    def __init__(self, code: int, message: str):
        self.code = code
        self.message = message
        super().__init__(f"Subsonic error {code}: {message}")
