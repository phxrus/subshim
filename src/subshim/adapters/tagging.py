"""Read and write tags of audio files via mutagen.

Supported formats: .mp3 (ID3v2.4), .ogg/.opus (Vorbis comment),
.flac (Vorbis comment + Picture), .m4a/.m4b/.mp4 (MP4 atoms).

Function read_tags() reads them back as a TagSet, aliases resolved, with no
caller policy inside.

Function apply_tags() appends tags from TrackMetadata without
overwriting existing ones. Cover art is embedded only when
embed_cover=True and is not written if the cover exceeds
cover_max_size bytes (not truncated, to avoid saving corrupted images).
For MP4, ISRC is written in the non-standard atom
``----:com.apple.iTunes:ISRC`` (readers without free-form atom support
won't see it — documented as a conscious limitation, not a silent skip).

Errors (no file, unreadable file, unknown format) propagate upwards —
the caller logs them.
"""

from __future__ import annotations

import base64
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import mutagen
from mutagen.flac import FLAC, Picture
from mutagen.id3 import (
    APIC,
    ID3,
    TALB,
    TCON,
    TDRC,
    TIT2,
    TPE1,
    TPE2,
    TPOS,
    TRCK,
    TSRC,
    TXXX,
    USLT,
    ID3NoHeaderError,
)
from mutagen.mp4 import MP4, MP4Cover
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis

from subshim.core.enrichment_consumer import EnrichmentValues, read_enrichment_values
from subshim.core.models import TrackMetadata

SUPPORTED_SUFFIXES = {".mp3", ".ogg", ".opus", ".flac", ".m4a", ".m4b", ".mp4"}

_MP4_COPYRIGHT = "\xa9"
_EMPTY_ENRICHMENT = EnrichmentValues()


def apply_tags(
    path: Path,
    metadata: TrackMetadata,
    *,
    embed_cover: bool = True,
    cover_bytes: bytes | None = None,
    cover_max_size: int = 1048576,
    r128: float | None = None,
    lyrics: str | None = None,
) -> None:
    """Write/append tags to a file from metadata (format by extension).

    r128 is the integrated loudness (LUFS). TrackMetadata does not store
    r128, so the value is passed in explicitly (epic 2.5 / the MusicBrainz
    enricher will supply it); when None, no tag is written.

    When ``lyrics`` is a non-empty string, the format's lyrics field is
    written and any previous value is replaced; None or an empty string
    leaves the lyrics field untouched.
    """
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise ValueError(f"unsupported format: {suffix}")

    enrichment = read_enrichment_values(metadata.extra)
    if suffix == ".mp3":
        _write_id3(
            path,
            metadata,
            embed_cover,
            cover_bytes,
            cover_max_size,
            r128,
            lyrics,
            enrichment,
        )
    elif suffix in {".ogg", ".opus"}:
        _write_vorbis(
            path,
            metadata,
            embed_cover,
            cover_bytes,
            cover_max_size,
            r128,
            lyrics,
            enrichment,
        )
    elif suffix == ".flac":
        _write_flac(
            path,
            metadata,
            embed_cover,
            cover_bytes,
            cover_max_size,
            r128,
            lyrics,
            enrichment,
        )
    else:
        _write_mp4(
            path,
            metadata,
            embed_cover,
            cover_bytes,
            cover_max_size,
            r128,
            lyrics,
            enrichment,
        )


def _text(value: str | None) -> str | None:
    return value.strip() if value and value.strip() else None


def _replaygain_values(
    r128: float | None, metadata: TrackMetadata
) -> tuple[float | None, float | None]:
    """Resolve integrated loudness and true peak.

    The explicit ``r128`` argument wins; otherwise fall back to
    ``metadata.extra["r128"]``. The peak always comes from
    ``metadata.extra["r128_peak"]``.
    """
    extra = metadata.extra if isinstance(metadata.extra, dict) else {}
    if r128 is None:
        r128 = extra.get("r128")
    tp = extra.get("r128_peak")
    return r128, tp


