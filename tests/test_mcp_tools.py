"""Unit tests for the service-layer-backed MCP tool handlers (no live SDK client)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from subshim import __version__
from subshim.core.models import Album, Artist, Track
from subshim.core.provider import SearchResult
from subshim.mcp import tools
from subshim.services.diagnose_service import (
    DiagnoseResult,
    DiagnoseTrackResult,
    SelfCheckResult,
    TrackCheck,
)
from subshim.services.library_index import IndexAddEntry, IndexAddResult
from subshim.services.status_service import (
    IndexSummary,
    ProviderSummary,
    StatusPayload,
    TrashSummary,
)


class FakeServices:
    """Fake Service layer recording calls and returning canned payloads."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.error: Exception | None = None
        self.status_payload = StatusPayload(
            index=IndexSummary(
                path="/data/library-index.db",
                exists=True,
                user_version=1,
                expected_version=1,
                total=2,
                downloads=1,
                persisted=1,
                last_scan_id=7,
            ),
            trash=TrashSummary(roots={"downloads": 1, "persisted": 0}, total=1),
            providers=[
                ProviderSummary(
                    name="local",
                    id="local",
                    source="subshim#local",
                    declared_plugin_api=None,
                    status="loaded",
                    reason=None,
                    error=None,
                    capabilities=["search"],
                )
            ],
        )
        self.self_check_result = DiagnoseResult(
            checks=[SelfCheckResult("config", "pass", "config loaded")],
            all_pass=True,
        )
        self.track_result = DiagnoseTrackResult(
            track_id="mock:1",
            checks=[TrackCheck("fixture-db", "pass", None)],
            all_pass=True,
        )
        self.track = Track(
            id="mock:1",
            provider="mock",
            title="Song One",
            artist="Artist A",
            album="Album A",
        )
        self.album = Album(id="mock:a1", provider="mock", title="Album A")
        self.artist = Artist(id="mock:ar1", provider="mock", name="Artist A")
        self.search_result = SearchResult(
            tracks=[self.track], artists=[self.artist], albums=[self.album]
        )
        self.index_result = IndexAddResult(
            added=1,
            updated=0,
            failed=0,
            entries=[
                IndexAddEntry(
                    path="/data/downloads/song.flac",
                    root="downloads",
                    local_path="song.flac",
                    status="added",
                    file_size=4,
                    mtime_ns=123,
                    content_hash="abc",
                )
            ],
        )

    async def library_status(self, *, db_path: Path | None = None) -> StatusPayload:
        self.calls.append(("library_status", {"db_path": db_path}))
        if self.error is not None:
            raise self.error
        return self.status_payload

    def diagnose_self(self) -> DiagnoseResult:
        self.calls.append(("diagnose_self", {}))
        if self.error is not None:
            raise self.error
        return self.self_check_result

    def diagnose_track(
        self,
        track_id: str,
        *,
        db_path: Path | None = None,
        local_path: Path | None = None,
    ) -> DiagnoseTrackResult:
        self.calls.append(
            (
                "diagnose_track",
                {
                    "track_id": track_id,
                    "db_path": db_path,
                    "local_path": local_path,
                },
            )
        )
        if self.error is not None:
            raise self.error
        return self.track_result

    async def search(self, query: str, *, limit: int) -> list[Track]:
        self.calls.append(("search", {"query": query, "limit": limit}))
        if self.error is not None:
            raise self.error
        return [self.track]

    async def search_all(self, query: str, *, limit: int) -> SearchResult:
        self.calls.append(("search_all", {"query": query, "limit": limit}))
        if self.error is not None:
            raise self.error
        return self.search_result

    async def add_to_index(
        self,
        paths: list[str],
        *,
        db_path: Path | None = None,
        root: str | None = None,
        provider: str | None = None,
        external_id: str | None = None,
    ) -> IndexAddResult:
        self.calls.append(
            (
                "add_to_index",
                {
                    "paths": paths,
                    "db_path": db_path,
                    "root": root,
                    "provider": provider,
                    "external_id": external_id,
                },
            )
        )
        if self.error is not None:
            raise self.error
        return self.index_result


@pytest.mark.asyncio
async def test_library_status_mirrors_status_service() -> None:
    services = FakeServices()
    result = await tools.library_status(services, db_path="index.db")

    assert result["ok"] is True
    assert result["version"] == __version__
    assert result["index"]["total"] == 2
    assert result["index"]["last_scan_id"] == 7
    assert result["trash"] == {"roots": {"downloads": 1, "persisted": 0}, "total": 1}
    assert result["providers"][0]["name"] == "local"
    assert result["providers"][0]["capabilities"] == ["search"]
    assert services.calls[0] == ("library_status", {"db_path": Path("index.db")})
    json.dumps(result)


@pytest.mark.asyncio
async def test_library_status_service_error_is_structured() -> None:
    services = FakeServices()
    services.error = RuntimeError("config not loaded")

    result = await tools.library_status(services)

    assert result == {"ok": False, "error": "config not loaded"}


@pytest.mark.asyncio
async def test_diagnose_self_returns_checks() -> None:
    services = FakeServices()
    result = await tools.diagnose(services)

    assert result["ok"] is True
    assert result["mode"] == "self"
    assert result["all_pass"] is True
    assert result["checks"] == [
        {"name": "config", "status": "pass", "detail": "config loaded"}
    ]
    assert services.calls == [("diagnose_self", {})]


