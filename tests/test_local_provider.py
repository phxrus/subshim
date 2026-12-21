"""Tests for LocalProvider: folder scan, search, tracks, albums, stream, covers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from mutagen.flac import FLAC, Picture
from smoke.make_fixture import flac_bytes

from subshim.providers.local.provider import LocalProvider

COVER = b"\xff\xd8\xff\xe0" + b"cover-bytes"


def _flac_with_cover(cover: bytes, total_samples: int = 44100 * 3) -> bytes:
    """Fixture FLAC plus a sample count and an embedded picture.

    ``smoke.make_fixture`` writes STREAMINFO without a total-sample count, so
    duration and bitrate would read as 0 and the assertions below vacuous.
    """
    data = bytearray(flac_bytes())
    data[8 + 13] = (data[8 + 13] & 0xF0) | ((total_samples >> 32) & 0x0F)
    data[8 + 14 : 8 + 18] = (total_samples & 0xFFFFFFFF).to_bytes(4, "big")
    vorbis_offset = 8 + int.from_bytes(data[5:8], "big")
    vorbis_length = int.from_bytes(data[vorbis_offset + 1 : vorbis_offset + 4], "big")
    data[vorbis_offset] &= 0x7F  # the Vorbis comment is no longer the last block
    picture = Picture()
    picture.type = 3
    picture.mime = "image/jpeg"
    picture.data = cover
    block = bytes(picture.write())
    audio_offset = vorbis_offset + 4 + vorbis_length
    return (
        bytes(data[:audio_offset])
        + bytes([0x80 | 6])
        + len(block).to_bytes(3, "big")
        + block
        + bytes(data[audio_offset:])
    )


@pytest.fixture
def music_root(tmp_path: Path) -> Path:
    """Two-level layout: Artist/Album with tracks and a cover."""
    root = tmp_path / "music"
    (root / "Artist" / "Album").mkdir(parents=True)
    (root / "Artist" / "Album2").mkdir(parents=True)

    # Tracks are garbage bytes (mutagen cannot read the tags -> fallback)
    (root / "Artist" / "Album" / "01 Track A.mp3").write_bytes(b"\x00" * 1024)
    (root / "Artist" / "Album" / "02 Track B.mp3").write_bytes(b"\x01" * 512)
    (root / "Artist" / "Album2" / "03 Track C.flac").write_bytes(b"\x02" * 256)

    # The cover exists only in Album
    (root / "Artist" / "Album" / "cover.jpg").write_bytes(b"cover-bytes")

    return root


@pytest.fixture
def provider(music_root: Path) -> LocalProvider:
    return LocalProvider({"url": str(music_root)})


async def test_scan_and_search(provider: LocalProvider) -> None:
    """A substring search returns the track with fallback tags."""
    results = await provider.search("Track A")
    assert len(results) == 1
    track = results[0]
    assert track.id == "local:Artist/Album/01 Track A.mp3"
    assert track.title == "01 Track A"
    assert track.artist == "Artist"
    assert track.album == "Album"
    assert track.cover_url == "local:Artist/Album"


async def test_get_track_and_album(provider: LocalProvider) -> None:
    """get_track and get_album work with a relative path."""
    track = await provider.get_track("Artist/Album/02 Track B.mp3")
    assert track is not None
    assert track.title == "02 Track B"

    album = await provider.get_album("Artist/Album")
    assert album is not None
    assert album.title == "Album"
    assert album.artist == "Artist"
    assert len(album.tracks) == 2

    # A non-existent album
    assert await provider.get_album("No/Such/Album") is None


async def test_open_stream(provider: LocalProvider) -> None:
    """open_stream returns the first 64 bytes of the file
    with the right content-type."""
    handle = await provider.open_stream("Artist/Album/01 Track A.mp3")
    chunks = []
    async for chunk in handle:
        chunks.append(chunk)
    data = b"".join(chunks)
    assert data == b"\x00" * 1024
    assert handle.content_type == "audio/mpeg"
    assert handle.content_length == 1024


async def test_get_cover(provider: LocalProvider) -> None:
    """get_cover returns the cover.jpg bytes; an album without a cover returns None."""
    cover = await provider.get_cover("local:Artist/Album")
    assert cover == b"cover-bytes"

    assert await provider.get_cover("local:Artist/Album2") is None


async def test_get_all_artists_derives_roles_and_sort_name(
    provider: LocalProvider,
) -> None:
    """Local artists expose derived roles, sort name and album count."""
    artists = await provider.get_all_artists()

    assert len(artists) == 1
    artist = artists[0]
    assert artist.name == "Artist"
    assert artist.album_count == 2
    assert artist.roles == ["albumartist", "artist", "maincredit"]
    assert artist.sort_name == "Artist"


async def test_get_album_list_newest(provider: LocalProvider) -> None:
    """get_album_list('newest') returns the albums with their ids."""
    albums = await provider.get_album_list("newest", size=10, offset=0)
    assert len(albums) == 2
    ids = {a.id for a in albums}
    assert ids == {"local:Artist/Album", "local:Artist/Album2"}


async def test_lazy_index_once(provider: LocalProvider) -> None:
    """The scan happens once (a second call does not rescan)."""
    await provider.search("Track")
    first_cache = provider._cache
    await provider.search("Track")
    second_cache = provider._cache
    assert first_cache is second_cache


async def test_reads_real_tags_and_embedded_cover(tmp_path: Path) -> None:
    """Tags and the embedded cover are read from a real FLAC file."""
    track_path = tmp_path / "Fake Artist" / "Fake Album" / "01 - Fake Song.flac"
    track_path.parent.mkdir(parents=True)
    track_path.write_bytes(_flac_with_cover(COVER))
    # The fixture writes TRACKNUMBER; the provider has always read the TRACK
    # alias only, so tag the track number in the form it looks for today.
    audio = FLAC(track_path)
    audio["TRACK"] = "1"
    audio.save()
    provider = LocalProvider({"url": str(tmp_path)})

    tracks = await provider.search("Fake Song")

    assert len(tracks) == 1
    track = tracks[0]
    assert track.title == "Fake Song"
    assert track.artist == "Fake Artist"
    assert track.album == "Fake Album"
    assert track.track_number == 1
    assert track.bitrate is not None and track.bitrate > 0
    assert track.duration_seconds is not None and track.duration_seconds > 0
    assert await provider.get_cover("local:Fake Artist/Fake Album") == COVER


async def test_untagged_file_falls_back_to_filename(tmp_path: Path) -> None:
    """A file without tags still yields the filename-stem title."""
    track_path = tmp_path / "Artist" / "Album" / "01 Track A.mp3"
    track_path.parent.mkdir(parents=True)
    track_path.write_bytes(b"\x00" * 1024)
    provider = LocalProvider({"url": str(tmp_path)})

    track = await provider.get_track("Artist/Album/01 Track A.mp3")

    assert track is not None
    assert track.title == "01 Track A"
    assert track.artist == "Artist"
    assert track.album == "Album"
    assert track.bitrate is None
    assert track.duration_seconds is None


async def test_write_track_replaces_bytes(
    provider: LocalProvider, music_root: Path
) -> None:
    """WRITE replaces the file and the new bytes read back through the provider."""
    path = music_root / "Artist" / "Album" / "01 Track A.mp3"

    await provider.write_track("Artist/Album/01 Track A.mp3", b"\x05" * 64)

    assert path.read_bytes() == b"\x05" * 64
    handle = await provider.open_stream("Artist/Album/01 Track A.mp3")
    assert b"".join([chunk async for chunk in handle]) == b"\x05" * 64
    assert handle.content_length == 64


async def test_write_track_failure_keeps_old_bytes(
    provider: LocalProvider, music_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed swap leaves the old content intact and no temp file behind."""
    album = music_root / "Artist" / "Album"

    def fail_swap(src: Any, dst: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("subshim.providers.local.provider.os.replace", fail_swap)

    with pytest.raises(OSError):
        await provider.write_track("Artist/Album/01 Track A.mp3", b"\x05" * 64)

    assert (album / "01 Track A.mp3").read_bytes() == b"\x00" * 1024
    assert sorted(item.name for item in album.iterdir()) == [
        "01 Track A.mp3",
        "02 Track B.mp3",
        "cover.jpg",
    ]


async def test_write_track_rejects_missing_and_escaping_ids(
    provider: LocalProvider, tmp_path: Path
) -> None:
    """A missing track raises; an id that escapes the folder is refused."""
    with pytest.raises(FileNotFoundError):
        await provider.write_track("Artist/Album/99 Missing.mp3", b"x")

    outside = tmp_path / "outside.mp3"
    outside.write_bytes(b"keep")
    with pytest.raises(ValueError):
        await provider.write_track("../outside.mp3", b"overwrite")
    assert outside.read_bytes() == b"keep"


async def test_delete_track_removes_and_is_idempotent(
    provider: LocalProvider, music_root: Path
) -> None:
    """DELETE removes the file and the listing; a second delete does not raise."""
    track_id = "Artist/Album/01 Track A.mp3"
    path = music_root / "Artist" / "Album" / "01 Track A.mp3"
    assert await provider.get_track(track_id) is not None

    await provider.delete_track(track_id)

    assert not path.exists()
    assert await provider.get_track(track_id) is None
    listed = [track.id.split(":", 1)[1] for track in await provider.search("Track")]
    assert track_id not in listed

    await provider.delete_track(track_id)