def _write_replaygain_id3(tags: Any, r128: float | None, tp: float | None) -> None:
    """Write ReplayGain TXXX frames into ID3 tags.

    Only written when ``r128`` is available. The peak may be positive
    (linear value may exceed 1) and is not clamped.
    """
    if r128 is None:
        return
    tags.delall("TXXX:R128")
    tags.add(TXXX(encoding=3, desc="R128", text=[str(r128)]))
    if tp is None:
        return
    tags.delall("TXXX:REPLAYGAIN_TRACK_GAIN")
    tags.add(
        TXXX(
            encoding=3,
            desc="REPLAYGAIN_TRACK_GAIN",
            text=[f"{-18.0 - r128:.2f} dB"],
        )
    )
    tags.delall("TXXX:REPLAYGAIN_REFERENCE_LOUDNESS")
    tags.add(
        TXXX(
            encoding=3,
            desc="REPLAYGAIN_REFERENCE_LOUDNESS",
            text=["-18.0 LUFS"],
        )
    )
    if tp is not None:
        tags.delall("TXXX:REPLAYGAIN_TRACK_PEAK")
        tags.add(
            TXXX(
                encoding=3,
                desc="REPLAYGAIN_TRACK_PEAK",
                text=[f"{10 ** (tp / 20):.6f}"],
            )
        )


def _write_replaygain_vorbis(tags: Any, r128: float | None, tp: float | None) -> None:
    """Write ReplayGain Vorbis comment fields.

    Only written when ``r128`` is available. Key names mirror the ID3
    TXXX descriptions (``REPLAYGAIN_TRACK_GAIN`` etc.); ``R128`` is the
    existing loudness key.
    """
    if r128 is None:
        return
    tags["R128"] = [str(r128)]
    if tp is None:
        return
    tags["REPLAYGAIN_TRACK_GAIN"] = [f"{-18.0 - r128:.2f} dB"]
    tags["REPLAYGAIN_REFERENCE_LOUDNESS"] = ["-18.0 LUFS"]
    tags["REPLAYGAIN_TRACK_PEAK"] = [f"{10 ** (tp / 20):.6f}"]


def _write_replaygain_mp4(tags: Any, r128: float | None, tp: float | None) -> None:
    """Write ReplayGain MP4 free-form atoms.

    Only written when ``r128`` is available. Writes the legacy ``R128`` atom
    plus ``replaygain_track_gain`` and ``replaygain_track_peak`` per the
    iTunes free-form atom convention.
    """
    if r128 is None:
        return
    tags["----:com.apple.iTunes:R128"] = [str(r128).encode()]
    tags["----:com.apple.iTunes:replaygain_track_gain"] = [
        f"{-18.0 - r128:.2f} dB".encode()
    ]
    if tp is not None:
        tags["----:com.apple.iTunes:replaygain_track_peak"] = [
            f"{10 ** (tp / 20):.6f}".encode()
        ]


