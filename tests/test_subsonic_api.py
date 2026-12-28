"""Tests for providers/subsonic/api.py — SubsonicAPI client (no live server)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from subshim.core.models import StreamHandle
from subshim.providers.subsonic.api import SubsonicAPI, SubsonicError

BASE_URL = "http://subsonic.example.com"


def _make_api(transport: httpx.MockTransport) -> SubsonicAPI:
    """Create a SubsonicAPI with a stubbed httpx client (MockTransport)."""
    api = SubsonicAPI(BASE_URL)
    api._client = httpx.AsyncClient(
        transport=transport,
        base_url=api.base_url,
    )
    return api


def _json_response(data: dict[str, Any], status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=data)


def _capture_client_kwargs(
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, Any]:
    captured: dict[str, Any] = {}

    class _FakeAsyncClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            captured.update(kwargs)

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    return captured


# --- upstream TLS options ---


@pytest.mark.asyncio
async def test_client_defaults_to_tls_verification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Default SubsonicAPI client tells httpx to verify upstream TLS."""
    captured = _capture_client_kwargs(monkeypatch)

    api = SubsonicAPI(BASE_URL)

    assert captured["verify"] is True
    await api.close()


@pytest.mark.asyncio
async def test_client_verify_false_disables_tls_verification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """verify=False is passed through to httpx as verify=False."""
    captured = _capture_client_kwargs(monkeypatch)

    api = SubsonicAPI(BASE_URL, verify=False)

    assert captured["verify"] is False
    await api.close()


