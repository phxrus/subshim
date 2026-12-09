"""Tests for providers/subsonic/api.py — SubsonicAPI client (no live server)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from subshim.core.models import StreamHandle
from subshim.providers.subsonic.api import SubsonicAPI, SubsonicError

BASE_URL = "http://subsonic.example.com"


def _make_api(transport: httpx.MockTransport) -> SubsonicAPI:
    """Создать SubsonicAPI с подменённым httpx-клиентом (MockTransport)."""
    api = SubsonicAPI(BASE_URL)
    api._client = httpx.AsyncClient(
        transport=transport,
        base_url=api.base_url,
    )
    return api


def _json_response(data: dict[str, Any], status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=data)


# --- _auth_params ---


def test_auth_params_username_password() -> None:
    """username+password -> u и p, поля t/s отсутствуют."""
    api = SubsonicAPI(BASE_URL, username="user", password="pass")
    params = api._auth_params()
    assert params["v"] == "1.16.1"
    assert params["c"] == "subshim"
    assert params["f"] == "json"
    assert params["u"] == "user"
    assert params["p"] == "pass"
    assert "t" not in params
    assert "s" not in params


def test_auth_params_token_and_salt() -> None:
    """token+salt -> t и s, u/p отсутствуют."""
    api = SubsonicAPI(BASE_URL, token="tok", salt="salt")
    params = api._auth_params()
    assert params["t"] == "tok"
    assert params["s"] == "salt"
    assert "u" not in params
    assert "p" not in params


def test_auth_params_token_only() -> None:
    """только token -> t, u/p и s отсутствуют."""
    api = SubsonicAPI(BASE_URL, token="tok")
    params = api._auth_params()
    assert params["t"] == "tok"
    assert "u" not in params
    assert "p" not in params
    assert "s" not in params


# --- _request ---


@pytest.mark.asyncio
async def test_request_get_path_and_query() -> None:
    """_request GET: путь /rest/<method>, query содержит v, c, f и переданные params."""
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["method"] = request.method
        return _json_response({"subsonic-response": {"status": "ok", "ping": "ok"}})

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    await api._request("ping", {"u": "user", "p": "pass"})

    assert captured["method"] == "GET"
    assert "/rest/ping" in captured["url"]
    # v, c, f всегда присутствуют
    assert "v=1.16.1" in captured["url"]
    assert "c=subshim" in captured["url"]
    assert "f=json" in captured["url"]
    # переданные params тоже
    assert "u=user" in captured["url"]
    assert "p=pass" in captured["url"]


@pytest.mark.asyncio
async def test_request_post_form_data() -> None:
    """_request POST: параметры уходят в форме (data), а не в query."""
    captured_body: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured_body["url"] = str(request.url)
        captured_body["content"] = request.content
        return _json_response({"subsonic-response": {"status": "ok"}})

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    await api._request("createPlaylist", {"name": "pl"}, http_method="POST")

    # Нет параметров в query (кроме auth), тело содержит form-данные
    assert "createPlaylist" in captured_body["url"]
    body_text = captured_body["content"].decode()
    assert "name=pl" in body_text


@pytest.mark.asyncio
async def test_request_unsupported_http_method() -> None:
    """Неподдерживаемый http_method -> ValueError."""
    api = SubsonicAPI(BASE_URL)
    with pytest.raises(ValueError, match="Unsupported HTTP method"):
        await api._request("ping", http_method="PUT")


@pytest.mark.asyncio
async def test_request_http_500_raises() -> None:
    """HTTP 500 -> raise_for_status -> httpx.HTTPStatusError."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="Internal Server Error", request=request)

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    with pytest.raises(httpx.HTTPStatusError):
        await api._request("ping")


@pytest.mark.asyncio
async def test_request_subsonic_failed_error() -> None:
    """status=failed с error.code=40 -> SubsonicError с code=40 и текстом."""

    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response(
            {
                "subsonic-response": {
                    "status": "failed",
                    "error": {"code": 40, "message": "Invalid username or password"},
                }
            }
        )

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    with pytest.raises(SubsonicError) as exc_info:
        await api._request("ping")
    assert exc_info.value.code == 40
    assert "Invalid username or password" in str(exc_info.value)


# --- ping ---


@pytest.mark.asyncio
async def test_ping_ok_returns_true() -> None:
    """ping: ответ ok -> True."""

    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response({"subsonic-response": {"status": "ok", "ping": "ok"}})

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    assert await api.ping() is True


@pytest.mark.asyncio
async def test_ping_failed_returns_false() -> None:
    """ping: ответ failed -> False."""

    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response(
            {
                "subsonic-response": {
                    "status": "failed",
                    "error": {"code": 1, "message": "x"},
                }
            }
        )

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    assert await api.ping() is False


