from __future__ import annotations

import json
import logging
import time
import xml.etree.ElementTree as ET
from collections.abc import AsyncIterator, Sequence
from typing import Any

import httpx

from subshim import __version__
from subshim.core.models import StreamHandle

logger = logging.getLogger(__name__)

_CREDENTIAL_PARAMS = frozenset(
    {
        "u",
        "p",
        "t",
        "s",
        "user",
        "username",
        "password",
        "pass",
        "token",
        "salt",
        "api_key",
        "apikey",
        "access_token",
    }
)


def _sanitize_url(url: httpx.URL) -> str:
    """Return ``url`` with credential query parameters removed."""
    safe = [
        (key, value)
        for key, value in url.params.multi_items()
        if key.lower() not in _CREDENTIAL_PARAMS
    ]
    clean = url.copy_with(query=None)
    if safe:
        clean = clean.copy_with(params=safe)
    return str(clean)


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


def _client_verify(verify: bool, ca_bundle: str) -> bool | str:
    """Translate the upstream TLS config into httpx's ``verify`` argument."""
    if not verify:
        return False
    if ca_bundle:
        return ca_bundle
    return True


class SubsonicAPI:
    """Client for the Subsonic/OpenSubsonic API."""

    def __init__(
        self,
        url: str,
        username: str | None = None,
        password: str | None = None,
        token: str | None = None,
        salt: str | None = None,
        verify: bool = True,
        ca_bundle: str = "",
    ) -> None:
        self.base_url = url.rstrip("/")
        self.username = username
        self.password = password
        self.token = token
        self.salt = salt

        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=30.0,
            headers={"User-Agent": f"Subshim/{__version__}"},
            verify=_client_verify(verify, ca_bundle),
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

        started = time.perf_counter()
        try:
            if http_method == "GET":
                response = await self._client.get(f"/rest/{method}", params=all_params)
            elif http_method == "POST":
                response = await self._client.post(f"/rest/{method}", data=all_params)
            else:
                raise ValueError(f"Unsupported HTTP method: {http_method}")
        except httpx.HTTPError as exc:
            logger.debug(
                "upstream_http",
                extra={
                    "method": http_method,
                    "url": _sanitize_url(httpx.URL(f"{self.base_url}/rest/{method}")),
                    "status": None,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                    "bytes": 0,
                    "error_type": type(exc).__name__,
                },
            )
            raise

        logger.debug(
            "upstream_http",
            extra={
                "method": http_method,
                "url": _sanitize_url(response.request.url),
                "status": response.status_code,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                "bytes": len(response.content),
            },
        )
        response.raise_for_status()
        data = response.json()

        subsonic_resp = data.get("subsonic-response", {})
        if subsonic_resp.get("status") == "failed":
            error = subsonic_resp.get("error", {})
            raise SubsonicError(
                error.get("code", 0),
                error.get("message", "Unknown error"),
                http_status=response.status_code,
            )

        return dict(subsonic_resp)

    async def ping(self) -> bool:
        try:
            await self._request("ping")
            return True
        except (httpx.HTTPError, SubsonicError):
            return False

    async def search3(
        self,
        query: str,
        limit: int = 20,
        artist_count: int = 10,
        album_count: int = 10,
        *,
        song_offset: int = 0,
        artist_offset: int = 0,
        album_offset: int = 0,
    ) -> dict[str, Any]:
        params: dict[str, str | int | list[str]] = {
            "query": query,
            "songCount": limit,
            "artistCount": artist_count,
            "albumCount": album_count,
        }
        if song_offset:
            params["songOffset"] = song_offset
        if artist_offset:
            params["artistOffset"] = artist_offset
        if album_offset:
            params["albumOffset"] = album_offset
        return await self._request("search3", params)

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

    async def get_artists(self) -> dict[str, Any] | None:
        resp = await self._request("getArtists")
        artists = resp.get("artists")
        return dict(artists) if isinstance(artists, dict) else None

    async def get_scan_status(self) -> dict[str, Any] | None:
        """Fetch the upstream scan status (getScanStatus)."""
        resp = await self._request("getScanStatus")
        status = resp.get("scanStatus")
        return dict(status) if isinstance(status, dict) else None

    async def get_album_list2(
        self,
        list_type: str,
        size: int,
        offset: int,
        *,
        from_year: int | None = None,
        to_year: int | None = None,
    ) -> dict[str, Any]:
        """Fetch the album list (getAlbumList2)."""
        params: dict[str, str | int | list[str]] = {
            "type": list_type,
            "size": size,
            "offset": offset,
        }
        if from_year is not None:
            params["fromYear"] = from_year
        if to_year is not None:
            params["toYear"] = to_year
        return await self._request("getAlbumList2", params)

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
        song_indexes_to_add: list[int] | None = None,
        remove_song_ids: list[str] | None = None,
        remove_song_indexes: list[int] | None = None,
    ) -> dict[str, Any]:
        """Update a playlist (updatePlaylist).

        Standard Subsonic updatePlaylist parameters are emitted in a fixed
        order: ``songIdToAdd``, ``songIndexToAdd``, ``songIdToRemove``,
        ``songIndexToRemove``. Each list preserves request order and
        duplicates. A combined remove/add request is sent as one POST with
        every parameter present.
        """
        params: dict[str, Any] = {"playlistId": playlist_id}
        if name is not None:
            params["name"] = name
        if comment is not None:
            params["comment"] = comment
        if song_ids is not None:
            for sid in song_ids:
                params.setdefault("songIdToAdd", []).append(sid)
        if song_indexes_to_add is not None:
            for index in song_indexes_to_add:
                params.setdefault("songIndexToAdd", []).append(str(index))
        if remove_song_ids is not None:
            for sid in remove_song_ids:
                params.setdefault("songIdToRemove", []).append(sid)
        if remove_song_indexes is not None:
            for index in remove_song_indexes:
                params.setdefault("songIndexToRemove", []).append(str(index))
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
        started = time.perf_counter()
        safe_url = _sanitize_url(request.url)
        try:
            response = await self._client.send(request, stream=True)
        except httpx.HTTPError as exc:
            logger.debug(
                "upstream_http",
                extra={
                    "method": "GET",
                    "url": safe_url,
                    "status": None,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                    "bytes": 0,
                    "error_type": type(exc).__name__,
                },
            )
            raise
        status_code = response.status_code

        def log_upstream(bytes_sent: int) -> None:
            logger.debug(
                "upstream_http",
                extra={
                    "method": "GET",
                    "url": safe_url,
                    "status": status_code,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                    "bytes": bytes_sent,
                },
            )

        if status_code == 416:
            content_range = response.headers.get("Content-Range")
            await response.aclose()
            log_upstream(0)
            handle = StreamHandle(_empty_iterator(), "audio/mpeg", 0)
            handle.status_code = 416  # type: ignore[attr-defined]
            handle.content_range = content_range  # type: ignore[attr-defined]
            return handle

        if status_code not in (200, 206):
            body = await response.aread()
            await response.aclose()
            log_upstream(len(body))
            error = _subsonic_error_from_payload(body)
            if error is not None:
                raise SubsonicError(*error, http_status=status_code)
            raise SubsonicError(
                0,
                f"Upstream stream request failed (HTTP {status_code})",
                http_status=status_code,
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
            log_upstream(len(body))
            error = _subsonic_error_from_payload(body)
            if error is not None:
                raise SubsonicError(*error, http_status=status_code)
            raise SubsonicError(
                0,
                "Upstream stream returned non-audio content "
                f"({raw_content_type or 'unknown content type'})",
                http_status=status_code,
            )

        raw_length = _parse_int(response.headers.get("Content-Length"), -1)
        content_length = raw_length if raw_length >= 0 else None
        content_range = (
            response.headers.get("Content-Range") if status_code == 206 else None
        )
        content_type = raw_content_type or "audio/mpeg"

        win_start = 0
        win_end: int | None = None
        if status_code == 206 and content_range:
            try:
                _span = content_range.split(" ", 1)[1]
                _rng, _tot = _span.split("/", 1)
                _a, _b = _rng.split("-", 1)
                win_start = int(_a)
                win_end = int(_b)
                if _tot not in ("*", ""):
                    win_end = min(win_end, int(_tot) - 1)
            except Exception:
                win_start, win_end = 0, None
        elif content_length is not None:
            win_end = content_length - 1

        async def byte_iterator() -> AsyncIterator[bytes]:
            nonlocal response
            total = 0
            attempts = 0
            try:
                while True:
                    try:
                        async for chunk in response.aiter_bytes(8192):
                            total += len(chunk)
                            yield chunk
                        break
                    except httpx.HTTPError:
                        if win_end is None or attempts >= 8:
                            raise
                        attempts += 1
                        await response.aclose()
                        next_pos = win_start + total
                        if next_pos > win_end:
                            break
                        logger.debug(
                            "upstream_stream_resume",
                            extra={
                                "offset": next_pos,
                                "attempt": attempts,
                                "total": win_end + 1,
                            },
                        )
                        resume_request = self._client.build_request(
                            "GET",
                            "/rest/stream",
                            params=all_params,
                            headers={
                                "Range": f"bytes={next_pos}-{win_end}",
                            },
                        )
                        response = await self._client.send(resume_request, stream=True)
                        if response.status_code != 206:
                            await response.aclose()
                            raise
            finally:
                await response.aclose()
                log_upstream(total)

        handle = StreamHandle(byte_iterator(), content_type, content_length)
        if status_code == 206:
            handle.status_code = 206  # type: ignore[attr-defined]
            if content_range is not None:
                handle.content_range = content_range  # type: ignore[attr-defined]
        return handle

    async def get_cover(self, cover_id: str) -> bytes:
        """Fetch the cover art."""
        started = time.perf_counter()
        resp = await self._client.get(
            "/rest/getCoverArt",
            params={**self._auth_params(), "id": cover_id},
        )
        logger.debug(
            "upstream_http",
            extra={
                "method": "GET",
                "url": _sanitize_url(resp.request.url),
                "status": resp.status_code,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                "bytes": len(resp.content),
            },
        )
        resp.raise_for_status()
        return resp.content

    async def close(self) -> None:
        await self._client.aclose()


class SubsonicError(Exception):
    def __init__(self, code: int, message: str, *, http_status: int | None = None):
        self.code = code
        self.message = message
        self.http_status = http_status
        super().__init__(f"Subsonic error {code}: {message}")
