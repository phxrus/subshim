"""Запись тегов в аудиофайлы через mutagen.

Поддерживаемые форматы: .mp3 (ID3v2.4), .ogg/.opus (Vorbis comment),
.flac (Vorbis comment + Picture), .m4a/.m4b/.mp4 (MP4 atoms).

Функция apply_tags() дописывает теги по метаданным TrackMetadata, не
затирая существующие. Обложка встраивается только при embed_cover=True
и не пишется, если обложка больше cover_max_size байт (не обрезается,
чтобы не сохранять битые изображения). Для MP4 ISRC пишется в
нестандартном атоме ``----:com.apple.iTunes:ISRC`` (читатели без
поддержки free-form атомов его не увидят — задокументировано как
осознанное ограничение, не как молчаливый пропуск).

Ошибки (нет файла, нечитаемый файл, неизвестный формат) пробрасываются
наверх — вызывающий логирует.
"""

from __future__ import annotations

import base64
from pathlib import Path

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
)
from mutagen.mp4 import MP4, MP4Cover
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis

from subshim.core.models import TrackMetadata

SUPPORTED_SUFFIXES = {".mp3", ".ogg", ".opus", ".flac", ".m4a", ".m4b", ".mp4"}

_MP4_COPYRIGHT = "\xa9"


def apply_tags(
    path: Path,
    metadata: TrackMetadata,
    *,
    embed_cover: bool = True,
    cover_bytes: bytes | None = None,
    cover_max_size: int = 1048576,
) -> None:
    """Записать/дополнить теги файла по метаданным (формат по расширению)."""
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise ValueError(f"unsupported format: {suffix}")

    if suffix == ".mp3":
        _write_id3(path, metadata, embed_cover, cover_bytes, cover_max_size)
    elif suffix in {".ogg", ".opus"}:
        _write_vorbis(path, metadata, embed_cover, cover_bytes, cover_max_size)
    elif suffix == ".flac":
        _write_flac(path, metadata, embed_cover, cover_bytes, cover_max_size)
    else:
        _write_mp4(path, metadata, embed_cover, cover_bytes, cover_max_size)


def _text(value: str | None) -> str | None:
    return value.strip() if value and value.strip() else None


def _write_id3(
    path: Path,
    metadata: TrackMetadata,
    embed_cover: bool,
    cover_bytes: bytes | None,
    cover_max_size: int,
) -> None:
    """ID3v2.4 теги для .mp3."""
    tags = ID3(path)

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
    if metadata.year is not None:
        tags.delall("TDRC")
        tags.add(TDRC(text=[str(metadata.year)]))
    genre = _text(metadata.genre)
    if genre:
        tags.delall("TCON")
        tags.add(TCON(text=[genre]))
    isrc = _text(metadata.isrc)
    if isrc:
        tags.delall("TSRC")
        tags.add(TSRC(text=[isrc]))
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

    if embed_cover and cover_bytes and len(cover_bytes) <= cover_max_size:
        data = cover_bytes
        tags.delall("APIC")
        tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=data))

    tags.save(v2_version=4)


def _write_vorbis(
    path: Path,
    metadata: TrackMetadata,
    embed_cover: bool,
    cover_bytes: bytes | None,
    cover_max_size: int,
) -> None:
    """Vorbis comment теги для .ogg/.opus."""
    if path.suffix.lower() == ".opus":
        tags: OggVorbis | OggOpus = OggOpus(path)
    else:
        tags = OggVorbis(path)

    _vorbis_fields(tags, metadata)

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
) -> None:
    """Vorbis comment + Picture теги для .flac."""
    tags = FLAC(path)
    _vorbis_fields(tags, metadata)

    if embed_cover and cover_bytes and len(cover_bytes) <= cover_max_size:
        picture = Picture()
        picture.type = 3
        picture.mime = "image/jpeg"
        picture.data = cover_bytes
        tags.add_picture(picture)
    tags.save()


def _vorbis_fields(tags: OggVorbis | OggOpus | FLAC, metadata: TrackMetadata) -> None:
    """Общие Vorbis comment поля (для ogg/opus/flac)."""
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
    if metadata.year is not None:
        tags["DATE"] = [str(metadata.year)]
    genre = _text(metadata.genre)
    if genre:
        tags["GENRE"] = [genre]
    isrc = _text(metadata.isrc)
    if isrc:
        tags["ISRC"] = [isrc]
    if metadata.explicit is not None:
        tags["EXPLICIT"] = ["1" if metadata.explicit else "0"]
    if metadata.artist_genres:
        tags["ARTIST_GENRES"] = [str(g) for g in metadata.artist_genres]


def _write_mp4(
    path: Path,
    metadata: TrackMetadata,
    embed_cover: bool,
    cover_bytes: bytes | None,
    cover_max_size: int,
) -> None:
    """MP4 атомы для .m4a/.m4b/.mp4 (ISRC не пишется, см. докстринг модуля)."""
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
    if metadata.year is not None:
        tags[f"{_MP4_COPYRIGHT}day"] = [str(metadata.year)]
    genre = _text(metadata.genre)
    if genre:
        tags[f"{_MP4_COPYRIGHT}gen"] = [genre]
    if metadata.explicit is not None:
        tags["rtng"] = [1 if metadata.explicit else 0]
    if metadata.isrc:
        tags["----:com.apple.iTunes:ISRC"] = [metadata.isrc.encode("utf-8")]
    if metadata.artist_genres:
        tags["----:com.apple.iTunes:ARTIST_GENRES"] = [
            ", ".join(str(g) for g in metadata.artist_genres).encode("utf-8")
        ]

    if embed_cover and cover_bytes and len(cover_bytes) <= cover_max_size:
        tags["covr"] = [MP4Cover(cover_bytes, imageformat=MP4Cover.FORMAT_JPEG)]
    tags.save()
