"""Tests for subshim-plugin-testkit itself.

Uses stub providers (not real ones) to verify each conformance check:
a conforming stub passes; a stub missing a declared method fails with a
message naming the capability; a stub with a manifest carrying capabilities
fails; a stub whose get_track is not idempotent fails.
"""

from __future__ import annotations

import asyncio
import json
import pathlib
from collections.abc import AsyncIterator
from typing import Any

import pytest
from pydantic import BaseModel

from subshim.core.models import StreamHandle, Track
from subshim.core.provider import MusicProvider, ProviderFeature
from subshim.testkit.plugin import (
    check_capabilities,
    check_cover_art,
    check_get_track_idempotent,
    check_manifest,
    check_search,
    check_stream,
)


class ConformingStub(MusicProvider):
    """A stub provider that satisfies every conformance check."""

    id = "test-conforming"
    name = "Test Conforming"
    capabilities: frozenset[ProviderFeature] = frozenset(
        {ProviderFeature.SEARCH, ProviderFeature.GET_TRACK, ProviderFeature.COVER_ART}
    )

    def __init__(self, config: dict[str, Any]) -> None:
        self._config = config

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return [
            Track(
                id="test:1",
                provider="test-conforming",
                title="Track One",
                artist="Test Artist",
            )
        ]

    async def get_track(self, track_id: str) -> Track | None:
        return Track(
            id="test:" + track_id,
            provider="test-conforming",
            title="Track " + track_id,
            artist="Test Artist",
        )

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        async def _aiter() -> AsyncIterator[bytes]:
            yield b"audio-bytes"

        return StreamHandle(_aiter(), "audio/mpeg")

    async def get_cover(self, cover_id: str) -> bytes:
        return b"cover-bytes"


class MissingMethodStub(MusicProvider):
    """Declares SEARCH but does not implement search."""

    id = "test-missing-method"
    name = "Test Missing Method"
    capabilities: frozenset[ProviderFeature] = frozenset({ProviderFeature.SEARCH})

    def __init__(self, config: dict[str, Any]) -> None:
        self._config = config

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        async def _aiter() -> AsyncIterator[bytes]:
            yield b"x"

        return StreamHandle(_aiter(), "audio/mpeg")

    async def get_cover(self, cover_id: str) -> bytes:
        return b""


class NonIdempotentStub(MusicProvider):
    """get_track returns a different object on every call."""

    id = "test-nonidempotent"
    name = "Test NonIdempotent"
    capabilities: frozenset[ProviderFeature] = frozenset({ProviderFeature.GET_TRACK})

    _counter: int = 0

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        type(self)._counter += 1
        return Track(
            id="test:" + str(type(self)._counter),
            provider="test-nonidempotent",
            title="T",
            artist="A",
        )

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(self, track_id: str, *, quality: Any = None) -> StreamHandle:
        async def _aiter() -> AsyncIterator[bytes]:
            yield b"x"

        return StreamHandle(_aiter(), "audio/mpeg")

    async def get_cover(self, cover_id: str) -> bytes:
        return b""


def test_conforming_stub_passes_all_checks() -> None:
    """A conforming stub passes every check without raising."""
    check_capabilities(ConformingStub)
    check_search(ConformingStub)
    check_get_track_idempotent(ConformingStub)
    check_stream(ConformingStub)
    check_cover_art(ConformingStub)
    check_manifest(ConformingStub)


def test_missing_declared_method_fails_names_capability() -> None:
    """check_capabilities fails and names the missing capability."""
    with pytest.raises(AssertionError, match="search"):
        check_capabilities(MissingMethodStub)  # type: ignore[type-abstract]


def test_get_track_not_idempotent_fails() -> None:
    """check_get_track_idempotent fails for a non-idempotent provider."""
    with pytest.raises(AssertionError, match="not idempotent"):
        check_get_track_idempotent(NonIdempotentStub)


def test_manifest_with_capabilities_fails(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """check_manifest fails when manifest.json carries a capabilities key."""
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "id": "test",
                "name": "Test",
                "version": "1.0",
                "capabilities": {"search": True},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("subshim.testkit.plugin._manifest_path", lambda cls: manifest)

    with pytest.raises(AssertionError, match="capabilities"):
        check_manifest(ConformingStub)


def test_manifest_without_capabilities_passes(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """check_manifest passes when manifest.json has no capabilities key."""
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {"id": "test", "name": "Test", "version": "1.0", "requirements": []}
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("subshim.testkit.plugin._manifest_path", lambda cls: manifest)

    check_manifest(ConformingStub)  # should not raise


def test_search_returns_list_of_tracks_with_required_fields() -> None:
    """check_search validates that search returns list[Track] with id and provider."""
    check_search(ConformingStub)


def test_stream_returns_async_iterator() -> None:
    """check_stream validates that open_stream returns an async iterator."""
    check_stream(ConformingStub)


def test_cover_art_returns_bytes_or_none() -> None:
    """check_cover_art validates that get_cover returns bytes | None."""
    check_cover_art(ConformingStub)
