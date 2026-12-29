---
modified: 2026-12-06T20:00:00+05:00
---

# Metadata-to-tag mapping (mutagen)

This document describes how `TrackMetadata` fields (the internal model)
map to tags in each supported format.

**Principle:** writes are idempotent. Re-running does not accumulate
duplicate frames (TXXX, `----`, and so on).

---

## Mapping table

| Model field | MP3 (ID3v2.4) | FLAC (VorbisComment) | M4A (MP4) | OGG (VorbisComment) |
|---|---|---|---|---|
| `title` | TIT2 | TITLE | ©nam | TITLE |
| `artist` | TPE1 | ARTIST | ©ART | ARTIST |
| `album_artist` | TPE2 | ALBUMARTIST | aART | ALBUMARTIST |
| `album` | TALB | ALBUM | ©alb | ALBUM |
| `track_number` | TRCK | TRACKNUMBER | trkn | TRACKNUMBER |
| `disc_number` | TPOS | DISCNUMBER | disk | DISCNUMBER |
| `year` | TDRC (DATE) | DATE | ©day | DATE |
| `genre` | TCON | GENRE | ©gen | GENRE |
| `duration_seconds` | TLEN (ms) | — | — | — |
| `isrc` | TSRC | ISRC | `----:com.apple.iTunes:ISRC` | ISRC |
| `explicit` | TXXX:EXPLICIT | EXPLICIT | `----:com.apple.iTunes:EXPLICIT` | EXPLICIT |
| cover (from `cover_url`) | APIC (embedded) | METADATA_BLOCK_PICTURE | covr | METADATA_BLOCK_PICTURE |
| lyrics | USLT (lang eng) | LYRICS | ©lyr | LYRICS |

**Notes:**

- `TDRC` in ID3v2.4 is a full date (ISO 8601). The year is written as `YYYY`.
- `TRCK` and `TPOS` use the `num/total` form (for example, `3/10`). If
  total is unknown, only `num`.
- `TLEN` is the duration in milliseconds (as a string).
- Cover art is embedded from the cache (`cover_url` -> downloaded file).
  Maximum size is controlled by `tagging.cover_max_size` in the config.

### Enrichment tags

When `Track.extra["enrichment"]` contains valid schema version 1 data
(`fields` and `sources` maps per ADR-0025), the tag writer also reads
enrichment values. Explicit `Track`/provider fields always take precedence;
enrichment fills only fields missing from the track metadata. Invalid or
malformed enrichment is ignored without failing tag writing.

| Enrichment field | MP3 | FLAC/OGG | M4A |
|---|---|---|---|
| `musicbrainz_trackid` | TXXX:MUSICBRAINZ_TRACKID | MUSICBRAINZ_TRACKID | `----:com.apple.iTunes:MUSICBRAINZ_TRACKID` |
| `musicbrainz_albumid` | TXXX:MUSICBRAINZ_ALBUMID | MUSICBRAINZ_ALBUMID | `----:com.apple.iTunes:MUSICBRAINZ_ALBUMID` |
| `isrc` | TSRC | ISRC | `----:com.apple.iTunes:ISRC` |
| `year` | TDRC | DATE | ©day |
| `artist_genres` | TCON (multiple text values) | GENRE (multiple values) | ©gen (multiple values) |

`artist_genres` is written as a multi-value `GENRE` only when neither an
explicit `genre` nor explicit `artist_genres` is present; explicit
`artist_genres` keeps its existing `ARTIST_GENRES` mapping and suppresses the
enriched value. Enrichment `genre` is not consumed.

---

## Additional tags (written only if a value is present)

| Model field | MP3 | FLAC | M4A | OGG |
|---|---|---|---|---|
| `composer` | TCOM | COMPOSER | ©wrt | COMPOSER |
| `lyricist` | TEXT | LYRICIST | `----:com.apple.iTunes:LYRICIST` | LYRICIST |
| `conductor` | TPE3 | CONDUCTOR | `----:com.apple.iTunes:CONDUCTOR` | CONDUCTOR |
| `bpm` | TBPM | BPM | tmpo | BPM |
| `mood` | TMOO | MOOD | `----:com.apple.iTunes:MOOD` | MOOD |
| `comment` | COMM | COMMENT | ©cmt | COMMENT |
| `musicbrainz_trackid` | TXXX:MUSICBRAINZ_TRACKID | MUSICBRAINZ_TRACKID | `----:com.apple.iTunes:MUSICBRAINZ_TRACKID` | MUSICBRAINZ_TRACKID |
| `musicbrainz_albumid` | TXXX:MUSICBRAINZ_ALBUMID | MUSICBRAINZ_ALBUMID | `----:com.apple.iTunes:MUSICBRAINZ_ALBUMID` | MUSICBRAINZ_ALBUMID |
| `musicbrainz_artistid` | TXXX:MusicBrainz Artist Id | MUSICBRAINZ_ARTISTID | `----:com.apple.iTunes:MusicBrainz Artist Id` | MUSICBRAINZ_ARTISTID |
| `musicbrainz_albumartistid` | TXXX:MusicBrainz Album Artist Id | MUSICBRAINZ_ALBUMARTISTID | `----:com.apple.iTunes:MusicBrainz Album Artist Id` | MUSICBRAINZ_ALBUMARTISTID |
| `acoustid_fingerprint` | TXXX:Acoustid Fingerprint | ACOUSTID_FINGERPRINT | `----:com.apple.iTunes:Acoustid Fingerprint` | ACOUSTID_FINGERPRINT |
| `acoustid_id` | TXXX:Acoustid Id | ACOUSTID_ID | `----:com.apple.iTunes:Acoustid Id` | ACOUSTID_ID |

