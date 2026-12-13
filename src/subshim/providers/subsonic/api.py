from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import httpx

from subshim.core.models import StreamHandle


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
        resp = await self._request("getTrack", {"id": track_id})
        return resp.get("track")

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

    async def stream(self, track_id: str, bitrate: int | None = None) -> StreamHandle:
        """Open a streaming response.

        Returns a StreamHandle with an async iterator of bytes.
        """
        params = {"id": track_id}
        if bitrate:
            params["bitRate"] = str(bitrate)

        # Use a streaming response
        all_params = self._auth_params()
        all_params.update(params)

        async def byte_iterator() -> AsyncIterator[bytes]:
            async with self._client.stream(
                "GET", "/rest/stream", params=all_params
            ) as response:
                response.raise_for_status()
                async for chunk in response.aiter_bytes(8192):
                    yield chunk

        # Fetch the headers for content-type and content-length:
        # first make a HEAD request
        head_resp = await self._client.head("/rest/stream", params=all_params)
        head_resp.raise_for_status()

        content_type = head_resp.headers.get("Content-Type", "audio/mpeg")
        content_length = head_resp.headers.get("Content-Length")
        content_length = int(content_length) if content_length else None

        return StreamHandle(byte_iterator(), content_type, content_length)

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