@pytest.mark.asyncio
async def test_diagnose_track_passes_paths() -> None:
    services = FakeServices()
    result = await tools.diagnose(
        services,
        track_id="mock:1",
        db_path="library.db",
        local_path="song.flac",
    )

    assert result["ok"] is True
    assert result["mode"] == "track"
    assert result["track_id"] == "mock:1"
    assert result["all_pass"] is True
    assert result["checks"] == [
        {"name": "fixture-db", "status": "pass", "reason": None}
    ]
    assert services.calls[0] == (
        "diagnose_track",
        {
            "track_id": "mock:1",
            "db_path": Path("library.db"),
            "local_path": Path("song.flac"),
        },
    )


@pytest.mark.asyncio
async def test_diagnose_service_errors_are_structured() -> None:
    services = FakeServices()
    services.error = RuntimeError("boom")

    self_result = await tools.diagnose(services)
    track_result = await tools.diagnose(services, track_id="mock:1")

    assert self_result == {"ok": False, "error": "boom", "mode": "self"}
    assert track_result == {
        "ok": False,
        "error": "boom",
        "mode": "track",
        "track_id": "mock:1",
    }


@pytest.mark.asyncio
async def test_search_tracks_uses_library_service_search() -> None:
    services = FakeServices()
    result = await tools.search(services, query="  song one  ", limit=5)

    assert result["ok"] is True
    assert result["type"] == "tracks"
    assert result["query"] == "song one"
    assert result["count"] == 1
    assert result["tracks"][0]["id"] == "mock:1"
    assert services.calls == [("search", {"query": "song one", "limit": 5})]
    json.dumps(result)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("requested", "canonical"),
    [
        ("song", "tracks"),
        ("songs", "tracks"),
        ("track", "tracks"),
        ("album", "albums"),
        ("albums", "albums"),
        ("artist", "artists"),
        ("artists", "artists"),
        ("all", "all"),
    ],
)
async def test_search_type_aliases(requested: str, canonical: str) -> None:
    services = FakeServices()
    result = await tools.search(services, query="song", type=requested)

    assert result["ok"] is True
    assert result["type"] == canonical
    if canonical == "tracks":
        assert services.calls == [("search", {"query": "song", "limit": 20})]
    else:
        assert services.calls == [("search_all", {"query": "song", "limit": 20})]
        if canonical in ("all", "albums"):
            assert result["albums"][0]["id"] == "mock:a1"
        if canonical in ("all", "artists"):
            assert result["artists"][0]["id"] == "mock:ar1"
        if canonical == "all":
            assert result["tracks"][0]["id"] == "mock:1"
            assert result["count"] == 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"query": ""}, "query must not be empty"),
        ({"query": "  "}, "query must not be empty"),
        ({"query": "x", "limit": 0}, "limit must be between 1 and 100"),
        ({"query": "x", "limit": 101}, "limit must be between 1 and 100"),
        ({"query": "x", "type": "bad"}, "type must be one of"),
    ],
)
async def test_search_validates_inputs(kwargs: dict[str, Any], message: str) -> None:
    services = FakeServices()
    result = await tools.search(services, **kwargs)

    assert result["ok"] is False
    assert message in result["error"]
    assert services.calls == []


@pytest.mark.asyncio
async def test_search_errors_are_structured() -> None:
    services = FakeServices()
    services.error = RuntimeError("All search providers failed: local")

    tracks_result = await tools.search(services, query="x")
    albums_result = await tools.search(services, query="x", type="album")

    assert tracks_result["ok"] is False
    assert "All search providers failed" in tracks_result["error"]
    assert tracks_result["type"] == "tracks"
    assert albums_result["ok"] is False
    assert albums_result["type"] == "albums"


@pytest.mark.asyncio
async def test_add_to_index_accepts_string_or_list() -> None:
    services = FakeServices()
    result = await tools.add_to_index(
        services,
        paths="/data/downloads/song.flac",
        root="downloads",
        provider="yandex",
        external_id="ext-1",
        db_path="library-index.db",
    )

    assert result["ok"] is True
    assert result["error"] is None
    assert result["added"] == 1
    assert result["updated"] == 0
    assert result["failed"] == 0
    assert result["entries"][0]["status"] == "added"
    assert result["entries"][0]["content_hash"] == "abc"
    assert services.calls[0] == (
        "add_to_index",
        {
            "paths": ["/data/downloads/song.flac"],
            "db_path": Path("library-index.db"),
            "root": "downloads",
            "provider": "yandex",
            "external_id": "ext-1",
        },
    )

    await tools.add_to_index(services, paths=["a.flac", "b.flac"])
    assert services.calls[1][1]["paths"] == ["a.flac", "b.flac"]


@pytest.mark.asyncio
async def test_add_to_index_partial_failure_sets_error() -> None:
    services = FakeServices()
    services.index_result = IndexAddResult(
        added=0,
        updated=0,
        failed=1,
        entries=[
            IndexAddEntry(
                path="/outside/x.flac",
                root=None,
                local_path=None,
                status="error",
                error="path is outside the configured library roots",
            )
        ],
    )

    result = await tools.add_to_index(services, paths=["/outside/x.flac"])

    assert result["ok"] is False
    assert result["error"] == "1 path(s) failed"
    assert result["failed"] == 1
    assert result["entries"][0]["error"] == (
        "path is outside the configured library roots"
    )


@pytest.mark.asyncio
async def test_add_to_index_empty_paths_and_service_error() -> None:
    services = FakeServices()
    empty = await tools.add_to_index(services, paths=[])
    assert empty["ok"] is False
    assert "paths must not be empty" in empty["error"]
    assert services.calls == []

    services.error = ValueError("root must be 'downloads' or 'persisted'")
    failed = await tools.add_to_index(services, paths=["x.flac"])
    assert failed["ok"] is False
    assert "root must be" in failed["error"]
    assert failed["added"] == 0
    assert failed["entries"] == []