def _write_id3(
    path: Path,
    metadata: TrackMetadata,
    embed_cover: bool,
    cover_bytes: bytes | None,
    cover_max_size: int,
    r128: float | None = None,
    lyrics: str | None = None,
    enrichment: EnrichmentValues = _EMPTY_ENRICHMENT,
) -> None:
    """ID3v2.4 tags for .mp3."""
    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        tags = ID3()

    title = _text(metadata.title)
    if title:
        tags.delall("TIT2")
        tags.add(TIT2(text=[title]))
    artist = _text(metadata.artist)
    if artist:
        tags.delall("TPE1")
        tags.add(TPE1(text=[artist]))
    album_artist = _text(metadata.album_artist)
    if album_artist:
        tags.delall("TPE2")
        tags.add(TPE2(text=[album_artist]))
    album = _text(metadata.album)
    if album:
        tags.delall("TALB")
        tags.add(TALB(text=[album]))
    if metadata.track_number is not None:
        total = metadata.total_tracks if metadata.total_tracks is not None else 0
        value = (
            str(metadata.track_number)
            if not total
            else f"{metadata.track_number}/{total}"
        )
        tags.delall("TRCK")
        tags.add(TRCK(text=[value]))
    if metadata.disc_number is not None:
        total = metadata.total_discs if metadata.total_discs is not None else 0
        value = (
            str(metadata.disc_number)
            if not total
            else f"{metadata.disc_number}/{total}"
        )
        tags.delall("TPOS")
        tags.add(TPOS(text=[value]))
    year = metadata.year if metadata.year is not None else enrichment.year
    if year is not None:
        tags.delall("TDRC")
        tags.add(TDRC(text=[str(year)]))
    genre = _text(metadata.genre)
    if genre:
        tags.delall("TCON")
        tags.add(TCON(text=[genre]))
    elif not metadata.artist_genres and enrichment.artist_genres:
        tags.delall("TCON")
        tags.add(TCON(text=list(enrichment.artist_genres)))
    isrc = _text(metadata.isrc) or enrichment.isrc
    if isrc:
        tags.delall("TSRC")
        tags.add(TSRC(text=[isrc]))
    if enrichment.has_tag_values:
        mb_trackid = (
            _text(metadata.musicbrainz_trackid) or enrichment.musicbrainz_trackid
        )
        if mb_trackid:
            tags.delall("TXXX:MUSICBRAINZ_TRACKID")
            tags.add(TXXX(encoding=3, desc="MUSICBRAINZ_TRACKID", text=[mb_trackid]))
        mb_albumid = (
            _text(metadata.musicbrainz_albumid) or enrichment.musicbrainz_albumid
        )
        if mb_albumid:
            tags.delall("TXXX:MUSICBRAINZ_ALBUMID")
            tags.add(TXXX(encoding=3, desc="MUSICBRAINZ_ALBUMID", text=[mb_albumid]))
    if metadata.explicit is not None:
        tags.delall("TXXX:EXPLICIT")
        tags.add(
            TXXX(encoding=3, desc="EXPLICIT", text=["1" if metadata.explicit else "0"])
        )
    if metadata.artist_genres:
        tags.delall("TXXX:ARTIST_GENRES")
        tags.add(
            TXXX(
                encoding=3,
                desc="ARTIST_GENRES",
                text=[str(g) for g in metadata.artist_genres],
            )
        )
    _write_replaygain_id3(tags, *_replaygain_values(r128, metadata))
    if lyrics:
        tags.delall("USLT")
        tags.add(USLT(encoding=3, lang="eng", desc="", text=lyrics))

    if embed_cover and cover_bytes and len(cover_bytes) <= cover_max_size:
        data = cover_bytes
        tags.delall("APIC")
        tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=data))

    tags.save(path, v2_version=4)


def _write_vorbis(
    path: Path,
    metadata: TrackMetadata,
    embed_cover: bool,
    cover_bytes: bytes | None,
    cover_max_size: int,
    r128: float | None = None,
    lyrics: str | None = None,
    enrichment: EnrichmentValues = _EMPTY_ENRICHMENT,
) -> None:
    """Vorbis comment tags for .ogg/.opus."""
    if path.suffix.lower() == ".opus":
        tags: OggVorbis | OggOpus = OggOpus(path)
    else:
        tags = OggVorbis(path)

    _vorbis_fields(tags, metadata, r128, lyrics, enrichment)

    if embed_cover and cover_bytes and len(cover_bytes) <= cover_max_size:
        picture = Picture()
        picture.type = 3
        picture.mime = "image/jpeg"
        picture.data = cover_bytes
        tags["METADATA_BLOCK_PICTURE"] = [
            base64.b64encode(picture.write()).decode("ascii")
        ]
    tags.save()


def _write_flac(
    path: Path,
    metadata: TrackMetadata,
    embed_cover: bool,
    cover_bytes: bytes | None,
    cover_max_size: int,
    r128: float | None = None,
    lyrics: str | None = None,
    enrichment: EnrichmentValues = _EMPTY_ENRICHMENT,
) -> None:
    """Vorbis comment + Picture tags for .flac."""
    tags = FLAC(path)
    _vorbis_fields(tags, metadata, r128, lyrics, enrichment)

    if embed_cover and cover_bytes and len(cover_bytes) <= cover_max_size:
        picture = Picture()
        picture.type = 3
        picture.mime = "image/jpeg"
        picture.data = cover_bytes
        tags.add_picture(picture)
    tags.save()


