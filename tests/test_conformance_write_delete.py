"""Proof that the WRITE and DELETE conformance checks bite (ADR-0014)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any, ClassVar

import pytest

from subshim.core.models import StreamHandle, Track
from subshim.core.provider import MusicProvider, ProviderFeature, UnsupportedOperation
from subshim.testkit.plugin import check_delete, check_write

_T = "Artist/Album/01 Track.mp3"


class LibraryStub(MusicProvider):
    """Provider over an in-memory library: writes and deletes stick."""

    id = "test-library"
    name = "Test Library"
    capabilities: ClassVar[frozenset[ProviderFeature]] = frozenset(
        {ProviderFeature.WRITE, ProviderFeature.DELETE}
    )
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


def _delete(stub: type[LibraryStub]) -> LibraryStub:
    p = stub()
    check_delete(stub, instance=p, track_id=_T, list_tracks=p.list_tracks)
    return p


def test_good_fixture_passes_both_checks() -> None:
    p = LibraryStub()
    check_write(LibraryStub, instance=p, track_id=_T, data=b"new-bytes")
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


def test_abc_defaults_raise_unsupported_operation() -> None:
    """A provider that declares nothing keeps working: defaults only raise."""
    p = LibraryStub()
    with pytest.raises(UnsupportedOperation):
        asyncio.run(MusicProvider.write_track(p, _T, b"x"))
    with pytest.raises(UnsupportedOperation):
        asyncio.run(MusicProvider.delete_track(p, _T))
