"""Generate a media fixture for the container smoke test (item 32).

Creates ``<out>/Smoke Artist/Smoke Album/01 - Smoke Song.flac`` - a minimal
valid FLAC (STREAMINFO + VorbisComment) that mutagen reads and that the
local provider serves in search3/stream.

Example: python -m smoke.make_fixture build/music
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
    """Build a valid FLAC with TITLE/ARTIST/ALBUM/TRACKNUMBER tags."""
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
        # A bit of "audio" data so that stream returns a non-empty body.
        + b"\x00" * 4096
    )


def write_fixture(out: pathlib.Path) -> pathlib.Path:
    """Write the fixture into ``out`` and return the path to the FLAC file."""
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