---

## Implementation (Tagger)

```python
# core/tagger.py (planned for Task 3)
from mutagen import File
from mutagen.id3 import (
    ID3,
    TIT2,
    TPE1,
    TPE2,
    TALB,
    TRCK,
    TPOS,
    TDRC,
    TCON,
    TLEN,
    TSRC,
    APIC,
    TXXX,
    COMM,
)
from mutagen.flac import FLAC, Picture
from mutagen.mp4 import MP4, MP4Cover
from mutagen.oggvorbis import OggVorbis
from subshim.core.models import TrackMetadata


class TagWriter:
    """Writes tags to an audio file. Idempotent."""

    def write(
        self, path: Path, metadata: TrackMetadata, cover_bytes: bytes | None = None
    ) -> None:
        audio = File(path)
        if audio is None:
            raise ValueError(f"Unsupported format: {path.suffix}")

        if isinstance(audio, ID3):  # MP3
            self._write_mp3(audio, metadata, cover_bytes)
        elif isinstance(audio, FLAC):
            self._write_flac(audio, metadata, cover_bytes)
        elif isinstance(audio, MP4):
            self._write_m4a(audio, metadata, cover_bytes)
        elif isinstance(audio, OggVorbis):
            self._write_ogg(audio, metadata, cover_bytes)
        else:
            raise ValueError(f"Unsupported format: {type(audio)}")

        audio.save()

    def _write_mp3(self, audio: ID3, meta: TrackMetadata, cover: bytes | None):
        # Remove existing frames of the same type (idempotency)
        for key in list(audio.keys()):
            if key.startswith(
                (
                    "TIT2",
                    "TPE1",
                    "TPE2",
                    "TALB",
                    "TRCK",
                    "TPOS",
                    "TDRC",
                    "TCON",
                    "TLEN",
                    "TSRC",
                    "TXXX:EXPLICIT",
                )
            ):
                del audio[key]

        audio.add(TIT2(encoding=3, text=meta.title))
        audio.add(TPE1(encoding=3, text=meta.artist))
        if meta.album_artist:
            audio.add(TPE2(encoding=3, text=meta.album_artist))
        if meta.album:
            audio.add(TALB(encoding=3, text=meta.album))
        if meta.track_number:
            text = f"{meta.track_number}"
            if meta.total_tracks:
                text += f"/{meta.total_tracks}"
            audio.add(TRCK(encoding=3, text=text))
        if meta.disc_number:
            text = f"{meta.disc_number}"
            if meta.total_discs:
                text += f"/{meta.total_discs}"
            audio.add(TPOS(encoding=3, text=text))
        if meta.year:
            audio.add(TDRC(encoding=3, text=str(meta.year)))
        if meta.genre:
            audio.add(TCON(encoding=3, text=meta.genre))
        if meta.duration_seconds:
            audio.add(TLEN(encoding=3, text=str(meta.duration_seconds * 1000)))
        if meta.isrc:
            audio.add(TSRC(encoding=3, text=meta.isrc))
        if meta.explicit is not None:
            audio.add(
                TXXX(encoding=3, desc="EXPLICIT", text="1" if meta.explicit else "0")
            )

        # Cover art
        if cover:
            for key in list(audio.keys()):
                if key.startswith("APIC"):
                    del audio[key]
            audio.add(
                APIC(
                    encoding=3,
                    mime="image/jpeg" if cover[:2] == b"\xff\xd8" else "image/png",
                    type=3,  # Cover (front)
                    desc="Cover",
                    data=cover,
                )
            )

        # Additional tags (if present)
        self._write_extra_mp3(audio, meta)

    def _write_flac(self, audio: FLAC, meta: TrackMetadata, cover: bytes | None):
        # VorbisComment: overwrite keys
        audio.clear()

        audio["title"] = meta.title
        audio["artist"] = meta.artist
        if meta.album_artist:
            audio["albumartist"] = meta.album_artist
        if meta.album:
            audio["album"] = meta.album
        if meta.track_number:
            audio["tracknumber"] = str(meta.track_number)
        if meta.disc_number:
            audio["discnumber"] = str(meta.disc_number)
        if meta.year:
            audio["date"] = str(meta.year)
        if meta.genre:
            audio["genre"] = meta.genre
        if meta.isrc:
            audio["isrc"] = meta.isrc
        if meta.explicit is not None:
            audio["explicit"] = "1" if meta.explicit else "0"

        # Cover art
        if cover:
            audio.clear_pictures()
            pic = Picture()
            pic.type = 3
            pic.mime = "image/jpeg" if cover[:2] == b"\xff\xd8" else "image/png"
            pic.data = cover
            audio.add_picture(pic)

    def _write_m4a(self, audio: MP4, meta: TrackMetadata, cover: bytes | None):
        audio.clear()

        audio["\xa9nam"] = meta.title
        audio["\xa9ART"] = meta.artist
        if meta.album_artist:
            audio["aART"] = meta.album_artist
        if meta.album:
            audio["\xa9alb"] = meta.album
        if meta.track_number:
            audio["trkn"] = [(meta.track_number, meta.total_tracks or 0)]
        if meta.disc_number:
            audio["disk"] = [(meta.disc_number, meta.total_discs or 0)]
        if meta.year:
            audio["\xa9day"] = str(meta.year)
        if meta.genre:
            audio["\xa9gen"] = meta.genre
        if meta.isrc:
            audio["----:com.apple.iTunes:ISRC"] = meta.isrc.encode()
        if meta.explicit is not None:
            audio["----:com.apple.iTunes:EXPLICIT"] = b"1" if meta.explicit else b"0"

        if cover:
            audio["covr"] = [
                MP4Cover(
                    cover,
                    imageformat=MP4Cover.FORMAT_JPEG
                    if cover[:2] == b"\xff\xd8"
                    else MP4Cover.FORMAT_PNG,
                )
            ]

    def _write_ogg(self, audio: OggVorbis, meta: TrackMetadata, cover: bytes | None):
        audio.clear()

        audio["title"] = meta.title
        audio["artist"] = meta.artist
        if meta.album_artist:
            audio["albumartist"] = meta.album_artist
        if meta.album:
            audio["album"] = meta.album
        if meta.track_number:
            audio["tracknumber"] = str(meta.track_number)
        if meta.disc_number:
            audio["discnumber"] = str(meta.disc_number)
        if meta.year:
            audio["date"] = str(meta.year)
        if meta.genre:
            audio["genre"] = meta.genre
        if meta.isrc:
            audio["isrc"] = meta.isrc
        if meta.explicit is not None:
            audio["explicit"] = "1" if meta.explicit else "0"

        # OGG cover art goes through METADATA_BLOCK_PICTURE (like FLAC)
        if cover:
            # mutagen does not support this natively; requires a workaround
            pass  # TODO: implement via base64 in metadata block

    def _write_extra_mp3(self, audio: ID3, meta: TrackMetadata):
        # MusicBrainz, AcoustID, etc. — if present in meta.extra
        extra = meta.extra or {}
        mapping = {
            "musicbrainz_trackid": "MUSICBRAINZ_TRACKID",
            "musicbrainz_albumid": "MUSICBRAINZ_ALBUMID",
            "musicbrainz_artistid": "MusicBrainz Artist Id",
            "musicbrainz_albumartistid": "MusicBrainz Album Artist Id",
            "acoustid_fingerprint": "Acoustid Fingerprint",
            "acoustid_id": "Acoustid Id",
        }
        for key, desc in mapping.items():
            if val := extra.get(key):
                # Remove any old TXXX with the same desc
                for k in list(audio.keys()):
                    if k.startswith("TXXX:") and audio[k].desc == desc:
                        del audio[k]
                audio.add(TXXX(encoding=3, desc=desc, text=str(val)))
```

---
## Tag validation rules
1. **String length:** truncate to sensible limits (ID3: 255 bytes per  
    frame; Vorbis: no hard limit, but a sensible cap applies).
2. **Encoding:** UTF-8 everywhere (mutagen does this by default).
3. **Normalization:** before writing, `strip()` and remove control  
    characters.
4. **Missing value:** do not write an empty tag (skip it entirely).
5. **Cover art:** if `cover_url` exists but the fetch fails, write the  
    file without a cover and log a warning.

---

## Testing

For each format (mp3, flac, m4a, ogg):
1. Create a test file (one second of silence).
2. Call `TagWriter.write()` with the full set of metadata.
3. Read the file back through mutagen.
4. Verify all fields were written correctly.
5. Call `write()` a second time and verify no duplicates appear.
6. Verify the file is still valid (plays).