def _vorbis_fields(
    tags: OggVorbis | OggOpus | FLAC,
    metadata: TrackMetadata,
    r128: float | None = None,
    lyrics: str | None = None,
    enrichment: EnrichmentValues = _EMPTY_ENRICHMENT,
) -> None:
    """Common Vorbis comment fields (for ogg/opus/flac)."""
    title = _text(metadata.title)
    if title:
        tags["TITLE"] = [title]
    artist = _text(metadata.artist)
    if artist:
        tags["ARTIST"] = [artist]
    album_artist = _text(metadata.album_artist)
    if album_artist:
        tags["ALBUMARTIST"] = [album_artist]
    album = _text(metadata.album)
    if album:
        tags["ALBUM"] = [album]
    if metadata.track_number is not None:
        tags["TRACKNUMBER"] = [str(metadata.track_number)]
    if metadata.total_tracks is not None:
        tags["TOTALTRACKS"] = [str(metadata.total_tracks)]
    if metadata.disc_number is not None:
        tags["DISCNUMBER"] = [str(metadata.disc_number)]
    if metadata.total_discs is not None:
        tags["TOTALDISCS"] = [str(metadata.total_discs)]
    year = metadata.year if metadata.year is not None else enrichment.year
    if year is not None:
        tags["DATE"] = [str(year)]
    genre = _text(metadata.genre)
    if genre:
        tags["GENRE"] = [genre]
    elif not metadata.artist_genres and enrichment.artist_genres:
        tags["GENRE"] = list(enrichment.artist_genres)
    isrc = _text(metadata.isrc) or enrichment.isrc
    if isrc:
        tags["ISRC"] = [isrc]
    if enrichment.has_tag_values:
        mb_trackid = (
            _text(metadata.musicbrainz_trackid) or enrichment.musicbrainz_trackid
        )
        if mb_trackid:
            tags["MUSICBRAINZ_TRACKID"] = [mb_trackid]
        mb_albumid = (
            _text(metadata.musicbrainz_albumid) or enrichment.musicbrainz_albumid
        )
        if mb_albumid:
            tags["MUSICBRAINZ_ALBUMID"] = [mb_albumid]
    if metadata.explicit is not None:
        tags["EXPLICIT"] = ["1" if metadata.explicit else "0"]
    if metadata.artist_genres:
        tags["ARTIST_GENRES"] = [str(g) for g in metadata.artist_genres]
    _write_replaygain_vorbis(tags, *_replaygain_values(r128, metadata))
    if lyrics:
        tags["LYRICS"] = [lyrics]


def _write_mp4(
    path: Path,
    metadata: TrackMetadata,
    embed_cover: bool,
    cover_bytes: bytes | None,
    cover_max_size: int,
    r128: float | None = None,
    lyrics: str | None = None,
    enrichment: EnrichmentValues = _EMPTY_ENRICHMENT,
) -> None:
    """MP4 atoms for .m4a/.m4b/.mp4."""
    tags = MP4(path)

    title = _text(metadata.title)
    if title:
        tags[f"{_MP4_COPYRIGHT}nam"] = [title]
    artist = _text(metadata.artist)
    if artist:
        tags[f"{_MP4_COPYRIGHT}art"] = [artist]
    album_artist = _text(metadata.album_artist)
    if album_artist:
        tags["aART"] = [album_artist]
    album = _text(metadata.album)
    if album:
        tags[f"{_MP4_COPYRIGHT}alb"] = [album]
    if metadata.track_number is not None:
        total = metadata.total_tracks if metadata.total_tracks is not None else 0
        tags["trkn"] = [(metadata.track_number, total)]
    if metadata.disc_number is not None:
        total = metadata.total_discs if metadata.total_discs is not None else 0
        tags["disk"] = [(metadata.disc_number, total)]
    year = metadata.year if metadata.year is not None else enrichment.year
    if year is not None:
        tags[f"{_MP4_COPYRIGHT}day"] = [str(year)]
    genre = _text(metadata.genre)
    if genre:
        tags[f"{_MP4_COPYRIGHT}gen"] = [genre]
    elif not metadata.artist_genres and enrichment.artist_genres:
        tags[f"{_MP4_COPYRIGHT}gen"] = list(enrichment.artist_genres)
    if metadata.explicit is not None:
        tags["rtng"] = [1 if metadata.explicit else 0]
    isrc = metadata.isrc or enrichment.isrc
    if isrc:
        tags["----:com.apple.iTunes:ISRC"] = [isrc.encode("utf-8")]
    if enrichment.has_tag_values:
        mb_trackid = (
            _text(metadata.musicbrainz_trackid) or enrichment.musicbrainz_trackid
        )
        if mb_trackid:
            tags["----:com.apple.iTunes:MUSICBRAINZ_TRACKID"] = [
                mb_trackid.encode("utf-8")
            ]
        mb_albumid = (
            _text(metadata.musicbrainz_albumid) or enrichment.musicbrainz_albumid
        )
        if mb_albumid:
            tags["----:com.apple.iTunes:MUSICBRAINZ_ALBUMID"] = [
                mb_albumid.encode("utf-8")
            ]
    if metadata.artist_genres:
        tags["----:com.apple.iTunes:ARTIST_GENRES"] = [
            str(g).encode("utf-8") for g in metadata.artist_genres
        ]
    _write_replaygain_mp4(tags, *_replaygain_values(r128, metadata))
    if lyrics:
        tags[f"{_MP4_COPYRIGHT}lyr"] = [lyrics]

    if embed_cover and cover_bytes and len(cover_bytes) <= cover_max_size:
        tags["covr"] = [MP4Cover(cover_bytes, imageformat=MP4Cover.FORMAT_JPEG)]
    tags.save()


