"""Фейковый провайдер для API-смоук-теста (item 32.2)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import ClassVar

from subshim.core.models import Album, Artist, Playlist, Quality, StreamHandle, Track
from subshim.core.provider import MusicProvider, SearchResult

STREAM_CHUNK = b"\x00" * 4096
# Валидная PNG-сигнатура: \x89PNG\r\n\x1a\n + данные
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100


class FakeProvider(MusicProvider):
    """Провайдер с данными в памяти: 2 трека, 1 альбом, 1 артист, 1 плейлист."""

    id: ClassVar[str] = "fake"
    name: ClassVar[str] = "Fake Provider"

    def __init__(self) -> None:
        self.artist = Artist(
            id="fake:artist-1",
            provider="fake",
            name="Fake Artist",
            track_count=2,
            album_count=1,
        )
        self.track_1 = Track(
            id="fake:track-1",
            provider="fake",
            title="Fake Song One",
            artist="Fake Artist",
            album="Fake Album",
            duration_seconds=180,
            track_number=1,
            cover_url="fake:cover-1",
        )
        self.track_2 = Track(
            id="fake:track-2",
            provider="fake",
            title="Fake Song Two",
            artist="Fake Artist",
            album="Fake Album",
            duration_seconds=210,
            track_number=2,
            cover_url="fake:cover-1",
        )
        self.album = Album(
            id="fake:album-1",
            provider="fake",
            title="Fake Album",
            artist="Fake Artist",
            cover_url="fake:cover-1",
            track_count=2,
            duration_seconds=390,
            tracks=[self.track_1, self.track_2],
        )
        self.playlist = Playlist(
            id="fake:playlist-1",
            provider="fake",
            name="Fake Playlist",
            owner="fake",
            song_count=2,
            entries=[self.track_1, self.track_2],
        )
        self._tracks = {t.id: t for t in (self.track_1, self.track_2)}

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        result = [
            t
            for t in self._tracks.values()
            if query.lower() in t.title.lower() or query.lower() in t.artist.lower()
        ]
        return result[:limit]

    async def search_all(
        self,
        query: str,
        *,
        limit: int = 20,
        artist_count: int = 10,
        album_count: int = 10,
    ) -> SearchResult:
        tracks = await self.search(query, limit=limit)
        return SearchResult(tracks=tracks, artists=[self.artist], albums=[self.album])

    async def get_track(self, track_id: str) -> Track | None:
        return self._tracks.get(f"fake:{track_id}")

    async def get_album(self, album_id: str) -> Album | None:
        return self.album if album_id == "album-1" else None

    async def get_artist(self, artist_id: str) -> Artist | None:
        return self.artist if artist_id == "artist-1" else None

    async def get_playlists(self) -> list[Playlist]:
        return [self.playlist]

    async def get_cover(self, cover_id: str) -> bytes:
        return PNG_BYTES

    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        async def chunks() -> AsyncIterator[bytes]:
            yield STREAM_CHUNK

        return StreamHandle(
            iterator=chunks(),
            content_type="audio/mpeg",
            content_length=len(STREAM_CHUNK),
        )

    async def close(self) -> None:
        return None
