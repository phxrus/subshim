"""Proof that the WRITE and DELETE conformance checks bite (ADR-0014)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any, ClassVar, cast

import pytest

from subshim.core.models import Lyrics, StreamHandle, Track
from subshim.core.provider import MusicProvider, ProviderFeature, UnsupportedOperation
from subshim.testkit.plugin import (
    check_capability_methods,
    check_delete,
    check_write,
)

_T = "Artist/Album/01 Track.mp3"


class LibraryStub(MusicProvider):
    """Provider over an in-memory library: writes and deletes stick."""

    id = "test-library"
    name = "Test Library"
    capabilities: ClassVar[frozenset[ProviderFeature]] = frozenset(
        {ProviderFeature.WRITE, ProviderFeature.DELETE}
    )
    transport: ClassVar[str | None] = "filesystem"
    files: dict[str, bytes]

    def __init__(self) -> None:
        self.files = {_T: b"old-bytes"}

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return await self.list_tracks()

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        async def _aiter() -> AsyncIterator[bytes]:
            yield self.files[track_id]

        return StreamHandle(_aiter(), "audio/mpeg")

    async def write_track(self, track_id: str, data: bytes) -> None:
        self.files[track_id] = data

    async def delete_track(self, track_id: str) -> None:
        self.files.pop(track_id, None)

    async def list_tracks(self) -> list[Track]:
        return [
            Track(id=f"{self.id}:{name}", provider=self.id, title=name, artist="A")
            for name in self.files
        ]


class BadStub(LibraryStub):
    """Declares WRITE and DELETE; write does nothing, delete raises."""

    capabilities = frozenset({ProviderFeature.WRITE, ProviderFeature.DELETE})

    async def write_track(self, track_id: str, data: bytes) -> None:
        return

    async def delete_track(self, track_id: str) -> None:
        raise UnsupportedOperation("not implemented")


class RaisingWriteStub(LibraryStub):
    """Declares WRITE; write_track() raises."""

    capabilities = frozenset({ProviderFeature.WRITE})

    async def write_track(self, track_id: str, data: bytes) -> None:
        raise UnsupportedOperation("not implemented")


class NoCoverStub(LibraryStub):
    """Declares COVER_ART without get_cover: only the ABC default exists."""

    capabilities = frozenset({ProviderFeature.COVER_ART})


class RatedStub(LibraryStub):
    """Declares RATINGS but relies on the MusicProvider base defaults."""

    capabilities = frozenset({ProviderFeature.RATINGS})


class NoOpDeleteStub(LibraryStub):
    """Declares DELETE; delete_track() returns without removing anything."""

    capabilities = frozenset({ProviderFeature.DELETE})

    async def delete_track(self, track_id: str) -> None:
        return


class MissingMethodStub:
    """Declares WRITE with no write_track() at all."""

    capabilities = frozenset({ProviderFeature.WRITE})


def _delete(stub: type[LibraryStub]) -> LibraryStub:
    p = stub()
    check_delete(stub, instance=p, track_id=_T, list_tracks=p.list_tracks)
    return p


def test_good_fixture_passes_both_checks() -> None:
    p = LibraryStub()
    check_write(LibraryStub, instance=p, track_id=_T, data=b"new-bytes")
    check_capability_methods(LibraryStub, instance=p)
    assert _delete(LibraryStub).files == {}


def test_write_with_noop_method_fails() -> None:
    with pytest.raises(AssertionError, match="did not replace"):
        check_write(BadStub, instance=BadStub(), track_id=_T)


def test_write_that_raises_fails() -> None:
    with pytest.raises(AssertionError, match="WRITE raised"):
        check_write(RaisingWriteStub, instance=RaisingWriteStub(), track_id=_T)


def test_delete_that_raises_fails() -> None:
    with pytest.raises(AssertionError, match="DELETE raised"):
        _delete(BadStub)


def test_delete_with_noop_method_fails() -> None:
    p = NoOpDeleteStub()
    with pytest.raises(AssertionError, match="did not remove"):
        check_delete(NoOpDeleteStub, instance=p, track_id=_T, list_tracks=p.list_tracks)
    assert _T in p.files


def test_abc_defaults_raise_unsupported_operation() -> None:
    """A provider that declares nothing keeps working: defaults only raise."""
    p = LibraryStub()
    with pytest.raises(UnsupportedOperation):
        asyncio.run(MusicProvider.write_track(p, _T, b"x"))
    with pytest.raises(UnsupportedOperation):
        asyncio.run(MusicProvider.delete_track(p, _T))


def test_starred_abc_defaults() -> None:
    """Undeclared STARRED uses MusicProvider defaults: get_starred returns [],
    star() and unstar() raise UnsupportedOperation."""
    p = LibraryStub()
    assert asyncio.run(MusicProvider.get_starred(p)) == []
    with pytest.raises(UnsupportedOperation):
        asyncio.run(MusicProvider.star(p, _T))
    with pytest.raises(UnsupportedOperation):
        asyncio.run(MusicProvider.unstar(p, _T))


def test_capability_methods_rejects_unmapped_capability() -> None:
    with pytest.raises(AssertionError, match="only the MusicProvider base defines"):
        check_capability_methods(RatedStub)


def test_capability_methods_rejects_abc_default() -> None:
    with pytest.raises(AssertionError, match="'cover_art' maps to 'get_cover'"):
        check_capability_methods(NoCoverStub)


def test_capability_methods_rejects_missing_method() -> None:
    with pytest.raises(AssertionError, match="'write' maps to 'write_track'"):
        check_capability_methods(cast(type[MusicProvider], MissingMethodStub))


def test_capability_methods_rejects_non_callable_method() -> None:
    p = LibraryStub()
    cast(Any, p).write_track = 42
    with pytest.raises(AssertionError, match="not callable"):
        check_capability_methods(LibraryStub, instance=p)


class PlaylistsOnlyGetPlaylistsStub(LibraryStub):
    """Declares PLAYLISTS but implements only get_playlists (get_playlist missing)."""

    capabilities = frozenset({ProviderFeature.PLAYLISTS})

    async def get_playlists(self) -> list[Any]:
        return []


class PlaylistsBothStub(LibraryStub):
    """Declares PLAYLISTS and implements both get_playlists and get_playlist."""

    capabilities = frozenset({ProviderFeature.PLAYLISTS})

    async def get_playlists(self) -> list[Any]:
        return []

    async def get_playlist(self, playlist_id: str) -> Any:
        return None


class StarredMissingMethodStub(LibraryStub):
    """Declares STARRED but defines only get_starred; star/unstar are missing."""

    capabilities = frozenset({ProviderFeature.STARRED})

    async def get_starred(self) -> list[Track]:
        return []


class StarredStub(LibraryStub):
    """Declares STARRED and defines all three mapped methods."""

    capabilities = frozenset({ProviderFeature.STARRED})

    async def get_starred(self) -> list[Track]:
        return []

    async def star(self, track_id: str) -> None:
        return None

    async def unstar(self, track_id: str) -> None:
        return None


def test_check_capability_methods_playlists_missing_get_playlist_fails() -> None:
    """Declared PLAYLISTS with get_playlist missing fails the check."""
    with pytest.raises(AssertionError, match="get_playlist"):
        check_capability_methods(PlaylistsOnlyGetPlaylistsStub)


def test_check_capability_methods_playlists_both_passes() -> None:
    """Declared PLAYLISTS with both methods passes the check."""
    check_capability_methods(PlaylistsBothStub)


def test_check_capability_methods_starred_missing_method_fails() -> None:
    """Declared STARRED with star/unstar missing fails the check."""
    with pytest.raises(AssertionError, match="only the MusicProvider base defines"):
        check_capability_methods(StarredMissingMethodStub)


def test_check_capability_methods_starred_all_passes() -> None:
    """Declared STARRED with all three mapped methods passes the check."""
    check_capability_methods(StarredStub)


def test_check_capability_methods_ratings_still_fails() -> None:
    """Declaring RATINGS without overriding its mapped methods fails."""
    with pytest.raises(AssertionError, match="only the MusicProvider base defines"):
        check_capability_methods(RatedStub)


class LyricsDeclaredStub(LibraryStub):
    """Declares LYRICS and implements get_lyrics on its own class."""

    capabilities = frozenset({ProviderFeature.LYRICS})

    async def get_lyrics(self, track_id: str) -> Lyrics | None:
        return Lyrics(synced=False, lines=[])


class LyricsInheritedStub(LibraryStub):
    """Declares LYRICS but relies on the MusicProvider.get_lyrics default."""

    capabilities = frozenset({ProviderFeature.LYRICS})


def test_check_capability_methods_lyrics_defined_passes() -> None:
    """Declared LYRICS with get_lyrics defined on the class passes."""
    check_capability_methods(LyricsDeclaredStub)


def test_check_capability_methods_lyrics_abc_default_fails() -> None:
    """Declared LYRICS with only the base default fails the check."""
    with pytest.raises(AssertionError, match="only the MusicProvider base defines"):
        check_capability_methods(LyricsInheritedStub)


def test_get_lyrics_default_returns_none() -> None:
    """The MusicProvider.get_lyrics default returns None and is acceptable."""
    p = LibraryStub()
    assert asyncio.run(MusicProvider.get_lyrics(p, _T)) is None
