---
modified: 2026-12-06T20:00:00+05:00
---
# Маппинг метаданных → теги (mutagen)

Этот документ описывает, как поля `TrackMetadata` (внутренняя модель) маппятся в теги для каждого поддерживаемого формата.

**Принцип:** запись идемпотентна. Повторный прогон не плодит дубли фреймов (TXXX, ----, и т.д.).

---

## Таблица маппинга

| Поле модели | MP3 (ID3v2.4) | FLAC (VorbisComment) | M4A (MP4) | OGG (VorbisComment) |
|---|---|---|---|---|
| `title` | TIT2 | TITLE | ©nam | TITLE |
| `artist` | TPE1 | ARTIST | ©ART | ARTIST |
| `album_artist` | TPE2 | ALBUMARTIST | aART | ALBUMARTIST |
| `album` | TALB | ALBUM | ©alb | ALBUM |
| `track_number` | TRCK | TRACKNUMBER | trkn | TRACKNUMBER |
| `disc_number` | TPOS | DISCNUMBER | disk | DISCNUMBER |
| `year` | TDRC (DATE) | DATE | ©day | DATE |
| `genre` | TCON | GENRE | ©gen | GENRE |
| `duration_seconds` | TLEN (мс) | — | — | — |
| `isrc` | TSRC | ISRC | ----:com.apple.iTunes:ISRC | ISRC |
| `explicit` | TXXX:EXPLICIT | EXPLICIT | ----:com.apple.iTunes:EXPLICIT | EXPLICIT |
| `cover_url` | APIC (встраивается) | METADATA_BLOCK_PICTURE | covr | METADATA_BLOCK_PICTURE |
| `album` (для обложки) | — | — | — | — |

**Примечания:**
- `TDRC` в ID3v2.4 — полная дата (ISO 8601). Год записывается как `YYYY`.
- `TRCK` и `TPOS` в формате `num/total` (например, `3/10`). Если total неизвестен — только `num`.
- `TLEN` — длительность в миллисекундах (string).
- Обложка: встраивается из кэша (`cover_url` → скачанный файл). Макс. размер — см. `tagging.cover_max_size` в конфиге.

---

## Дополнительные теги (записываются, если есть значение)

| Поле модели | MP3 | FLAC | M4A | OGG |
|---|---|---|---|---|
| `composer` | TCOM | COMPOSER | ©wrt | COMPOSER |
| `lyricist` | TEXT | LYRICIST | ----:com.apple.iTunes:LYRICIST | LYRICIST |
| `conductor` | TPE3 | CONDUCTOR | ----:com.apple.iTunes:CONDUCTOR | CONDUCTOR |
| `bpm` | TBPM | BPM | tmpo | BPM |
| `mood` | TMOO | MOOD | ----:com.apple.iTunes:MOOD | MOOD |
| `comment` | COMM | COMMENT | ©cmt | COMMENT |
| `musicbrainz_trackid` | TXXX:MusicBrainz Track Id | MUSICBRAINZ_TRACKID | ----:com.apple.iTunes:MusicBrainz Track Id | MUSICBRAINZ_TRACKID |
| `musicbrainz_albumid` | TXXX:MusicBrainz Album Id | MUSICBRAINZ_ALBUMID | ----:com.apple.iTunes:MusicBrainz Album Id | MUSICBRAINZ_ALBUMID |
| `musicbrainz_artistid` | TXXX:MusicBrainz Artist Id | MUSICBRAINZ_ARTISTID | ----:com.apple.iTunes:MusicBrainz Artist Id | MUSICBRAINZ_ARTISTID |
| `musicbrainz_albumartistid` | TXXX:MusicBrainz Album Artist Id | MUSICBRAINZ_ALBUMARTISTID | ----:com.apple.iTunes:MusicBrainz Album Artist Id | MUSICBRAINZ_ALBUMARTISTID |
| `acoustid_fingerprint` | TXXX:Acoustid Fingerprint | ACOUSTID_FINGERPRINT | ----:com.apple.iTunes:Acoustid Fingerprint | ACOUSTID_FINGERPRINT |
| `acoustid_id` | TXXX:Acoustid Id | ACOUSTID_ID | ----:com.apple.iTunes:Acoustid Id | ACOUSTID_ID |

---

## Реализация (Tagger)

```python
# core/tagger.py (планируется в Task 3)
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
    """Записывает теги в аудиофайл. Идемпотентно."""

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
        # Удаляем старые фреймы того же типа (идемпотентность)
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

        # Обложка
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

        # Дополнительные теги (если есть в метаданных)
        self._write_extra_mp3(audio, meta)

    def _write_flac(self, audio: FLAC, meta: TrackMetadata, cover: bytes | None):
        # VorbisComment: просто перезаписываем ключи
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

        # Обложка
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

        # Обложка в OGG — через METADATA_BLOCK_PICTURE (как во FLAC)
        if cover:
            # mutagen не поддерживает нативно, нужен workaround
            pass  # TODO: implement via base64 in metadata block

    def _write_extra_mp3(self, audio: ID3, meta: TrackMetadata):
        # MusicBrainz, AcoustID и др. — если есть в meta.extra
        extra = meta.extra or {}
        mapping = {
            "musicbrainz_trackid": "MusicBrainz Track Id",
            "musicbrainz_albumid": "MusicBrainz Album Id",
            "musicbrainz_artistid": "MusicBrainz Artist Id",
            "musicbrainz_albumartistid": "MusicBrainz Album Artist Id",
            "acoustid_fingerprint": "Acoustid Fingerprint",
            "acoustid_id": "Acoustid Id",
        }
        for key, desc in mapping.items():
            if val := extra.get(key):
                # Удаляем старый TXXX с тем же desc
                for k in list(audio.keys()):
                    if k.startswith("TXXX:") and audio[k].desc == desc:
                        del audio[k]
                audio.add(TXXX(encoding=3, desc=desc, text=str(val)))
```

---

## Правила валидации тегов

1. **Длина строк**: обрезать до разумных лимитов (ID3: 255 байт на фрейм, Vorbis: без строгого лимита, но разумно).
2. **Кодировка**: UTF-8 везде (mutagen делает это по умолчанию).
3. **Очистка**: перед записью — `strip()`, удаление управляющих символов.
4. **Отсутствие значения**: не писать пустой тег (лучше не писать вообще).
5. **Обложка**: если `cover_url` есть, но скачать не удалось — пишем без обложки, warning в лог.

---

## Тестирование

Для каждого формата (mp3, flac, m4a, ogg):
1. Создать тестовый файл (тишина 1 сек).
2. Вызвать `TagWriter.write()` с полным набором метаданных.
3. Прочитать файл обратно через mutagen.
4. Проверить, что все поля записаны корректно.
5. Вызвать `write()` второй раз — проверить, что дублей нет.
6. Проверить, что файл валиден (проигрывается).