@pytest.mark.asyncio
async def test_ping_http_error_returns_false() -> None:
    """ping: HTTP-ошибка -> False."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="Bad Gateway", request=request)

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    assert await api.ping() is False


# --- wrappers ---


@pytest.mark.asyncio
async def test_search3_returns_full_dict() -> None:
    """search3 -> весь dict."""

    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response(
            {
                "subsonic-response": {
                    "status": "ok",
                    "searchResult3": {"query": "Queen", "song": []},
                }
            }
        )

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    result = await api.search3("Queen", limit=10)
    assert result["searchResult3"]["query"] == "Queen"


@pytest.mark.asyncio
async def test_get_track_returns_sub_object() -> None:
    """get_track -> вложенный объект track."""

    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response(
            {
                "subsonic-response": {
                    "status": "ok",
                    "track": {"id": "t1", "title": "Track One"},
                }
            }
        )

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    result = await api.get_track("t1")
    assert result is not None
    assert result["id"] == "t1"
    assert result["title"] == "Track One"


@pytest.mark.asyncio
async def test_get_track_missing_returns_none() -> None:
    """get_track: отсутствие вложенного объекта -> None."""

    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response({"subsonic-response": {"status": "ok"}})

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    assert await api.get_track("t1") is None


@pytest.mark.asyncio
async def test_get_indexes_returns_indexes() -> None:
    """get_indexes -> вложенный объект indexes."""

    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response(
            {
                "subsonic-response": {
                    "status": "ok",
                    "indexes": {"index": []},
                }
            }
        )

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    result = await api.get_indexes()
    assert result is not None
    assert result == {"index": []}


# --- get_album_list2 ---


@pytest.mark.asyncio
async def test_get_album_list2_params() -> None:
    """get_album_list2: URL и параметры type/size/offset."""

    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        return _json_response({"subsonic-response": {"status": "ok", "albumList2": {}}})

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    await api.get_album_list2("alphabeticalByName", 20, 0)

    assert "/rest/getAlbumList2" in captured["url"]
    assert "type=alphabeticalByName" in captured["url"]
    assert "size=20" in captured["url"]
    assert "offset=0" in captured["url"]


# --- get_random_songs / get_songs_by_genre ---


@pytest.mark.asyncio
async def test_get_random_songs_request() -> None:
    """get_random_songs: параметры size/genre/fromYear/toYear в query."""

    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        return _json_response(
            {"subsonic-response": {"status": "ok", "randomSongs": {}}}
        )

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    await api.get_random_songs(10, genre="Rock", from_year=2020)

    assert "/rest/getRandomSongs" in captured["url"]
    assert "size=10" in captured["url"]
    assert "genre=Rock" in captured["url"]
    assert "fromYear=2020" in captured["url"]


# --- playlists ---


@pytest.mark.asyncio
async def test_create_playlist_post_with_song_ids() -> None:
    """create_playlist: POST, songId как повторяющийся параметр."""

    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["url"] = str(request.url)
        captured["content"] = request.content
        return _json_response({"subsonic-response": {"status": "ok", "playlist": {}}})

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    await api.create_playlist("MyPlaylist", ["song1", "song2"])

    assert captured["method"] == "POST"
    assert "/rest/createPlaylist" in captured["url"]
    body_text = captured["content"].decode()
    assert "name=MyPlaylist" in body_text
    assert "songId=song1" in body_text
    assert "songId=song2" in body_text


@pytest.mark.asyncio
async def test_update_playlist_post() -> None:
    """update_playlist: POST, обязательные и опциональные параметры."""

    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["url"] = str(request.url)
        captured["content"] = request.content
        return _json_response({"subsonic-response": {"status": "ok"}})

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    await api.update_playlist("pl1", name="New Name", comment="cmt")

    assert captured["method"] == "POST"
    assert "/rest/updatePlaylist" in captured["url"]
    body_text = captured["content"].decode()
    assert "playlistId=pl1" in body_text
    assert "name=New+Name" in body_text or "name=New Name" in body_text
    assert "comment=cmt" in body_text or "comment=cmt" in body_text


@pytest.mark.asyncio
async def test_delete_playlist_get() -> None:
    """delete_playlist: GET, параметр id."""

    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["url"] = str(request.url)
        return _json_response({"subsonic-response": {"status": "ok"}})

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    await api.delete_playlist("pl1")

    assert captured["method"] == "GET"
    assert "/rest/deletePlaylist" in captured["url"]
    assert "id=pl1" in captured["url"]


# --- stream ---


@pytest.mark.asyncio
async def test_stream_returns_iterator_and_reads_content() -> None:
    """stream: возвращает StreamHandle, содержимое читается целиком."""

    chunks = [b"chunk1", b"chunk2", b"chunk3"]

    def handler(request: httpx.Request) -> httpx.Response:
        # HEAD запрос для заголовков
        return httpx.Response(
            200,
            content=b"".join(chunks),
            headers={
                "Content-Type": "audio/mpeg",
                "Content-Length": str(sum(len(c) for c in chunks)),
            },
            request=request,
        )

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    handle = await api.stream("track1")
    assert isinstance(handle, StreamHandle)
    assert handle.content_type == "audio/mpeg"
    assert handle.content_length == sum(len(c) for c in chunks)

    data = b"".join([chunk async for chunk in handle])
    assert data == b"chunk1chunk2chunk3"


@pytest.mark.asyncio
async def test_stream_with_bitrate() -> None:
    """stream: bitrate передаётся в параметрах."""

    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        return httpx.Response(
            200,
            content=b"",
            headers={"Content-Type": "audio/mpeg", "Content-Length": "0"},
            request=request,
        )

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    await api.stream("track1", bitrate=320)

    assert "bitRate=320" in captured["url"]


# --- get_cover ---


@pytest.mark.asyncio
async def test_get_cover_returns_bytes() -> None:
    """get_cover: возвращает байты обложки."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"\x89PNG\r\n", request=request)

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    result = await api.get_cover("cover1")
    assert result == b"\x89PNG\r\n"


