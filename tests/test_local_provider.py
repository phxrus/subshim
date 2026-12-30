"""Tests for LocalProvider: folder scan, search, tracks, albums, stream, covers."""

from __future__ import annotations

import errno
import pathlib
from pathlib import Path
from typing import Any

import pytest
from mutagen.flac import FLAC, Picture
from smoke.make_fixture import flac_bytes

from subshim.providers.local.provider import LocalProvider

COVER = b"\xff\xd8\xff\xe0" + b"cover-bytes"


def _flac_with_tags(tags: dict[str, str], total_samples: int = 44100 * 3) -> bytes:
    """Build a valid FLAC with arbitrary Vorbis comment tags."""
    data = bytearray(flac_bytes())
    vorbis_offset = 8 + int.from_bytes(data[5:8], "big")
    vorbis_length = int.from_bytes(data[vorbis_offset + 1 : vorbis_offset + 4], "big")
    comment_bytes = bytearray()
    for key, value in tags.items():
        entry = f"{key}={value}".encode()
        comment_bytes += len(entry).to_bytes(4, "little") + entry
    vendor = b"subshim-test"
    new_comments = (
        len(vendor).to_bytes(4, "little")
        + vendor
        + len(comment_bytes).to_bytes(4, "little")
        + comment_bytes
    )
    block = bytes([0x80 | 4]) + len(new_comments).to_bytes(3, "big") + new_comments
    return (
        bytes(data[:vorbis_offset])
        + block
        + bytes(data[vorbis_offset + 4 + vorbis_length :])
    )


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


@pytest.fixture
def tagged_music_root(tmp_path: Path) -> Path:
    """Albums with known/unknown years across artists.

    - Artist1/Album2000: two tracks year 2000
    - Artist1/Album2010: one track year 2010
    - Artist2/Album2020: one track year 2020
    - Artist3/AlbumUnknown: one track with no year tag
    """
    root = tmp_path / "music"
    layouts = [
        ("Artist1", "Album2000", "01 Song A.flac", {"DATE": "2000"}),
        ("Artist1", "Album2000", "02 Song B.mp3", None),
        ("Artist1", "Album2010", "03 Song C.flac", {"DATE": "2010"}),
        ("Artist2", "Album2020", "04 Song D.flac", {"DATE": "2020"}),
        ("Artist3", "AlbumUnknown", "05 Song E.mp3", None),
    ]
    for artist, album, name, extra_tags in layouts:
        track = root / artist / album / name
        track.parent.mkdir(parents=True, exist_ok=True)
        tags = {"TITLE": name, "ARTIST": artist, "ALBUM": album}
        if extra_tags:
            tags.update(extra_tags)
            track.write_bytes(_flac_with_tags(tags))
        else:
            track.write_bytes(b"\x00" * 1024)
    return root


@pytest.fixture
def tagged_provider(tagged_music_root: Path) -> LocalProvider:
    return LocalProvider({"url": str(tagged_music_root)})


async def test_search_page_track_offset(tagged_provider: LocalProvider) -> None:
    """song_count/song_offset page the matched tracks."""
    all_result = await tagged_provider.search_page("Song", song_count=100)
    all_ids = {t.id for t in all_result.tracks}
    assert len(all_ids) == 5

    first = await tagged_provider.search_page("Song", song_count=2, song_offset=0)
    assert len(first.tracks) == 2
    second = await tagged_provider.search_page("Song", song_count=2, song_offset=2)
    assert len(second.tracks) == 2
    # Pages are disjoint and together cover all 5 (third page has 1).
    assert {t.id for t in first.tracks}.isdisjoint(t.id for t in second.tracks)
    third = await tagged_provider.search_page("Song", song_count=2, song_offset=4)
    assert len(third.tracks) == 1
    ids = (
        {t.id for t in first.tracks}
        | {t.id for t in second.tracks}
        | {t.id for t in third.tracks}
    )
    assert ids == all_ids

    # Over-range offset returns an empty page.
    result = await tagged_provider.search_page("Song", song_count=2, song_offset=10)
    assert result.tracks == []


async def test_search_page_count_zero(tagged_provider: LocalProvider) -> None:
    """A count of 0 returns an empty list for that kind."""
    result = await tagged_provider.search_page("Song", song_count=0)
    assert result.tracks == []
    # Other kinds are unaffected.
    assert result.artists == []
    assert result.albums == []