# Per logical field: the tag names of each format, in lookup order.
_ALIASES: dict[str, tuple[str, ...]] = {
    "title": ("TITLE", "TIT2", "\xa9nam"),
    "artist": ("ARTIST", "TPE1", "\xa9ART", "\xa9art"),
    "album": ("ALBUM", "TALB", "\xa9alb"),
    "album_artist": ("ALBUMARTIST", "TPE2", "aART"),
    "genre": ("GENRE", "TCON", "\xa9gen"),
    "date": ("DATE", "TDRC", "\xa9day"),
    "track_number": ("TRACK", "TRCK", "trkn", "TRACKNUMBER"),
    "disc_number": ("DISC", "TPOS", "DISCNUMBER", "disk"),
    "isrc": ("ISRC", "TSRC", "----:com.apple.iTunes:ISRC"),
    "musicbrainz_trackid": (
        "MUSICBRAINZ_TRACKID",
        "TXXX:MUSICBRAINZ_TRACKID",
        "----:com.apple.iTunes:MUSICBRAINZ_TRACKID",
    ),
}


@dataclass(frozen=True, slots=True)
class TagSet:
    """Tags read from one audio file, aliases already resolved.

    has_tags is False when the file has a reader but no tag document at all,
    which callers must tell apart from a tag document with empty fields.
    """

    has_tags: bool
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    album_artist: str | None = None
    genre: str | None = None
    year: int | None = None
    track_number: int | None = None
    disc_number: int | None = None
    isrc: str | None = None
    musicbrainz_trackid: str | None = None
    bitrate: int | None = None
    duration_seconds: int | None = None
    cover: bytes | None = None


def read_tags(path: Path) -> TagSet | None:
    """Read the tags of one audio file.

    None when mutagen has no reader for the file; an unreadable file raises.
    """
    audio = mutagen.File(path)
    if audio is None:
        return None
    info = audio.info
    length = getattr(info, "length", None)
    return TagSet(
        has_tags=audio.tags is not None,
        title=_first(audio.tags, "title"),
        artist=_first(audio.tags, "artist"),
        album=_first(audio.tags, "album"),
        album_artist=_first(audio.tags, "album_artist"),
        genre=_first(audio.tags, "genre"),
        year=_first(audio.tags, "date", _year_of),
        track_number=_first(audio.tags, "track_number", int),
        disc_number=_first(audio.tags, "disc_number", int),
        isrc=_first(audio.tags, "isrc", _identifier_text),
        musicbrainz_trackid=_first(audio.tags, "musicbrainz_trackid", _identifier_text),
        bitrate=getattr(info, "bitrate", None),
        duration_seconds=int(length) if length is not None else None,
        cover=_cover(audio),
    )


_CODEC_BY_READER = {
    "MP3": "mp3",
    "FLAC": "flac",
    "OggVorbis": "ogg",
    "OggOpus": "opus",
    "OggFLAC": "ogg",
    "WAVE": "wav",
    "ASF": "wma",
    "AIFF": "aiff",
    "WavPack": "wv",
    "TrueAudio": "tta",
    "MonkeysAudio": "ape",
    "OptimFROG": "ofr",
}


@dataclass(frozen=True, slots=True)
class AudioFileInfo:
    """Facts about the audio in a file, read from its stream info."""

    bitrate: int | None = None  # bits per second
    codec: str | None = None
    bit_depth: int | None = None  # bits per sample
    sampling_rate: int | None = None  # Hz
    channel_count: int | None = None