@pytest.mark.asyncio
async def test_client_ca_bundle_path_is_passed_to_httpx(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A configured ca_bundle becomes httpx's verify path."""
    captured = _capture_client_kwargs(monkeypatch)

    api = SubsonicAPI(BASE_URL, verify=True, ca_bundle="/etc/subshim/ca.pem")

    assert captured["verify"] == "/etc/subshim/ca.pem"
    await api.close()


# --- _auth_params ---


def test_auth_params_username_password() -> None:
    """username+password -> u and p, the t/s fields are absent."""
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
    """token+salt -> t and s, u/p are absent."""
    api = SubsonicAPI(BASE_URL, token="tok", salt="salt")
    params = api._auth_params()
    assert params["t"] == "tok"
    assert params["s"] == "salt"
    assert "u" not in params
    assert "p" not in params


def test_auth_params_token_only() -> None:
    """token only -> t, u/p and s are absent."""
    api = SubsonicAPI(BASE_URL, token="tok")
    params = api._auth_params()
    assert params["t"] == "tok"
    assert "u" not in params
    assert "p" not in params
    assert "s" not in params


# --- _request ---


@pytest.mark.asyncio
async def test_request_get_path_and_query() -> None:
    """_request GET: path /rest/<method>, query has v, c, f and the params."""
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
    # v, c, f are always present
    assert "v=1.16.1" in captured["url"]
    assert "c=subshim" in captured["url"]
    assert "f=json" in captured["url"]
    # the passed params too
    assert "u=user" in captured["url"]
    assert "p=pass" in captured["url"]


@pytest.mark.asyncio
async def test_request_post_form_data() -> None:
    """_request POST: the parameters go in the form (data), not in the query."""
    captured_body: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured_body["url"] = str(request.url)
        captured_body["content"] = request.content
        return _json_response({"subsonic-response": {"status": "ok"}})

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    await api._request("createPlaylist", {"name": "pl"}, http_method="POST")

    # No parameters in the query (besides auth), the body carries form data
    assert "createPlaylist" in captured_body["url"]
    body_text = captured_body["content"].decode()
    assert "name=pl" in body_text


@pytest.mark.asyncio
async def test_request_unsupported_http_method() -> None:
    """Unsupported http_method -> ValueError."""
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
    """status=failed with error.code=40 -> SubsonicError with code=40 and text."""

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
    """ping: response ok -> True."""

    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response({"subsonic-response": {"status": "ok", "ping": "ok"}})

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    assert await api.ping() is True


@pytest.mark.asyncio
async def test_ping_failed_returns_false() -> None:
    """ping: response failed -> False."""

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
    """ping: HTTP error -> False."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="Bad Gateway", request=request)

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    assert await api.ping() is False


# --- wrappers ---


@pytest.mark.asyncio
async def test_search3_returns_full_dict() -> None:
    """search3 -> the whole dict."""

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
    """get_track -> the nested track object."""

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
    """get_track: no nested object -> None."""

    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response({"subsonic-response": {"status": "ok"}})

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    assert await api.get_track("t1") is None


@pytest.mark.asyncio
async def test_get_indexes_returns_indexes() -> None:
    """get_indexes -> the nested indexes object."""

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


@pytest.mark.asyncio
async def test_get_artists_returns_artists() -> None:
    """get_artists -> the nested artists object."""

    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response(
            {
                "subsonic-response": {
                    "status": "ok",
                    "artists": {"index": []},
                }
            }
        )

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    result = await api.get_artists()
    assert result is not None
    assert result == {"index": []}


@pytest.mark.asyncio
async def test_get_artists_missing_returns_none() -> None:
    """get_artists: no nested artists object -> None."""

    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response({"subsonic-response": {"status": "ok"}})

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    assert await api.get_artists() is None


@pytest.mark.asyncio
async def test_get_scan_status_returns_scan_status() -> None:
    """get_scan_status -> the nested scanStatus object."""
    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        return _json_response(
            {
                "subsonic-response": {
                    "status": "ok",
                    "scanStatus": {
                        "scanning": False,
                        "lastScan": "2026-12-20T18:45:00Z",
                    },
                }
            }
        )

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    result = await api.get_scan_status()

    assert "/rest/getScanStatus" in captured["url"]
    assert result == {
        "scanning": False,
        "lastScan": "2026-12-20T18:45:00Z",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("scan_status", [None, "", [], "not-a-dict"])
async def test_get_scan_status_missing_or_malformed_returns_none(
    scan_status: Any,
) -> None:
    payload: dict[str, Any] = {"status": "ok"}
    if scan_status is not None:
        payload["scanStatus"] = scan_status

    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response({"subsonic-response": payload})

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    assert await api.get_scan_status() is None


@pytest.mark.asyncio
async def test_get_scan_status_failed_response_raises_subsonic_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _json_response(
            {
                "subsonic-response": {
                    "status": "failed",
                    "error": {"code": 40, "message": "Not authorized"},
                }
            }
        )

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    with pytest.raises(SubsonicError) as exc_info:
        await api.get_scan_status()

    assert exc_info.value.code == 40


# --- get_album_list2 ---


@pytest.mark.asyncio
async def test_get_album_list2_params() -> None:
    """get_album_list2: URL and the type/size/offset parameters."""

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


@pytest.mark.asyncio
async def test_get_album_list2_sends_year_bounds_only_when_set() -> None:
    """get_album_list2: fromYear/toYear are only sent when not None."""

    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        return _json_response({"subsonic-response": {"status": "ok", "albumList2": {}}})

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    await api.get_album_list2("byYear", 20, 0, from_year=2000, to_year=2010)

    assert "fromYear=2000" in captured["url"]
    assert "toYear=2010" in captured["url"]


@pytest.mark.asyncio
async def test_get_album_list2_omits_year_bounds_when_none() -> None:
    """get_album_list2: no fromYear/toYear when both bounds are None."""

    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        return _json_response({"subsonic-response": {"status": "ok", "albumList2": {}}})

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    await api.get_album_list2("byYear", 20, 0)

    assert "fromYear" not in captured["url"]
    assert "toYear" not in captured["url"]


# --- search3 ---


@pytest.mark.asyncio
async def test_search3_sends_offsets_only_when_non_zero() -> None:
    """search3: songOffset/artistOffset/albumOffset only when non-zero."""

    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        return _json_response(
            {"subsonic-response": {"status": "ok", "searchResult3": {}}}
        )

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    await api.search3("Queen", limit=10, song_offset=5, artist_offset=2, album_offset=7)

    assert "/rest/search3" in captured["url"]
    assert "songOffset=5" in captured["url"]
    assert "artistOffset=2" in captured["url"]
    assert "albumOffset=7" in captured["url"]
    assert "songCount=10" in captured["url"]
    assert "artistCount=10" in captured["url"]
    assert "albumCount=10" in captured["url"]


@pytest.mark.asyncio
async def test_search3_omits_zero_offsets() -> None:
    """search3: zero offsets are not sent upstream."""

    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        return _json_response(
            {"subsonic-response": {"status": "ok", "searchResult3": {}}}
        )

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    await api.search3("Queen")

    assert "songOffset" not in captured["url"]
    assert "artistOffset" not in captured["url"]
    assert "albumOffset" not in captured["url"]


# --- get_random_songs / get_songs_by_genre ---


@pytest.mark.asyncio
async def test_get_random_songs_request() -> None:
    """get_random_songs: size/genre/fromYear/toYear parameters in the query."""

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
    """create_playlist: POST, songId as a repeated parameter."""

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
    """update_playlist: POST, required and optional parameters."""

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
    """delete_playlist: GET, the id parameter."""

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
    """stream: one GET, no HEAD preflight, content is read in full."""

    chunks = [b"chunk1", b"chunk2", b"chunk3"]
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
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
    assert [request.method for request in requests] == ["GET"]


@pytest.mark.asyncio
async def test_stream_bad_id_raises_subsonic_error() -> None:
    """A 200 JSON Subsonic failure is raised with its upstream code/message."""
    body = (
        b'{"subsonic-response":{"status":"failed","error":'
        b'{"code":70,"message":"Song not found"}}}'
    )
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            content=body,
            headers={
                "Content-Type": "application/json",
                "Content-Length": str(len(body)),
            },
            request=request,
        )

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    with pytest.raises(SubsonicError) as exc_info:
        await api.stream("missing")

    assert exc_info.value.code == 70
    assert exc_info.value.message == "Song not found"
    assert [request.method for request in requests] == ["GET"]


@pytest.mark.asyncio
async def test_stream_xml_error_raises_subsonic_error() -> None:
    """A 200 XML Subsonic failure is also turned into SubsonicError."""
    body = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<subsonic-response status="failed">'
        b'<error code="70" message="Song not found"/></subsonic-response>'
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=body,
            headers={"Content-Type": "application/xml"},
            request=request,
        )

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    with pytest.raises(SubsonicError) as exc_info:
        await api.stream("missing")

    assert exc_info.value.code == 70
    assert exc_info.value.message == "Song not found"


@pytest.mark.asyncio
async def test_stream_forwards_range_and_relays_206() -> None:
    """Range is forwarded upstream and 206 metadata is exposed on the handle."""
    payload = bytes(range(64))
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            206,
            content=payload[:16],
            headers={
                "Content-Type": "audio/mpeg",
                "Content-Length": "16",
                "Content-Range": f"bytes 0-15/{len(payload)}",
            },
            request=request,
        )

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    handle = await api.stream("track1", range_header="bytes=0-15")
    assert getattr(handle, "status_code", None) == 206
    assert getattr(handle, "content_range", None) == "bytes 0-15/64"
    assert handle.content_length == 16
    data = b"".join([chunk async for chunk in handle])
    assert data == payload[:16]
    assert len(requests) == 1
    assert requests[0].headers["range"] == "bytes=0-15"


@pytest.mark.asyncio
async def test_stream_with_bitrate() -> None:
    """stream: bitrate is passed in the parameters."""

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
    """get_cover: returns the cover bytes."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"\x89PNG\r\n", request=request)

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    result = await api.get_cover("cover1")
    assert result == b"\x89PNG\r\n"


@pytest.mark.asyncio
async def test_get_album_returns_sub_object() -> None:
    """get_album -> the nested album object."""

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
    """get_artist -> the nested artist object."""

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
    """get_music_directory -> the nested directory object."""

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
    """get_random_songs: the toYear parameter is sent too."""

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
    """get_songs_by_genre: genre/count/offset parameters."""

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
    """get_playlists: a request with no extra parameters."""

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
    """get_playlist: the id parameter."""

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
    """update_playlist: song_ids as repeated standard songIdToAdd params."""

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
    assert "songIdToAdd=s1" in body_text
    assert "songIdToAdd=s2" in body_text


@pytest.mark.asyncio
async def test_update_playlist_standard_add_remove_params() -> None:
    """update_playlist forwards standard add/remove params in fixed order."""
    from urllib.parse import parse_qsl

    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["body"] = request.content.decode()
        return _json_response({"subsonic-response": {"status": "ok"}})

    transport = httpx.MockTransport(handler)
    api = _make_api(transport)

    await api.update_playlist(
        "pl1",
        song_ids=["new1", "new2"],
        song_indexes_to_add=[0, 2],
        remove_song_ids=["old1"],
        remove_song_indexes=[3, 1],
    )

    assert captured["method"] == "POST"
    pairs = parse_qsl(captured["body"], keep_blank_values=True)
    update_pairs = [
        (key, value)
        for key, value in pairs
        if key
        in {
            "playlistId",
            "songIdToAdd",
            "songIndexToAdd",
            "songIdToRemove",
            "songIndexToRemove",
        }
    ]
    assert update_pairs == [
        ("playlistId", "pl1"),
        ("songIdToAdd", "new1"),
        ("songIdToAdd", "new2"),
        ("songIndexToAdd", "0"),
        ("songIndexToAdd", "2"),
        ("songIdToRemove", "old1"),
        ("songIndexToRemove", "3"),
        ("songIndexToRemove", "1"),
    ]


# --- close ---


@pytest.mark.asyncio
async def test_close() -> None:
    """close: closes the httpx client without errors."""
    api = SubsonicAPI(BASE_URL)
    await api.close()  # must not fail


@pytest.mark.asyncio
async def test_stream_http_error_raises_subsonic_error() -> None:
    """A non-2xx upstream stream response becomes a SubsonicError."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="Bad Gateway", request=request)

    api = _make_api(httpx.MockTransport(handler))

    with pytest.raises(SubsonicError) as exc_info:
        await api.stream("track1")

    assert exc_info.value.code == 0
    assert "HTTP 502" in exc_info.value.message


@pytest.mark.parametrize(
    ("content_type", "body", "code", "message"),
    [
        (
            "application/json",
            b'{"subsonic-response":{"status":"failed"}}',
            0,
            "Upstream Subsonic error",
        ),
        (
            "application/json",
            b'{"subsonic-response":{"status":"failed","error":'
            b'{"code":"bad","message":"x"}}}',
            0,
            "x",
        ),
        (
            "application/json",
            b'{"other":1}',
            0,
            "Upstream stream returned non-audio content (application/json)",
        ),
        (
            "application/json",
            b"{not json",
            0,
            "Upstream stream returned non-audio content (application/json)",
        ),
        (
            "text/plain",
            b"",
            0,
            "Upstream stream returned non-audio content (text/plain)",
        ),
        (
            "application/xml",
            b'<subsonic-response status="failed"></subsonic-response>',
            0,
            "Upstream Subsonic error",
        ),
        (
            "application/xml",
            b'<ns:subsonic-response xmlns:ns="urn:x" status="failed">'
            b'<ns:error code="70" message="Song not found"/>'
            b"</ns:subsonic-response>",
            70,
            "Song not found",
        ),
    ],
)
@pytest.mark.asyncio
async def test_stream_non_audio_error_payloads(
    content_type: str, body: bytes, code: int, message: str
) -> None:
    """JSON/XML/plain non-audio stream bodies map to the right SubsonicError."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=body,
            headers={"Content-Type": content_type},
            request=request,
        )

    api = _make_api(httpx.MockTransport(handler))

    with pytest.raises(SubsonicError) as exc_info:
        await api.stream("missing")

    assert exc_info.value.code == code
    assert exc_info.value.message == message