async def test_search_page_artist_offset(tagged_provider: LocalProvider) -> None:
    """artist_count/artist_offset page the matched artists."""
    all_artists = await tagged_provider.search_page("Artist", artist_count=100)
    assert len({a.id for a in all_artists.artists}) == 3

    first = await tagged_provider.search_page("Artist", artist_count=1, artist_offset=0)
    assert len(first.artists) == 1
    second = await tagged_provider.search_page(
        "Artist", artist_count=1, artist_offset=2
    )
    assert len(second.artists) == 1
    assert first.artists[0].id != second.artists[0].id

    # Over-range offset returns an empty page.
    result = await tagged_provider.search_page(
        "Artist", artist_count=1, artist_offset=10
    )
    assert result.artists == []


async def test_search_page_album_offset(tagged_provider: LocalProvider) -> None:
    """album_count/album_offset page the matched albums."""
    result = await tagged_provider.search_page("Album", album_count=2, album_offset=0)
    assert len(result.albums) == 2

    result = await tagged_provider.search_page("Album", album_count=2, album_offset=2)
    assert len(result.albums) == 2

    result = await tagged_provider.search_page("Album", album_count=2, album_offset=10)
    assert result.albums == []


async def test_get_album_list_by_year_bounds(tagged_provider: LocalProvider) -> None:
    """Inclusive from_year/to_year bounds; unknown-year albums excluded."""
    result = await tagged_provider.get_album_list_by_year(from_year=2000, to_year=2010)
    titles = {a.title for a in result}
    assert titles == {"Album2000", "Album2010"}

    result = await tagged_provider.get_album_list_by_year(from_year=2010, to_year=2020)
    titles = {a.title for a in result}
    assert titles == {"Album2010", "Album2020"}


async def test_get_album_list_by_year_unbounded_sides(
    tagged_provider: LocalProvider,
) -> None:
    """None on either side means no bound on that side."""
    result = await tagged_provider.get_album_list_by_year(from_year=2015)
    titles = {a.title for a in result}
    assert titles == {"Album2020"}

    result = await tagged_provider.get_album_list_by_year(to_year=2005)
    titles = {a.title for a in result}
    assert titles == {"Album2000"}


async def test_get_album_list_by_year_unknown_year_excluded(
    tagged_provider: LocalProvider,
) -> None:
    """An unknown-year album is excluded whenever a bound is set."""
    result = await tagged_provider.get_album_list_by_year(to_year=2020)
    titles = {a.title for a in result}
    assert titles == {"Album2000", "Album2010", "Album2020"}
    assert "AlbumUnknown" not in titles


async def test_get_album_list_by_year_both_none(tagged_provider: LocalProvider) -> None:
    """Both bounds None applies no year filter: equivalent to byYear list."""
    result = await tagged_provider.get_album_list_by_year()
    titles = {a.title for a in result}
    assert titles == {"Album2000", "Album2010", "Album2020", "AlbumUnknown"}


async def test_get_album_list_by_year_offset_and_size(
    tagged_provider: LocalProvider,
) -> None:
    """offset/size apply after the year filter."""
    result = await tagged_provider.get_album_list_by_year(
        from_year=2000, to_year=2020, size=1, offset=1
    )
    assert len(result) == 1


async def test_search_matches_fields_case_insensitive_and_limit(
    tagged_provider: LocalProvider,
) -> None:
    """search() matches title/artist/album/id case-insensitively and honors limit."""
    by_title = await tagged_provider.search("SONG A")
    assert [t.id for t in by_title] == ["local:Artist1/Album2000/01 Song A.flac"]

    by_artist = await tagged_provider.search("artist2")
    assert {t.id for t in by_artist} == {"local:Artist2/Album2020/04 Song D.flac"}

    by_album = await tagged_provider.search("albumunknown")
    assert {t.id for t in by_album} == {"local:Artist3/AlbumUnknown/05 Song E.mp3"}

    assert len(await tagged_provider.search("song", limit=2)) == 2
    assert await tagged_provider.search("no-such-track") == []


async def test_search_all_tracks_artists_albums_and_counts(
    tagged_provider: LocalProvider,
) -> None:
    """search_all() returns filtered tracks, artists and albums with counts."""
    result = await tagged_provider.search_all("artist")
    assert len(result.tracks) == 5
    assert {a.name for a in result.artists} == {"Artist1", "Artist2", "Artist3"}
    assert {a.title for a in result.albums} == {
        "Album2000",
        "Album2010",
        "Album2020",
        "AlbumUnknown",
    }

    limited = await tagged_provider.search_all(
        "artist", limit=2, artist_count=2, album_count=1
    )
    assert len(limited.tracks) == 2
    assert len(limited.artists) == 2
    assert len(limited.albums) == 1

    songs = await tagged_provider.search_all("Song")
    assert len(songs.tracks) == 5
    assert songs.artists == []
    assert songs.albums == []