@pytest.mark.asyncio
async def test_get_album_returns_sub_object() -> None:
    """get_album -> вложенный объект album."""

    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response(
            {
                "subsonic-response": {
                    "status": "ok",
                    "album": {"id": "a1", "name": "Album One"},
                }
            }
        )

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    result = await api.get_album("a1")
    assert result is not None
    assert result["id"] == "a1"


@pytest.mark.asyncio
async def test_get_artist_returns_sub_object() -> None:
    """get_artist -> вложенный объект artist."""

    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response(
            {
                "subsonic-response": {
                    "status": "ok",
                    "artist": {"id": "ar1", "name": "Artist One"},
                }
            }
        )

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    result = await api.get_artist("ar1")
    assert result is not None
    assert result["id"] == "ar1"


@pytest.mark.asyncio
async def test_get_music_directory_returns_directory() -> None:
    """get_music_directory -> вложенный объект directory."""

    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response(
            {
                "subsonic-response": {
                    "status": "ok",
                    "directory": {"id": "d1", "name": "Dir One"},
                }
            }
        )

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    result = await api.get_music_directory("d1")
    assert result is not None
    assert result["id"] == "d1"


@pytest.mark.asyncio
async def test_get_random_songs_with_to_year() -> None:
    """get_random_songs: параметр toYear тоже отправляется."""

    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        return _json_response({"subsonic-response": {"status": "ok"}})

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    await api.get_random_songs(10, from_year=2020, to_year=2023)

    assert "/rest/getRandomSongs" in captured["url"]
    assert "toYear=2023" in captured["url"]


@pytest.mark.asyncio
async def test_get_songs_by_genre_request() -> None:
    """get_songs_by_genre: параметры genre/count/offset."""

    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        return _json_response({"subsonic-response": {"status": "ok"}})

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    await api.get_songs_by_genre("Rock", 5, offset=10)

    assert "/rest/getSongsByGenre" in captured["url"]
    assert "genre=Rock" in captured["url"]
    assert "count=5" in captured["url"]
    assert "offset=10" in captured["url"]


@pytest.mark.asyncio
async def test_get_playlists_request() -> None:
    """get_playlists: запрос без дополнительных параметров."""

    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        return _json_response({"subsonic-response": {"status": "ok"}})

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    await api.get_playlists()

    assert "/rest/getPlaylists" in captured["url"]


@pytest.mark.asyncio
async def test_get_playlist_request() -> None:
    """get_playlist: параметр id."""

    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        return _json_response({"subsonic-response": {"status": "ok"}})

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    await api.get_playlist("pl1")

    assert "/rest/getPlaylist" in captured["url"]
    assert "id=pl1" in captured["url"]


@pytest.mark.asyncio
async def test_update_playlist_with_song_ids() -> None:
    """update_playlist: song_ids как повторяющийся параметр songId."""

    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["content"] = request.content
        return _json_response({"subsonic-response": {"status": "ok"}})

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    await api.update_playlist("pl1", song_ids=["s1", "s2"])

    assert captured["method"] == "POST"
    body_text = captured["content"].decode()
    assert "songId=s1" in body_text
    assert "songId=s2" in body_text


# --- close ---


@pytest.mark.asyncio
async def test_close() -> None:
    """close: закрывает httpx-клиент без ошибок."""
    api = SubsonicAPI(BASE_URL)
    await api.close()  # не должно падать
