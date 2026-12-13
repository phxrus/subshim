"""Provider for a local music folder.

Scans the folder config["url"] (for the local type the URL field is a folder path).
Reads the audio file tags with mutagen.
"""

from __future__ import annotations

import asyncio
import datetime
import pathlib
import random
import time
from dataclasses import dataclass, field
from typing import Any, ClassVar

import mutagen

from subshim.core.models import Album, Artist, Quality, StreamHandle, Track
from subshim.core.provider import MusicProvider, ProviderFeature

__all__ = ["LocalProvider"]

AUDIO_EXTENSIONS = {
    ".flac",
    ".mp3",
    ".m4a",
    ".ogg",
    ".opus",
    ".wma",
    ".aac",
    ".wav",
}

COVER_FILES = ("cover.jpg", "cover.png", "folder.jpg", "folder.png", "album.jpg")


@dataclass
class _IndexCache:
    """Cache of the folder index."""

    scanned_ts: float = 0.0
    tracks_by_id: dict[str, Track] = field(default_factory=dict)
    albums_by_dir: dict[str, Album] = field(default_factory=dict)
    artists_by_name: dict[str, Artist] = field(default_factory=dict)


class LocalProvider(MusicProvider):
    """Provider that serves music from a local folder.

    id: ClassVar[str] = "local"
    name: ClassVar[str] = "Local Folder"
    """

    id: ClassVar[str] = "local"
    name: ClassVar[str] = "Local Folder"
    capabilities: ClassVar[frozenset[ProviderFeature]] = frozenset(
        {
            ProviderFeature.SEARCH,
            ProviderFeature.GET_TRACK,
            ProviderFeature.GET_ALBUM,
            ProviderFeature.GET_ARTIST,
            ProviderFeature.STREAM,
            ProviderFeature.COVER_ART,
            ProviderFeature.LIBRARY_TRACKS,
        }
    )

    def __init__(self, config: dict[str, Any]) -> None:
        """Create the provider.

        config["url"] is the folder with the music. The folder may not exist
        at creation time; the check happens lazily on the first scan.
        """
        self._folder = pathlib.Path(config["url"])
        self._cache = _IndexCache()
        self._lock = asyncio.Lock()

    async def _ensure_index(self) -> None:
        """Scan the folder lazily, once."""
        async with self._lock:
            if self._cache.scanned_ts != 0:
                return
            self._cache = await asyncio.to_thread(self._scan_folder)

    def _scan_folder(self) -> _IndexCache:
        """Recursively scan the folder and build the index (synchronous)."""
        tracks_by_id: dict[str, Track] = {}
        albums_by_dir: dict[str, list[Track]] = {}
        artists_tracks: dict[str, list[Track]] = {}

        root = self._folder
        if not root.exists():
            return _IndexCache(tracks_by_id=tracks_by_id)

        for path in root.rglob("*"):
            if not path.is_file():
                continue
            if path.suffix.lower() not in AUDIO_EXTENSIONS:
                continue

            track = self._parse_track(path, root)
            if track is None:
                continue

            tracks_by_id[track.id] = track

            rel_dir = path.parent.relative_to(root).as_posix()
            albums_by_dir.setdefault(rel_dir, []).append(track)
            artists_tracks.setdefault(track.artist, []).append(track)

        albums: dict[str, Album] = {}
        artists: dict[str, Artist] = {}

        for rel_dir, dir_tracks in albums_by_dir.items():
            album_name = pathlib.PurePosixPath(rel_dir).name or rel_dir
            parent = pathlib.PurePosixPath(rel_dir).parent.as_posix()
            if parent in (".", ""):
                album_artist = "Unknown"
            else:
                album_artist = pathlib.PurePosixPath(parent).name

            duration = sum((t.duration_seconds or 0) for t in dir_tracks)
            cover_url = f"local:{rel_dir}"

            albums[rel_dir] = Album(
                id=f"local:{rel_dir}",
                provider=self.id,
                title=album_name,
                artist=album_artist,
                cover_url=cover_url,
                track_count=len(dir_tracks),
                duration_seconds=duration,
                tracks=dir_tracks,
            )

            artist_tracks = artists_tracks.get(album_artist, [])
            artist_albums = [a for a in albums.values() if a.artist == album_artist]
            artists[album_artist] = Artist(
                id=f"local:{album_artist}",
                provider=self.id,
                name=album_artist,
                cover_url=None,
                album_count=len(artist_albums),
                track_count=len(artist_tracks),
            )

        return _IndexCache(
            scanned_ts=time.time(),
            tracks_by_id=tracks_by_id,
            albums_by_dir=albums,
            artists_by_name=artists,
        )

    def _parse_track(self, path: Any, root: Any) -> Track | None:
        """Parse a single audio file into a Track. Falls back if tags fail."""
        try:
            rel = pathlib.PurePosixPath(path.relative_to(root)).as_posix()
            external_id = rel
        except ValueError:
            return None

        tags = None
        bitrate = None
        duration = None
        try:
            audio = mutagen.File(path)
            if audio is not None:
                tags = audio.tags
                info = audio.info
                bitrate = getattr(info, "bitrate", None)
                duration = getattr(info, "length", None)
                if duration is not None:
                    duration = int(duration)
        except Exception:  # noqa: BLE001 - unreadable audio must not abort the scan
            tags = None
            bitrate = None
            duration = None

        title = path.stem
        artist = "Unknown"
        album = path.stem
        genre = None
        year = None
        track_number = None
        disc_number = None
        album_artist = None

        rel_dir = pathlib.PurePosixPath(path.parent.relative_to(root)).as_posix()

        if tags is not None:
            title = self._tag_first(tags, "TITLE", "TIT2", "©nam", default=path.stem)
            artist = self._tag_first(tags, "ARTIST", "TPE1", "©ART", default="Unknown")
            album = self._tag_first(tags, "ALBUM", "TALB", "©alb", default=path.stem)
            genre = self._tag_first(tags, "GENRE", "TCON", "©gen", default=None)
            year_raw = self._tag_first(tags, "DATE", "TDRC", "©day", default=None)
            if year_raw is not None:
                try:
                    year = int(str(year_raw)[:4])
                except (ValueError, TypeError):
                    year = None
            track_number = self._tag_first(
                tags, "TRACK", "TRCK", "trkn", default=None, cast=int
            )
            disc_number = self._tag_first(tags, "DISC", "TPOS", default=None, cast=int)
            album_artist = self._tag_first(tags, "ALBUMARTIST", "TPE2", default=None)
        else:
            parent_name = pathlib.PurePosixPath(rel_dir).parent.name
            if parent_name and rel_dir not in (".", ""):
                artist = parent_name
                album = pathlib.PurePosixPath(rel_dir).name
            else:
                artist = "Unknown"
                album = path.stem

        cover_url = f"local:{rel_dir}" if rel_dir else f"local:{path.stem}"

        try:
            file_size = path.stat().st_size
        except OSError:
            file_size = None

        mtime = path.stat().st_mtime if path.exists() else None
        downloaded_at = None
        if mtime is not None:
            downloaded_at = datetime.datetime.fromtimestamp(
                mtime, tz=datetime.UTC
            ).isoformat()

        ext = path.suffix.lower().lstrip(".")

        return Track(
            id=f"local:{external_id}",
            provider=self.id,
            title=title,
            artist=artist,
            album=album,
            album_artist=album_artist,
            duration_seconds=duration,
            track_number=track_number,
            disc_number=disc_number,
            year=year,
            genre=genre,
            cover_url=cover_url,
            file_size=file_size,
            bitrate=bitrate,
            codec=ext,
            downloaded_quality=Quality.LOSSLESS
            if ext in ("flac", "wav")
            else Quality.UNKNOWN,
            downloaded_at=downloaded_at,
        )

    @staticmethod
    def _tag_first(
        tags: Any,
        *names: str,
        default: Any = None,
        cast: type | None = None,
    ) -> Any:
        """Return the first non-empty tag value from the list of names."""
        for name in names:
            try:
                value = tags.get(name)
            except (AttributeError, KeyError, TypeError, ValueError):
                # mutagen's Vorbis comment raises ValueError for keys that are
                # not valid UTF-8 (e.g. the "©gen" MP4 alias) — treat as absent.
                continue
            if value is None:
                continue
            if isinstance(value, list):
                if not value:
                    continue
                value = value[0]
            if cast is not None:
                try:
                    value = cast(value)
                except (ValueError, TypeError):
                    continue
            if value != "":
                return value
        return default

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        """Search by substring (case-insensitive) in title/artist/album/path."""
        await self._ensure_index()
        q = query.lower()
        results: list[Track] = []
        for track in self._cache.tracks_by_id.values():
            if (
                q in track.title.lower()
                or q in track.artist.lower()
                or q in (track.album or "").lower()
                or q in track.id.lower()
            ):
                results.append(track)
                if len(results) >= limit:
                    break
        return results

    async def search_all(
        self,
        query: str,
        *,
        limit: int = 20,
        artist_count: int = 10,
        album_count: int = 10,
    ) -> Any:
        """Search returning tracks, artists and albums."""
        from subshim.core.provider import SearchResult

        await self._ensure_index()
        q = query.lower()

        tracks: list[Track] = []
        for track in self._cache.tracks_by_id.values():
            if (
                q in track.title.lower()
                or q in track.artist.lower()
                or q in (track.album or "").lower()
                or q in track.id.lower()
            ):
                tracks.append(track)
                if len(tracks) >= limit:
                    break

        artists: list[Artist] = []
        for name, artist in self._cache.artists_by_name.items():
            if q in name.lower():
                artists.append(artist)
                if len(artists) >= artist_count:
                    break

        albums: list[Album] = []
        for rel_dir, album in self._cache.albums_by_dir.items():
            if q in album.title.lower() or q in rel_dir.lower():
                albums.append(album)
                if len(albums) >= album_count:
                    break

        return SearchResult(tracks=tracks, artists=artists, albums=albums)

    async def get_track(self, track_id: str) -> Track | None:
        """Fetch a track by external_id (relative path)."""
        await self._ensure_index()
        key = track_id if ":" in track_id else f"local:{track_id}"
        return self._cache.tracks_by_id.get(key)

    async def get_all_artists(self) -> list[Artist]:
        """All unique artists from the scanned tracks."""
        await self._ensure_index()
        return list(self._cache.artists_by_name.values())

    async def get_album(self, album_id: str) -> Album | None:
        """Fetch an album by external_id (relative path of the folder)."""
        await self._ensure_index()
        external_id = album_id.split(":", 1)[1] if ":" in album_id else album_id
        return self._cache.albums_by_dir.get(external_id)

    async def get_artist(self, artist_id: str) -> Artist | None:
        """Fetch an artist by name."""
        await self._ensure_index()
        name = artist_id.split(":", 1)[1] if ":" in artist_id else artist_id
        return self._cache.artists_by_name.get(name)

    async def get_album_list(
        self, list_type: str, *, size: int = 10, offset: int = 0
    ) -> list[Album]:
        """Album list: "newest"/"recent" by mtime, "random" is shuffled."""
        await self._ensure_index()
        albums = list(self._cache.albums_by_dir.values())

        if list_type in ("newest", "recent"):

            def album_mtime(album: Album) -> float:
                mtimes: list[float] = []
                for t in album.tracks:
                    mtime = t.downloaded_at
                    if mtime:
                        try:
                            mtimes.append(
                                datetime.datetime.fromisoformat(mtime).timestamp()
                            )
                        except ValueError:
                            pass
                return max(mtimes) if mtimes else 0.0

            albums.sort(key=album_mtime, reverse=True)
        elif list_type == "random":
            random.shuffle(albums)
        else:
            return []

        return albums[offset : offset + size]

    async def get_random_songs(
        self,
        *,
        size: int = 10,
        genre: str | None = None,
        from_year: int | None = None,
        to_year: int | None = None,
    ) -> list[Track]:
        """Random tracks with an optional genre filter."""
        await self._ensure_index()
        tracks = list(self._cache.tracks_by_id.values())
        if genre:
            tracks = [t for t in tracks if t.genre and t.genre.lower() == genre.lower()]
        if from_year is not None:
            tracks = [t for t in tracks if t.year is not None and t.year >= from_year]
        if to_year is not None:
            tracks = [t for t in tracks if t.year is not None and t.year <= to_year]
        k = min(size, len(tracks))
        return random.sample(tracks, k) if k else []

    async def get_songs_by_genre(
        self, genre: str, *, count: int = 10, offset: int = 0
    ) -> list[Track]:
        """Tracks of a genre."""
        await self._ensure_index()
        tracks = [
            t
            for t in self._cache.tracks_by_id.values()
            if t.genre and t.genre.lower() == genre.lower()
        ]
        return tracks[offset : offset + count]

    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        """Open a read stream of the file in 64 KiB chunks."""
        await self._ensure_index()
        key = track_id if ":" in track_id else f"local:{track_id}"
        track = self._cache.tracks_by_id.get(key)
        if track is None:
            raise FileNotFoundError(f"Track not found: {track_id}")

        path = self._folder / pathlib.PurePosixPath(key.split(":", 1)[1])
        if not path.exists():
            raise FileNotFoundError(f"File not found: {path}")

        content_type = self._content_type(path.suffix.lower())

        async def _iterator() -> Any:
            def read_chunks() -> Any:
                with open(path, "rb") as f:
                    while True:
                        chunk = f.read(64 * 1024)
                        if not chunk:
                            break
                        yield chunk

            for chunk in await asyncio.to_thread(list, read_chunks()):
                yield chunk

        return StreamHandle(
            iterator=_iterator(),
            content_type=content_type,
            content_length=path.stat().st_size,
        )

    @staticmethod
    def _content_type(ext: str) -> str:
        mapping = {
            ".flac": "audio/flac",
            ".mp3": "audio/mpeg",
            ".m4a": "audio/mp4",
            ".ogg": "audio/ogg",
            ".opus": "audio/ogg",
            ".wma": "audio/x-ms-wma",
            ".aac": "audio/aac",
            ".wav": "audio/wav",
        }
        return mapping.get(ext, "application/octet-stream")

    async def get_cover(self, cover_id: str) -> bytes:
        """Album cover: a file in the folder first, then the embedded APIC."""
        await self._ensure_index()
        album_rel = cover_id.split(":", 1)[1] if ":" in cover_id else cover_id
        album_dir = self._folder / pathlib.PurePosixPath(album_rel)

        if album_dir.is_dir():
            for name in COVER_FILES:
                cover_path = album_dir / name
                if cover_path.is_file():
                    return cover_path.read_bytes()

            for path in sorted(album_dir.iterdir()):
                if path.suffix.lower() in AUDIO_EXTENSIONS:
                    try:
                        audio = mutagen.File(path)
                    except Exception:  # noqa: S112, BLE001 - one corrupt audio file must not abort cover scan
                        continue
                    if audio is None:
                        continue
                    cover = self._extract_apic(audio)
                    if cover is not None:
                        return cover

        raise FileNotFoundError(f"Cover not found for album: {cover_id}")

    @staticmethod
    def _extract_apic(audio: Any) -> bytes | None:
        """Extract the embedded cover (APIC/FLAC picture/VorbisComment)."""
        try:
            tags = audio.tags
            if tags is not None:
                for key in tags.keys():  # noqa: SIM118 - explicit keys() for tag-dict clarity
                    if key.startswith("APIC"):
                        apic = tags.get(key)
                        if apic is not None:
                            data = getattr(apic, "data", None)
                            if data and isinstance(data, bytes):
                                return data
        except Exception:  # noqa: BLE001, S110 - missing tags degrade to no cover
            pass

        try:
            pictures = getattr(audio, "pictures", None)
            if pictures:
                for pic in pictures:
                    data = getattr(pic, "data", None)
                    if data and isinstance(data, bytes):
                        return data
        except Exception:  # noqa: BLE001, S110 - missing tags degrade to no cover
            pass

        return None

    async def close(self) -> None:
        """Release resources (nothing to do for the local provider)."""