def _positive_int(value: object) -> int | None:
    """Return a positive int, or None for missing/invalid stream values."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value) if value > 0 else None


def read_audio_info(path: Path) -> AudioFileInfo | None:
    """Read bitrate, codec, and hi-res stream facts from a file via mutagen.

    None when mutagen cannot read the file (unknown format or corrupt
    contents); this helper never raises.
    """
    try:
        audio = mutagen.File(path)
    except Exception:  # noqa: BLE001 - mutagen raises many error types
        return None
    if audio is None:
        return None
    info = audio.info
    bitrate = getattr(info, "bitrate", None)
    if isinstance(bitrate, bool) or not isinstance(bitrate, (int, float)):
        bitrate = None
    bitrate_int = int(bitrate) if bitrate and bitrate > 0 else None
    reader = type(audio).__name__
    if reader == "MP4":
        raw_codec = str(getattr(info, "codec", "")).lower()
        codec: str | None = "alac" if raw_codec.startswith("alac") else "m4a"
    else:
        codec = _CODEC_BY_READER.get(reader)
    if codec is None:
        suffix = path.suffix.lower().lstrip(".")
        codec = suffix or None
    bit_depth = _positive_int(
        getattr(info, "bits_per_sample", None) or getattr(info, "bit_depth", None)
    )
    sampling_rate = _positive_int(
        getattr(info, "sample_rate", None) or getattr(info, "sampling_rate", None)
    )
    channel_count = _positive_int(
        getattr(info, "channels", None) or getattr(info, "channel_count", None)
    )
    return AudioFileInfo(
        bitrate=bitrate_int,
        codec=codec,
        bit_depth=bit_depth,
        sampling_rate=sampling_rate,
        channel_count=channel_count,
    )


def _value(tags: Any, name: str) -> Any:
    """One tag value by name, first element for multi-value tags, "" as absent."""
    try:
        value = tags.get(name)
    except (AttributeError, KeyError, TypeError, ValueError):
        # mutagen's Vorbis comment raises ValueError for keys that are not
        # valid UTF-8 (e.g. the "©gen" MP4 alias) - treat as absent.
        return None
    if hasattr(value, "text"):
        # ID3 frames wrap their values in a .text list.
        value = value.text
    if isinstance(value, list):
        if not value:
            return None
        value = value[0]
    if isinstance(value, tuple):
        # MP4 stores track/disc as (number, total) tuples; take the number.
        if not value:
            return None
        value = value[0]
    return None if value == "" else value


def _first(tags: Any, field: str, cast: Callable[[Any], Any] | None = None) -> Any:
    """First alias value of one field; values the cast rejects fall through."""
    for name in _ALIASES[field]:
        value = _value(tags, name)
        if value is None:
            continue
        if cast is None:
            return value
        try:
            return cast(value)
        except (ValueError, TypeError):
            continue
    return None


def _identifier_text(value: Any) -> str | None:
    """Normalize one identifier tag value: first ID3/MP4 value, trimmed text."""
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8")
        except UnicodeDecodeError:
            return None
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _year_of(value: Any) -> int:
    """Year out of a date tag: the first four characters, int-cast."""
    return int(str(value)[:4])


def _cover(audio: Any) -> bytes | None:
    """Embedded cover: an APIC frame, then a FLAC picture block, then a
    Vorbis METADATA_BLOCK_PICTURE block, then an MP4 covr atom."""
    try:
        tags = audio.tags
        if tags is not None:
            for key in tags.keys():
                if key.startswith("APIC"):
                    data = getattr(tags.get(key), "data", None)
                    if data and isinstance(data, bytes):
                        return data
            # Vorbis comment / FLAC: base64-encoded FLAC picture block.
            pic_key = next(
                (k for k in tags.keys() if k.lower() == "metadata_block_picture"),
                None,
            )
            if pic_key is not None:
                value = _value(tags, pic_key)
                if value:
                    try:
                        picture = Picture(data=base64.b64decode(value))
                        if isinstance(picture.data, bytes):
                            return picture.data
                    except Exception:  # noqa: BLE001, S110 - corrupt picture block
                        pass
            # MP4: covr atom holds MP4Cover objects, which are bytes subclasses.
            value = _value(tags, "covr")
            if value is not None and isinstance(value, bytes):
                return value
    except Exception:  # noqa: BLE001, S110 - missing tags degrade to no cover
        pass

    try:
        for picture in getattr(audio, "pictures", None) or ():
            data = getattr(picture, "data", None)
            if data and isinstance(data, bytes):
                return data
    except Exception:  # noqa: BLE001, S110 - missing pictures degrade to no cover
        pass

    return None
