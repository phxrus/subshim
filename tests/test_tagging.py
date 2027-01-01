"""Tests for writing tags via mutagen on synthetic audio files.

The fixtures are generated in the test (base64/binary constants): mp3/m4a/ogg/flac
that are minimally valid for mutagen. It checks writing and reading fields,
cover behaviour (embed_cover, size limit), preservation of old tags
and the error on an unknown format.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from mutagen import MutagenError
from mutagen.flac import FLAC
from mutagen.id3 import ID3, TCON, TSRC, TXXX
from mutagen.mp4 import MP4
from mutagen.ogg import OggPage
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis

from subshim.adapters import tagging
from subshim.adapters.tagging import read_tags
from subshim.core.models import TrackMetadata
from subshim.core.tagging import apply_tags
from subshim.providers.local.provider import LocalProvider

COVER = b"\xff\xd8\xff\xe0" + b"\x00" * 32  # jpeg stub
COVER_BIG = b"\xff\xd8" + b"\x00" * 4096


def _syncsafe(n: int) -> bytes:
    return bytes([(n >> 21) & 0x7F, (n >> 14) & 0x7F, (n >> 7) & 0x7F, n & 0x7F])


# --- MP3: ID3v2.3 header, size 0, padding ---
def _mp3_data() -> bytes:
    return b"ID3\x03\x00\x00" + _syncsafe(0) + b"\x00" * 64


def _mp3_readable_data() -> bytes:
    """MPEG-1 Layer III frames so mutagen.File() can read MP3 tags."""
    return (b"\xff\xfb\x90\x00" + b"\x00" * 413) * 4


# --- M4A: ftyp + moov(mvhd) ---
def _m4a_data() -> bytes:
    mvhd = struct.pack(">I4sI", 108, b"mvhd", 0)
    mvhd += struct.pack(">IIII", 0, 0, 1000, 0)
    mvhd += struct.pack(">IhH", 0x00010000, 0x0100, 0)
    mvhd += b"\x00" * 8 + b"\x00" * 36 + b"\x00" * 24 + struct.pack(">I", 2)
    moov = struct.pack(">I", 8 + len(mvhd)) + b"moov" + mvhd
    ftyp = (
        struct.pack(">I", 28)
        + b"ftyp"
        + b"M4A "
        + struct.pack(">I", 0)
        + b"M4A mp42isom"
    )
    return ftyp + moov


# --- FLAC: fLaC + STREAMINFO (last block, type 0) ---
def _flac_data() -> bytes:
    st = bytearray(34)
    st[0:2] = (4096).to_bytes(2, "big")
    st[2:4] = (4096).to_bytes(2, "big")
    st[4:10] = b"\x00" * 6
    st[10:12] = (44100 >> 4).to_bytes(2, "big")
    st[12] = ((44100 & 0xF) << 4) | ((2 - 1) << 1) | 0
    st[13:18] = (15 << 36).to_bytes(5, "big")
    st[18:34] = b"\x00" * 16
    return b"fLaC" + b"\x80" + (34).to_bytes(3, "big") + bytes(st)


# --- OGG: OggS with the ID header page (BOS) + the comment page ---
def _ogg_page(packet: bytes, serial: int, seq: int, htype: int = 0) -> bytes:
    segs = (len(packet) + 254) // 255
    laces = b"\xff" * (segs - 1) + bytes([len(packet) - 255 * (segs - 1)])
    page = struct.pack("<4sBBqIIi", b"OggS", 0, htype, 0, serial, seq, 0)
    page += bytes([segs]) + laces + packet
    crc = zlib.crc32(page) & 0xFFFFFFFF
    return page[:22] + struct.pack("<I", crc) + page[26:]


def _ogg_data() -> bytes:
    ident = b"\x01vorbis" + struct.pack("<I", 0) + bytes([2]) + struct.pack("<I", 44100)
    ident += struct.pack("<i", -1) * 3 + bytes([0xB8, 0x01])
    vendor = b"subshim-test"
    comment = (
        b"\x03vorbis"
        + struct.pack("<I", len(vendor))
        + vendor
        + struct.pack("<I", 0)
        + b"\x01"
    )
    return _ogg_page(ident, 1, 0, htype=0x02) + _ogg_page(comment, 1, 1)


def _opus_data() -> bytes:
    """Minimal valid Ogg Opus file (OpusHead + one OpusTags comment page)."""

    def page(packet: bytes, serial: int, seq: int, first: bool) -> bytes:
        pg = OggPage()
        pg.packets = [packet]
        pg.complete = True
        pg.serial = serial
        pg.sequence = seq
        pg.first = first
        return cast(bytes, pg.write())

    head = b"OpusHead" + struct.pack("<BBHIhB", 1, 2, 8000, 48000, 0, 0)
    vendor = b"subshim-test"
    tags = b"OpusTags" + struct.pack("<I", len(vendor)) + vendor
    tags += struct.pack("<I", 0)  # no user comment fields
    tags += b"\x01"  # framing bit
    return page(head, 1, 0, first=True) + page(tags, 1, 1, first=False)


@pytest.fixture
def audio_files(tmp_path: Path) -> dict[str, Path]:
    files = {
        "mp3": tmp_path / "track.mp3",
        "ogg": tmp_path / "track.ogg",
        "opus": tmp_path / "track.opus",
        "flac": tmp_path / "track.flac",
        "m4a": tmp_path / "track.m4a",
        "m4b": tmp_path / "track.m4b",
        "mp4": tmp_path / "track.mp4",
    }
    files["mp3"].write_bytes(_mp3_data())
    files["ogg"].write_bytes(_ogg_data())
    files["opus"].write_bytes(_opus_data())
    files["flac"].write_bytes(_flac_data())
    files["m4a"].write_bytes(_m4a_data())
    files["m4b"].write_bytes(_m4a_data())
    files["mp4"].write_bytes(_m4a_data())
    return files


def _metadata() -> TrackMetadata:
    return TrackMetadata(
        title="Test Title",
        artist="Test Artist",
        album_artist="Test Album Artist",
        album="Test Album",
        track_number=3,
        total_tracks=12,
        disc_number=1,
        total_discs=2,
        year=2020,
        genre="Rock",
        isrc="USRC12345678",
        explicit=True,
        artist_genres=["Rock", "Alternative"],
    )


def _load(path: Path) -> Any:
    suffix = path.suffix.lower()
    if suffix == ".mp3":
        return ID3(path)
    if suffix == ".opus":
        return OggOpus(path)
    if suffix == ".ogg":
        return OggVorbis(path)
    if suffix == ".flac":
        return FLAC(path)
    return MP4(path)


_MP4_ALIASES = {
    "TITLE": "©nam",
    "ARTIST": "©art",
    "ALBUM": "©alb",
    "ALBUMARTIST": "aART",
    "GENRE": "©gen",
    "DATE": "©day",
}


def _read(tags: Any, key: str) -> Any:
    if isinstance(tags, MP4):
        key = _MP4_ALIASES.get(key, key)
    if isinstance(tags, ID3):
        frame = tags.get(key)
        return str(frame.text[0]) if frame is not None else None
    value = tags.get(key)
    if isinstance(value, list) and len(value) == 1:
        return value[0]
    return value


def _read_mp4_freeform(tags: MP4, key: str) -> list[str] | None:
    value = tags.get(key)
    if isinstance(value, list) and value:
        return [
            raw.decode("utf-8") if isinstance(raw, bytes) else str(raw) for raw in value
        ]
    return None


def _read_id3_txxx(tags: ID3, desc: str) -> list[str] | None:
    frame = tags.get(f"TXXX:{desc}")
    if frame is None:
        return None
    return list(frame.text)


@pytest.mark.parametrize("fmt", ["mp3", "ogg", "opus", "flac", "m4a"])
def test_basic_tags(audio_files: dict[str, Path], fmt: str) -> None:
    path = audio_files[fmt]
    apply_tags(path, _metadata(), cover_bytes=COVER)

    tags = _load(path)
    assert _read(tags, "TIT2" if fmt == "mp3" else "TITLE") == "Test Title"
    assert _read(tags, "TPE1" if fmt == "mp3" else "ARTIST") == "Test Artist"
    assert _read(tags, "TALB" if fmt == "mp3" else "ALBUM") == "Test Album"
    assert _read(tags, "TPE2" if fmt == "mp3" else "ALBUMARTIST") == "Test Album Artist"
    assert _read(tags, "TCON" if fmt == "mp3" else "GENRE") == "Rock"

    year_key = "TDRC" if fmt == "mp3" else "DATE"
    assert _read(tags, year_key) == "2020"


@pytest.mark.parametrize("fmt", ["mp3", "ogg", "opus", "flac", "m4a"])
def test_numbering_explicit_isrc(audio_files: dict[str, Path], fmt: str) -> None:
    path = audio_files[fmt]
    apply_tags(path, _metadata(), cover_bytes=COVER)

    tags = _load(path)
    if fmt == "mp3":
        assert _read(tags, "TRCK") == "3/12"
        assert _read(tags, "TPOS") == "1/2"
        assert _read(tags, "TSRC") == "USRC12345678"
        assert _read(tags, "TXXX:EXPLICIT") == "1"
        assert _read_id3_txxx(tags, "ARTIST_GENRES") == ["Rock", "Alternative"]
    elif fmt == "m4a":
        assert tags["trkn"][0] == (3, 12)
        assert tags["disk"][0] == (1, 2)
        assert tags["rtng"][0] == 1
        assert _read_mp4_freeform(tags, "----:com.apple.iTunes:ISRC") == [
            "USRC12345678"
        ]
        assert _read_mp4_freeform(tags, "----:com.apple.iTunes:ARTIST_GENRES") == [
            "Rock",
            "Alternative",
        ]
    else:
        assert _read(tags, "TRACKNUMBER") == "3"
        assert _read(tags, "TOTALTRACKS") == "12"
        assert _read(tags, "DISCNUMBER") == "1"
        assert _read(tags, "TOTALDISCS") == "2"
        assert _read(tags, "ISRC") == "USRC12345678"
        assert _read(tags, "EXPLICIT") == "1"
        assert _read(tags, "ARTIST_GENRES") == ["Rock", "Alternative"]


@pytest.mark.parametrize("fmt", ["mp3", "ogg", "opus", "flac", "m4a"])
def test_r128_written_when_supplied(audio_files: dict[str, Path], fmt: str) -> None:
    """r128 (not on TrackMetadata) is written when passed explicitly."""
    path = audio_files[fmt]
    apply_tags(path, _metadata(), cover_bytes=COVER, r128=-14.5)

    tags = _load(path)
    if fmt == "mp3":
        assert _read_id3_txxx(tags, "R128") == ["-14.5"]
    elif fmt == "m4a":
        assert _read_mp4_freeform(tags, "----:com.apple.iTunes:R128") == ["-14.5"]
    else:
        assert _read(tags, "R128") == "-14.5"


def _mp3_data_no_header() -> bytes:
    """MPEG audio frame bytes with no ID3 header at all."""
    return b"\xff\xf3\x90\x00" + b"\x00" * 300


def test_apply_tags_mp3_without_id3_header(tmp_path: Path) -> None:
    """B1: mp3 without an ID3 header gets tags written (no ID3NoHeaderError)."""
    path = tmp_path / "track.mp3"
    path.write_bytes(_mp3_data_no_header())
    meta = TrackMetadata(title="No Header", artist="No Artist", album="No Album")
    apply_tags(path, meta, cover_bytes=COVER)

    tags = ID3(path)
    assert _read(tags, "TIT2") == "No Header"
    assert _read(tags, "TPE1") == "No Artist"
    assert _read(tags, "TALB") == "No Album"
    assert tags.get("APIC:Cover") is not None


def test_replaygain_math_from_extra(tmp_path: Path) -> None:
    """B2: ReplayGain frames from metadata.extra: i=-7.07, tp=1.48."""
    path = tmp_path / "track.mp3"
    path.write_bytes(_mp3_data())
    meta = TrackMetadata(
        title="RG", artist="A", extra={"r128": -7.07, "r128_peak": 1.48}
    )
    apply_tags(path, meta)

    tags = ID3(path)
    assert _read_id3_txxx(tags, "R128") == ["-7.07"]
    assert _read_id3_txxx(tags, "REPLAYGAIN_TRACK_GAIN") == ["-10.93 dB"]
    assert _read_id3_txxx(tags, "REPLAYGAIN_REFERENCE_LOUDNESS") == ["-18.0 LUFS"]
    assert _read_id3_txxx(tags, "REPLAYGAIN_TRACK_PEAK") == ["1.185769"]


def test_replaygain_peak_not_clamped(tmp_path: Path) -> None:
    """B2: positive true peak stays linear (may exceed 1)."""
    path = tmp_path / "track.mp3"
    path.write_bytes(_mp3_data())
    meta = TrackMetadata(
        title="RG", artist="A", extra={"r128": -10.0, "r128_peak": 3.0}
    )
    apply_tags(path, meta)
    tags = ID3(path)
    assert _read_id3_txxx(tags, "REPLAYGAIN_TRACK_PEAK") == [f"{10 ** (3.0 / 20):.6f}"]


def test_replaygain_missing_r128_writes_none(tmp_path: Path) -> None:
    """B2: missing r128 -> no ReplayGain frames (R128 not written either)."""
    path = tmp_path / "track.mp3"
    path.write_bytes(_mp3_data())
    meta = TrackMetadata(title="RG", artist="A")
    apply_tags(path, meta)

    tags = ID3(path)
    assert _read_id3_txxx(tags, "R128") is None
    assert _read_id3_txxx(tags, "REPLAYGAIN_TRACK_GAIN") is None
    assert _read_id3_txxx(tags, "REPLAYGAIN_REFERENCE_LOUDNESS") is None
    assert _read_id3_txxx(tags, "REPLAYGAIN_TRACK_PEAK") is None


def test_replaygain_r128_without_peak(tmp_path: Path) -> None:
    """B2: r128 without peak writes R128 but no standard ReplayGain frames."""
    path = tmp_path / "track.mp3"
    path.write_bytes(_mp3_data())
    meta = TrackMetadata(title="RG", artist="A", extra={"r128": -14.5})
    apply_tags(path, meta)

    tags = ID3(path)
    assert _read_id3_txxx(tags, "R128") == ["-14.5"]
    assert _read_id3_txxx(tags, "REPLAYGAIN_TRACK_GAIN") is None
    assert _read_id3_txxx(tags, "REPLAYGAIN_REFERENCE_LOUDNESS") is None
    assert _read_id3_txxx(tags, "REPLAYGAIN_TRACK_PEAK") is None


@pytest.mark.parametrize("fmt", ["ogg", "opus", "flac"])
def test_replaygain_vorbis_formats(audio_files: dict[str, Path], fmt: str) -> None:
    """B2: Vorbis comment formats get the same ReplayGain keys."""
    path = audio_files[fmt]
    meta = TrackMetadata(
        title="RG", artist="A", extra={"r128": -7.07, "r128_peak": 1.48}
    )
    apply_tags(path, meta)

    tags = _load(path)
    assert tags["R128"] == ["-7.07"]
    assert tags["REPLAYGAIN_TRACK_GAIN"] == ["-10.93 dB"]
    assert tags["REPLAYGAIN_REFERENCE_LOUDNESS"] == ["-18.0 LUFS"]
    assert tags["REPLAYGAIN_TRACK_PEAK"] == ["1.185769"]


@pytest.mark.parametrize("fmt", ["m4a", "m4b", "mp4"])
def test_replaygain_mp4_atoms(audio_files: dict[str, Path], fmt: str) -> None:
    """B2: MP4 free-form atoms for ReplayGain."""
    path = audio_files[fmt]
    meta = TrackMetadata(
        title="RG", artist="A", extra={"r128": -7.07, "r128_peak": 1.48}
    )
    apply_tags(path, meta)

    tags = MP4(path)
    assert _read_mp4_freeform(tags, "----:com.apple.iTunes:R128") == ["-7.07"]
    assert _read_mp4_freeform(tags, "----:com.apple.iTunes:replaygain_track_gain") == [
        "-10.93 dB"
    ]
    assert _read_mp4_freeform(tags, "----:com.apple.iTunes:replaygain_track_peak") == [
        "1.185769"
    ]


@pytest.mark.parametrize("fmt", ["mp3", "ogg", "opus", "flac", "m4a"])
def test_r128_not_written_when_none(audio_files: dict[str, Path], fmt: str) -> None:
    """r128=None -> no R128 tag written."""
    path = audio_files[fmt]
    apply_tags(path, _metadata(), cover_bytes=COVER, r128=None)

    tags = _load(path)
    if fmt == "mp3":
        assert _read_id3_txxx(tags, "R128") is None
    elif fmt == "m4a":
        assert _read_mp4_freeform(tags, "----:com.apple.iTunes:R128") is None
    else:
        assert tags.get("R128") is None


@pytest.mark.parametrize("fmt", ["mp3", "ogg", "opus", "flac", "m4a"])
def test_cover_embed_false(audio_files: dict[str, Path], fmt: str) -> None:
    path = audio_files[fmt]
    apply_tags(path, _metadata(), embed_cover=False, cover_bytes=COVER)

    tags = _load(path)
    if fmt == "mp3":
        assert "APIC" not in tags
    elif fmt == "flac":
        assert len(tags.pictures) == 0
    elif fmt == "m4a":
        assert "covr" not in tags
    else:
        assert "METADATA_BLOCK_PICTURE" not in tags
    assert _read(tags, "TIT2" if fmt == "mp3" else "TITLE") == "Test Title"


@pytest.mark.parametrize("fmt", ["mp3", "ogg", "opus", "flac", "m4a"])
def test_cover_without_bytes(audio_files: dict[str, Path], fmt: str) -> None:
    path = audio_files[fmt]
    apply_tags(path, _metadata(), cover_bytes=None)

    tags = _load(path)
    if fmt == "mp3":
        assert "APIC" not in tags
    elif fmt == "flac":
        assert len(tags.pictures) == 0
    elif fmt == "m4a":
        assert "covr" not in tags
    else:
        assert "METADATA_BLOCK_PICTURE" not in tags


@pytest.mark.parametrize("fmt", ["mp3", "ogg", "opus", "flac", "m4a"])
def test_cover_over_max_size(audio_files: dict[str, Path], fmt: str) -> None:
    path = audio_files[fmt]
    apply_tags(path, _metadata(), cover_bytes=COVER_BIG, cover_max_size=1024)

    tags = _load(path)
    if fmt == "mp3":
        assert "APIC" not in tags
    elif fmt == "flac":
        assert len(tags.pictures) == 0
    elif fmt == "m4a":
        assert "covr" not in tags
    else:
        assert "METADATA_BLOCK_PICTURE" not in tags
    assert _read(tags, "TIT2" if fmt == "mp3" else "TITLE") == "Test Title"


@pytest.mark.parametrize("fmt", ["mp3", "ogg", "opus", "flac", "m4a"])
def test_existing_tags_preserved(audio_files: dict[str, Path], fmt: str) -> None:
    path = audio_files[fmt]
    tags = _load(path)
    if fmt == "mp3":
        tags.delall("TCON")
        tags.add(TCON(text=["Old Genre"]))
    elif fmt == "m4a":
        tags[f"{'\xa9'}gen"] = ["Old Genre"]
    else:
        tags["GENRE"] = ["Old Genre"]
    tags.save()

    apply_tags(path, _metadata(), cover_bytes=COVER)

    tags = _load(path)
    assert _read(tags, "TCON" if fmt == "mp3" else "GENRE") == "Rock"
    if fmt == "mp3":
        assert _read(tags, "TIT2") == "Test Title"
    else:
        assert _read(tags, "TITLE") == "Test Title"


@pytest.mark.parametrize("fmt", ["mp3", "ogg", "opus", "flac", "m4a", "m4b", "mp4"])
def test_all_written_fields_round_trip(audio_files: dict[str, Path], fmt: str) -> None:
    """Round-trip: write r128/isrc/explicit/artist_genres together, read back together.

    Validates each field survives a full write -> read cycle per format.
    """
    path = audio_files[fmt]
    meta = _metadata()
    apply_tags(
        path,
        meta,
        cover_bytes=COVER,
        r128=-14.5,
    )

    tags = _load(path)
    expected = {
        "isrc": "USRC12345678",
        "explicit": "1",
        "r128": "-14.5",
        "artist_genres": ["Rock", "Alternative"],
    }
    if fmt == "mp3":
        assert _read(tags, "TSRC") == expected["isrc"]
        assert _read(tags, "TXXX:EXPLICIT") == expected["explicit"]
        assert _read_id3_txxx(tags, "R128") == [expected["r128"]]
        assert _read_id3_txxx(tags, "ARTIST_GENRES") == expected["artist_genres"]
    elif fmt in {"m4a", "m4b", "mp4"}:
        assert _read_mp4_freeform(tags, "----:com.apple.iTunes:ISRC") == [
            expected["isrc"]
        ]
        assert tags["rtng"][0] == int(str(expected["explicit"]))
        assert _read_mp4_freeform(tags, "----:com.apple.iTunes:R128") == [
            expected["r128"]
        ]
        assert (
            _read_mp4_freeform(tags, "----:com.apple.iTunes:ARTIST_GENRES")
            == expected["artist_genres"]
        )
    else:
        assert _read(tags, "ISRC") == expected["isrc"]
        assert _read(tags, "EXPLICIT") == expected["explicit"]
        assert _read(tags, "R128") == expected["r128"]
        assert _read(tags, "ARTIST_GENRES") == expected["artist_genres"]


def test_unsupported_suffix(tmp_path: Path) -> None:
    path = tmp_path / "track.wav"
    path.write_bytes(b"RIFF" + b"\x00" * 16)
    with pytest.raises(ValueError, match="unsupported format"):
        apply_tags(path, _metadata())


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(MutagenError):
        apply_tags(tmp_path / "missing.mp3", _metadata())


def _enrichment(fields: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "enrichment": {
            "version": 1,
            "fields": fields,
            "sources": {
                "musicbrainz_trackid": {"enricher": "musicbrainz"},
            },
        }
    }
    payload["enrichment"].update(overrides)
    return payload


@pytest.mark.parametrize("fmt", ["mp3", "ogg", "opus", "flac", "m4a", "m4b", "mp4"])
def test_enrichment_fields_written_to_tags(
    audio_files: dict[str, Path], fmt: str
) -> None:
    """Enriched values are additive signed-off tags, with multi-value GENRE."""
    path = audio_files[fmt]
    meta = TrackMetadata(
        title="Enriched",
        artist="Enriched Artist",
        extra=_enrichment(
            {
                "musicbrainz_trackid": "mb-track",
                "musicbrainz_albumid": "mb-album",
                "isrc": "USMB12345678",
                "year": 2024,
                "artist_genres": ["Rock", "Alternative"],
                "genre": "Not Exposed",
            }
        ),
    )
    apply_tags(path, meta, embed_cover=False)

    tags = _load(path)
    if fmt == "mp3":
        assert _read_id3_txxx(tags, "MUSICBRAINZ_TRACKID") == ["mb-track"]
        assert _read_id3_txxx(tags, "MUSICBRAINZ_ALBUMID") == ["mb-album"]
        assert _read(tags, "TSRC") == "USMB12345678"
        assert _read(tags, "TDRC") == "2024"
        assert list(tags["TCON"].text) == ["Rock", "Alternative"]
    elif fmt in {"m4a", "m4b", "mp4"}:
        assert _read_mp4_freeform(
            tags, "----:com.apple.iTunes:MUSICBRAINZ_TRACKID"
        ) == ["mb-track"]
        assert _read_mp4_freeform(
            tags, "----:com.apple.iTunes:MUSICBRAINZ_ALBUMID"
        ) == ["mb-album"]
        assert _read_mp4_freeform(tags, "----:com.apple.iTunes:ISRC") == [
            "USMB12345678"
        ]
        assert _read(tags, "DATE") == "2024"
        assert _read(tags, "GENRE") == ["Rock", "Alternative"]
    else:
        assert _read(tags, "MUSICBRAINZ_TRACKID") == "mb-track"
        assert _read(tags, "MUSICBRAINZ_ALBUMID") == "mb-album"
        assert _read(tags, "ISRC") == "USMB12345678"
        assert _read(tags, "DATE") == "2024"
        assert _read(tags, "GENRE") == ["Rock", "Alternative"]


@pytest.mark.parametrize("fmt", ["mp3", "ogg", "flac", "m4a"])
def test_missing_or_invalid_enrichment_leaves_tags_unchanged(
    audio_files: dict[str, Path], fmt: str
) -> None:
    path = audio_files[fmt]
    meta = TrackMetadata(
        title="Plain",
        artist="Plain Artist",
        extra={"enrichment": {"version": 2, "fields": [], "sources": []}},
    )
    apply_tags(path, meta, embed_cover=False)

    tags = _load(path)
    if fmt == "mp3":
        assert tags.get("TCON") is None
        assert tags.get("TSRC") is None
        assert tags.get("TDRC") is None
        assert tags.get("TXXX:MUSICBRAINZ_TRACKID") is None
    elif fmt == "m4a":
        assert tags.get("©gen") is None
        assert tags.get("©day") is None
        assert tags.get("----:com.apple.iTunes:ISRC") is None
        assert tags.get("----:com.apple.iTunes:MUSICBRAINZ_TRACKID") is None
    else:
        assert tags.get("GENRE") is None
        assert tags.get("ISRC") is None
        assert tags.get("DATE") is None
        assert tags.get("MUSICBRAINZ_TRACKID") is None


@pytest.mark.parametrize("fmt", ["mp3", "flac", "m4a"])
def test_malformed_partial_enrichment_isolated(
    audio_files: dict[str, Path], fmt: str
) -> None:
    path = audio_files[fmt]
    meta = TrackMetadata(
        title="Partial",
        artist="Partial Artist",
        extra=_enrichment(
            {
                "musicbrainz_trackid": 123,
                "musicbrainz_albumid": "  ",
                "isrc": "USVALID12345",
                "year": "not-a-year",
                "artist_genres": ["Rock", 7, " Alternative ", ""],
            }
        ),
    )
    apply_tags(path, meta, embed_cover=False)

    tags = _load(path)
    if fmt == "mp3":
        assert _read(tags, "TSRC") == "USVALID12345"
        assert list(tags["TCON"].text) == ["Rock", "Alternative"]
        assert tags.get("TDRC") is None
        assert tags.get("TXXX:MUSICBRAINZ_TRACKID") is None
        assert tags.get("TXXX:MUSICBRAINZ_ALBUMID") is None
    elif fmt == "m4a":
        assert _read_mp4_freeform(tags, "----:com.apple.iTunes:ISRC") == [
            "USVALID12345"
        ]
        assert _read(tags, "GENRE") == ["Rock", "Alternative"]
        assert tags.get("©day") is None
        assert tags.get("----:com.apple.iTunes:MUSICBRAINZ_TRACKID") is None
    else:
        assert _read(tags, "ISRC") == "USVALID12345"
        assert _read(tags, "GENRE") == ["Rock", "Alternative"]
        assert tags.get("DATE") is None
        assert tags.get("MUSICBRAINZ_TRACKID") is None


@pytest.mark.parametrize("fmt", ["mp3", "ogg", "flac", "m4a"])
def test_explicit_fields_take_precedence_over_enrichment(
    audio_files: dict[str, Path], fmt: str
) -> None:
    path = audio_files[fmt]
    meta = TrackMetadata(
        title="Explicit",
        artist="Explicit Artist",
        year=1999,
        genre="Provider Genre",
        isrc="PROVIDERISRC",
        artist_genres=["Provider Genre"],
        musicbrainz_trackid="provider-track",
        musicbrainz_albumid="provider-album",
        extra=_enrichment(
            {
                "musicbrainz_trackid": "enriched-track",
                "musicbrainz_albumid": "enriched-album",
                "isrc": "ENRICHEDISRC",
                "year": 2024,
                "artist_genres": ["Enriched Genre"],
                "genre": "Enriched Genre",
            }
        ),
    )
    apply_tags(path, meta, embed_cover=False)

    tags = _load(path)
    if fmt == "mp3":
        assert _read(tags, "TDRC") == "1999"
        assert _read(tags, "TCON") == "Provider Genre"
        assert _read(tags, "TSRC") == "PROVIDERISRC"
        assert _read_id3_txxx(tags, "MUSICBRAINZ_TRACKID") == ["provider-track"]
        assert _read_id3_txxx(tags, "MUSICBRAINZ_ALBUMID") == ["provider-album"]
        assert _read_id3_txxx(tags, "ARTIST_GENRES") == ["Provider Genre"]
    elif fmt == "m4a":
        assert _read_mp4_freeform(
            tags, "----:com.apple.iTunes:MUSICBRAINZ_TRACKID"
        ) == ["provider-track"]
        assert _read_mp4_freeform(
            tags, "----:com.apple.iTunes:MUSICBRAINZ_ALBUMID"
        ) == ["provider-album"]
        assert _read_mp4_freeform(tags, "----:com.apple.iTunes:ISRC") == [
            "PROVIDERISRC"
        ]
        assert _read(tags, "DATE") == "1999"
        assert _read(tags, "GENRE") == "Provider Genre"
        assert _read_mp4_freeform(tags, "----:com.apple.iTunes:ARTIST_GENRES") == [
            "Provider Genre"
        ]
    else:
        assert _read(tags, "MUSICBRAINZ_TRACKID") == "provider-track"
        assert _read(tags, "MUSICBRAINZ_ALBUMID") == "provider-album"
        assert _read(tags, "ISRC") == "PROVIDERISRC"
        assert _read(tags, "DATE") == "1999"
        assert _read(tags, "GENRE") == "Provider Genre"
        assert _read(tags, "ARTIST_GENRES") == "Provider Genre"


@pytest.mark.parametrize("fmt", ["mp3", "flac", "m4a"])
def test_explicit_artist_genres_suppresses_enriched_genre(
    audio_files: dict[str, Path], fmt: str
) -> None:
    path = audio_files[fmt]
    meta = TrackMetadata(
        title="Explicit Artist Genres",
        artist="Artist",
        artist_genres=["Provider Genre"],
        extra=_enrichment({"artist_genres": ["Enriched Genre"]}),
    )
    apply_tags(path, meta, embed_cover=False)

    tags = _load(path)
    if fmt == "mp3":
        assert tags.get("TCON") is None
        assert _read_id3_txxx(tags, "ARTIST_GENRES") == ["Provider Genre"]
    elif fmt == "m4a":
        assert tags.get("©gen") is None
        assert _read_mp4_freeform(tags, "----:com.apple.iTunes:ARTIST_GENRES") == [
            "Provider Genre"
        ]
    else:
        assert tags.get("GENRE") is None
        assert _read(tags, "ARTIST_GENRES") == "Provider Genre"


def test_track_number_without_total(tmp_path: Path) -> None:
    meta = _metadata()
    meta.track_number = 5
    meta.total_tracks = None
    path = tmp_path / "track.mp3"
    path.write_bytes(_mp3_data())
    apply_tags(path, meta)
    assert _read(ID3(path), "TRCK") == "5"


def test_empty_fields_not_written(tmp_path: Path) -> None:
    meta = TrackMetadata(title="  ", artist="", album=None)
    path = tmp_path / "track.m4a"
    path.write_bytes(_m4a_data())
    apply_tags(path, meta)
    tags = MP4(path)
    assert "\xa9nam" not in tags
    assert "\xa9art" not in tags


# --- Tag reading: read_tags() from adapters.tagging ---


def test_read_tags_returns_none_without_reader(tmp_path: Path) -> None:
    """mutagen has no reader for the file -> read_tags() is None."""
    path = tmp_path / "notes.txt"
    path.write_bytes(b"not audio")
    assert read_tags(path) is None


def test_read_tags_resolves_m4a_aliases_and_year(tmp_path: Path) -> None:
    """The MP4 atom aliases and the year resolve; trkn=(3, 12) does not cast."""
    path = tmp_path / "track.m4a"
    path.write_bytes(_m4a_data())
    apply_tags(path, _metadata(), embed_cover=False)

    tags = read_tags(path)

    assert tags is not None
    assert tags.has_tags
    assert tags.title == "Test Title"
    assert tags.album == "Test Album"
    assert tags.genre == "Rock"
    assert tags.year == 2020
    assert tags.track_number == 3  # trkn=(3, 12) now casts to the track number
    assert tags.disc_number == 1  # disk=(1, 2) now casts to the disc number


@pytest.mark.parametrize("fmt", ["ogg", "m4a"])
def test_track_number_and_cover_round_trip(
    audio_files: dict[str, Path], fmt: str
) -> None:
    """Writing track/disc number + cover then reading back via read_tags() round-trips.

    Vorbis writes TRACKNUMBER/DISCNUMBER and METADATA_BLOCK_PICTURE; MP4 writes
    trkn/disk/covr. The reader must accept each writer's spelling.
    """
    path = audio_files[fmt]
    meta = _metadata()
    apply_tags(path, meta, embed_cover=True, cover_bytes=COVER)

    tags = read_tags(path)

    assert tags is not None
    assert tags.has_tags
    assert tags.track_number == 3
    assert tags.disc_number == 1
    assert tags.artist == "Test Artist"
    assert tags.album_artist == "Test Album Artist"
    assert tags.cover == COVER


def test_read_tags_reports_unparseable_year_as_none(tmp_path: Path) -> None:
    """A non-numeric \xa9day yields year=None instead of raising."""
    path = tmp_path / "track.m4a"
    path.write_bytes(_m4a_data())
    apply_tags(path, _metadata(), embed_cover=False)
    audio = MP4(path)
    audio["\xa9day"] = ["unknown"]
    audio.save()

    tags = read_tags(path)

    assert tags is not None
    assert tags.year is None


def _identifier_metadata() -> TrackMetadata:
    identifiers = {
        "isrc": "USRC12345678",
        "musicbrainz_trackid": "mb-track-1",
    }
    return TrackMetadata(
        title="Identifiers",
        artist="Test Artist",
        isrc=identifiers["isrc"],
        musicbrainz_trackid=identifiers["musicbrainz_trackid"],
        extra=_enrichment(identifiers),
    )


def _write_identifier_tags(path: Path, fmt: str, values: list[str] | None) -> None:
    """Write ISRC/MUSICBRAINZ_TRACKID directly with mutagen for edge cases."""
    if fmt == "mp3":
        path.write_bytes(_mp3_readable_data())
    if values is None:
        return
    if fmt == "mp3":
        id3 = ID3()
        id3.add(TSRC(encoding=3, text=values))
        id3.add(TXXX(encoding=3, desc="MUSICBRAINZ_TRACKID", text=values))
        id3.save(path, v2_version=4)
    elif fmt == "flac":
        audio = FLAC(path)
        audio["ISRC"] = values
        audio["MUSICBRAINZ_TRACKID"] = values
        audio.save()
    else:
        mp4 = MP4(path)
        encoded = [value.encode("utf-8") for value in values]
        mp4["----:com.apple.iTunes:ISRC"] = encoded
        mp4["----:com.apple.iTunes:MUSICBRAINZ_TRACKID"] = encoded
        mp4.save()


@pytest.mark.parametrize("fmt", ["mp3", "flac", "m4a"])
def test_read_tags_round_trips_identifiers(
    audio_files: dict[str, Path], fmt: str
) -> None:
    """Writer -> reader round-trip for ISRC/MUSICBRAINZ_TRACKID and LocalProvider."""
    path = audio_files[fmt]
    if fmt == "mp3":
        path.write_bytes(_mp3_readable_data())
    apply_tags(path, _identifier_metadata(), embed_cover=False)

    tags = read_tags(path)

    assert tags is not None
    assert tags.has_tags
    assert tags.isrc == "USRC12345678"
    assert tags.musicbrainz_trackid == "mb-track-1"

    provider = LocalProvider({"url": str(path.parent)})
    track = provider._parse_track(path, path.parent)
    assert track is not None
    assert track.isrc == "USRC12345678"
    assert track.musicbrainz_trackid == "mb-track-1"


@pytest.mark.parametrize("fmt", ["mp3", "flac", "m4a"])
@pytest.mark.parametrize("values", [None, [""], ["  \t\n"]])
def test_read_tags_identifiers_missing_empty_or_whitespace(
    audio_files: dict[str, Path], fmt: str, values: list[str] | None
) -> None:
    """Missing, empty, and whitespace-only identifier tags read as None."""
    path = audio_files[fmt]
    _write_identifier_tags(path, fmt, values)

    tags = read_tags(path)

    assert tags is not None
    assert tags.isrc is None
    assert tags.musicbrainz_trackid is None


@pytest.mark.parametrize("fmt", ["mp3", "flac", "m4a"])
def test_read_tags_identifiers_take_first_multi_value(
    audio_files: dict[str, Path], fmt: str
) -> None:
    """Multi-value identifier tags resolve to the first value, trimmed."""
    path = audio_files[fmt]
    _write_identifier_tags(path, fmt, [" USRC12345678 ", "USRC00000000 "])

    tags = read_tags(path)

    assert tags is not None
    assert tags.isrc == "USRC12345678"
    assert tags.musicbrainz_trackid == "USRC12345678"


def test_identifier_text_rejects_non_text_and_invalid_utf8() -> None:
    """Undecodable bytes and non-string tag values normalize to None."""
    assert tagging._identifier_text(b"\xff") is None
    assert tagging._identifier_text(123) is None


def test_cover_reads_an_apic_frame() -> None:
    """The mp3 cover comes out of the APIC frame."""
    audio = SimpleNamespace(tags={"APIC:Cover": SimpleNamespace(data=COVER)})
    assert tagging._cover(audio) == COVER


def test_cover_survives_broken_metadata() -> None:
    """A tag block that raises, or a non-iterable picture list, means no cover."""

    class _BrokenTags:
        def keys(self) -> list[str]:
            raise OSError("broken tag block")

    assert tagging._cover(SimpleNamespace(tags=_BrokenTags())) is None
    assert tagging._cover(SimpleNamespace(tags=None, pictures=42)) is None


def test_value_treats_empty_tag_lists_as_absent() -> None:
    """An empty list is not a tag value."""
    assert tagging._value({"TITLE": []}, "TITLE") is None


def test_value_empty_tuple_is_absent() -> None:
    """An empty tuple tag value (MP4 track/disc with no numbers) is absent.

    Hits the empty-tuple early return in _value.
    """
    assert tagging._value(SimpleNamespace(get=lambda name: ()), "trkn") is None


def test_cover_skips_undecodable_metadata_block_picture() -> None:
    """A METADATA_BLOCK_PICTURE that fails base64/picture decode yields no cover.

    Hits the corrupt-picture except branch in _cover.
    """
    tags = SimpleNamespace(
        keys=lambda: ["METADATA_BLOCK_PICTURE"],
        get=lambda name: (
            ["not-base64!!!"] if name == "METADATA_BLOCK_PICTURE" else None
        ),
    )
    assert tagging._cover(SimpleNamespace(tags=tags)) is None


# --- Optional lyrics embedding ---

LYRICS = "First line\nSecond line"


def _lyrics_texts(path: Path) -> list[str]:
    suffix = path.suffix.lower()
    tags = _load(path)
    if suffix == ".mp3":
        return [
            str(frame.text) for key, frame in tags.items() if key.startswith("USLT")
        ]
    if suffix in {".ogg", ".opus", ".flac"}:
        return list(tags.get("LYRICS") or [])
    return list(tags.get("\xa9lyr") or [])


@pytest.mark.parametrize("fmt", ["mp3", "ogg", "opus", "flac", "m4a", "m4b", "mp4"])
def test_lyrics_tag_written_per_format(audio_files: dict[str, Path], fmt: str) -> None:
    path = audio_files[fmt]
    apply_tags(path, _metadata(), embed_cover=False, lyrics=LYRICS)

    assert _lyrics_texts(path) == [LYRICS]
    tags = _load(path)
    if fmt == "mp3":
        frames = [frame for key, frame in tags.items() if key.startswith("USLT")]
        assert len(frames) == 1
        assert frames[0].lang == "eng"
        assert frames[0].desc == ""
        assert frames[0].text == LYRICS
    assert _read(tags, "TIT2" if fmt == "mp3" else "TITLE") == "Test Title"


@pytest.mark.parametrize("fmt", ["mp3", "ogg", "opus", "flac", "m4a", "m4b", "mp4"])
def test_lyrics_tag_replaces_existing_and_is_idempotent(
    audio_files: dict[str, Path], fmt: str
) -> None:
    path = audio_files[fmt]
    apply_tags(path, _metadata(), embed_cover=False, lyrics="OLD")
    apply_tags(path, _metadata(), embed_cover=False, lyrics="NEW")
    apply_tags(path, _metadata(), embed_cover=False, lyrics="NEW")

    assert _lyrics_texts(path) == ["NEW"]
    tags = _load(path)
    assert _read(tags, "TIT2" if fmt == "mp3" else "TITLE") == "Test Title"


@pytest.mark.parametrize("fmt", ["mp3", "ogg", "opus", "flac", "m4a"])
@pytest.mark.parametrize("lyrics", [None, ""])
def test_no_lyrics_value_leaves_lyrics_field_untouched(
    audio_files: dict[str, Path], fmt: str, lyrics: str | None
) -> None:
    path = audio_files[fmt]
    apply_tags(path, _metadata(), embed_cover=False)
    assert _lyrics_texts(path) == []

    apply_tags(path, _metadata(), embed_cover=False, lyrics=lyrics)
    assert _lyrics_texts(path) == []


@pytest.mark.parametrize("fmt", ["mp3", "ogg", "opus", "flac", "m4a"])
@pytest.mark.parametrize("lyrics", [None, ""])
def test_existing_lyrics_preserved_when_no_new_lyrics(
    audio_files: dict[str, Path], fmt: str, lyrics: str | None
) -> None:
    path = audio_files[fmt]
    apply_tags(path, _metadata(), embed_cover=False, lyrics="KEEP")

    apply_tags(path, _metadata(), embed_cover=False, lyrics=lyrics)

    assert _lyrics_texts(path) == ["KEEP"]


def test_unsupported_suffix_with_lyrics_still_raises(tmp_path: Path) -> None:
    path = tmp_path / "track.wav"
    path.write_bytes(b"RIFF" + b"\x00" * 16)
    with pytest.raises(ValueError, match="unsupported format"):
        apply_tags(path, _metadata(), lyrics=LYRICS)