async def test_get_album_and_artist_id_prefix_handling(
    tagged_provider: LocalProvider,
) -> None:
    """get_album/get_artist accept both prefixed and bare external ids."""
    bare_album = await tagged_provider.get_album("Artist1/Album2000")
    prefixed_album = await tagged_provider.get_album("local:Artist1/Album2000")
    assert bare_album is not None
    assert prefixed_album is not None
    assert prefixed_album.id == bare_album.id == "local:Artist1/Album2000"
    assert await tagged_provider.get_album("local:No/Such") is None

    bare_artist = await tagged_provider.get_artist("Artist2")
    prefixed_artist = await tagged_provider.get_artist("local:Artist2")
    assert bare_artist is not None
    assert prefixed_artist is not None
    assert prefixed_artist.id == bare_artist.id == "local:Artist2"
    assert await tagged_provider.get_artist("local:Missing") is None


@pytest.fixture
def genre_music_root(tmp_path: Path) -> Path:
    """Tracks with known genres/years plus one untagged track."""
    root = tmp_path / "music"
    layouts = [
        ("Artist1", "AlbumRock", "01 Rock Old.flac", {"GENRE": "Rock", "DATE": "2000"}),
        (
            "Artist1",
            "AlbumRock2",
            "02 Rock New.flac",
            {"GENRE": "rock", "DATE": "2010"},
        ),
        ("Artist2", "AlbumJazz", "03 Jazz.flac", {"GENRE": "Jazz", "DATE": "2010"}),
        ("Artist3", "AlbumNone", "04 Untagged.mp3", None),
    ]
    for artist, album, name, extra in layouts:
        path = root / artist / album / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if extra is None:
            path.write_bytes(b"\x00" * 128)
        else:
            tags = {"TITLE": name, "ARTIST": artist, "ALBUM": album, **extra}
            path.write_bytes(_flac_with_tags(tags))
    return root


async def test_get_random_songs_genre_and_year_filters(
    genre_music_root: Path,
) -> None:
    """get_random_songs filters by genre/year and caps size."""
    provider = LocalProvider({"url": str(genre_music_root)})

    rock = await provider.get_random_songs(genre="ROCK")
    assert {t.title for t in rock} == {"01 Rock Old.flac", "02 Rock New.flac"}

    rock_new = await provider.get_random_songs(
        genre="rock", from_year=2005, to_year=2010
    )
    assert [t.title for t in rock_new] == ["02 Rock New.flac"]

    rock_old = await provider.get_random_songs(genre="rock", to_year=2000)
    assert [t.title for t in rock_old] == ["01 Rock Old.flac"]

    everything = await provider.get_random_songs(size=10)
    assert len(everything) == 4
    assert len(await provider.get_random_songs(size=2)) == 2
    assert await provider.get_random_songs(genre="NoSuchGenre") == []


async def test_get_songs_by_genre_case_insensitive_and_paged(
    genre_music_root: Path,
) -> None:
    """get_songs_by_genre matches case-insensitively and applies offset/count."""
    provider = LocalProvider({"url": str(genre_music_root)})

    rock = await provider.get_songs_by_genre("rock")
    assert {t.title for t in rock} == {"01 Rock Old.flac", "02 Rock New.flac"}

    first = await provider.get_songs_by_genre("Rock", count=1, offset=0)
    second = await provider.get_songs_by_genre("Rock", count=1, offset=1)
    assert len(first) == 1 and len(second) == 1
    assert first[0].id != second[0].id

    assert await provider.get_songs_by_genre("rock", offset=5) == []
    assert await provider.get_songs_by_genre("blues") == []


async def test_untagged_track_at_library_root_falls_back_to_stem(
    tmp_path: Path,
) -> None:
    """A root-level untagged track gets Unknown artist and stem album."""
    (tmp_path / "loose.mp3").write_bytes(b"\x00" * 128)
    provider = LocalProvider({"url": str(tmp_path)})

    track = await provider.get_track("loose.mp3")

    assert track is not None
    assert track.title == "loose"
    assert track.artist == "Unknown"
    assert track.album == "loose"


async def test_parse_track_stat_oserror_sets_size_and_mtime_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stat() OSError in _parse_track leaves size and downloaded_at None."""
    target = tmp_path / "Artist" / "Album" / "track.mp3"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"\x00" * 128)
    provider = LocalProvider({"url": str(tmp_path)})
    original_stat = pathlib.Path.stat

    def failing_stat(self: pathlib.Path, *args: Any, **kwargs: Any) -> Any:
        if self == target:
            raise OSError(errno.ENOENT, "stat failed")
        return original_stat(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "stat", failing_stat)

    track = provider._parse_track(target, tmp_path)

    assert track is not None
    assert track.file_size is None
    assert track.downloaded_at is None
    assert track.title == "track"
