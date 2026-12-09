"""Сгенерировать медиа-фикстуру для контейнерного smoke-теста (item 32).

Создаёт ``<out>/Smoke Artist/Smoke Album/01 - Smoke Song.flac`` — минимальный
валидный FLAC (STREAMINFO + VorbisComment), который читает mutagen и который
local-провайдер отдаёт в search3/stream.

Пример: python -m smoke.make_fixture build/music
"""

from __future__ import annotations

import pathlib
import struct

TITLE = "Fake Song"
ARTIST = "Fake Artist"
ALBUM = "Fake Album"


def _vorbis_comment(fields: dict[str, str]) -> bytes:
    vendor = b"subshim-smoke"
    body = struct.pack("<I", len(vendor)) + vendor + struct.pack("<I", len(fields))
    for key, value in fields.items():
        entry = f"{key}={value}".encode()
        body += struct.pack("<I", len(entry)) + entry
    return body


def _streaminfo() -> bytes:
    st = bytearray(34)
    st[0:2] = (4096).to_bytes(2, "big")  # min block size
    st[2:4] = (4096).to_bytes(2, "big")  # max block size
    st[10:12] = (44100 >> 4).to_bytes(2, "big")
    st[12] = ((44100 & 0xF) << 4) | ((2 - 1) << 1) | 0
    st[13:18] = (15 << 36).to_bytes(5, "big")  # total samples
    return bytes(st)


def _metadata_block(block_type: int, body: bytes, *, last: bool) -> bytes:
    header_byte = (0x80 if last else 0x00) | block_type
    return bytes([header_byte]) + len(body).to_bytes(3, "big") + body


def flac_bytes() -> bytes:
    """Собрать валидный FLAC с тегами TITLE/ARTIST/ALBUM/TRACKNUMBER."""
    comments = _vorbis_comment(
        {
            "TITLE": TITLE,
            "ARTIST": ARTIST,
            "ALBUM": ALBUM,
            "TRACKNUMBER": "1",
        }
    )
    return (
        b"fLaC"
        + _metadata_block(0, _streaminfo(), last=False)
        + _metadata_block(4, comments, last=True)
        # Немного "аудио" данных, чтобы stream вернул непустое тело.
        + b"\x00" * 4096
    )


def write_fixture(out: pathlib.Path) -> pathlib.Path:
    """Записать фикстуру в ``out`` и вернуть путь к FLAC-файлу."""
    track = out / ARTIST / ALBUM / f"01 - {TITLE}.flac"
    track.parent.mkdir(parents=True, exist_ok=True)
    track.write_bytes(flac_bytes())
    return track


def main(argv: list[str] | None = None) -> int:
    import sys

    args = sys.argv[1:] if argv is None else argv
    out = pathlib.Path(args[0] if args else "build/music")
    print(write_fixture(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
