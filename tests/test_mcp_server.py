"""Tests for the MCP server adapter, registration and live Service wiring."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock

import pytest
import structlog

from subshim.core.models import Track
from subshim.core.provider import SearchResult
from subshim.mcp import runtime as runtime_module
from subshim.mcp import server as server_module
from subshim.mcp.runtime import LiveServices
from subshim.services.diagnose_service import DiagnoseResult, DiagnoseTrackResult
from subshim.services.library_index import IndexAddEntry, IndexAddResult
from subshim.services.status_service import (
    IndexSummary,
    ProviderSummary,
    StatusPayload,
    TrashSummary,
)

if TYPE_CHECKING:
    from subshim.core.config import Settings


class FakeServices:
    """Minimal fake Service layer for server registration and tool calls."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.status_payload = StatusPayload(
            index=IndexSummary(
                path="library-index.db",
                exists=False,
                user_version=None,
                expected_version=1,
                total=0,
                downloads=0,
                persisted=0,
                last_scan_id=None,
            ),
            trash=TrashSummary(roots={}, total=0),
            providers=[
                ProviderSummary(
                    name="local",
                    id="local",
                    source="subshim#local",
                    declared_plugin_api=None,
                    status="loaded",
                    reason=None,
                    error=None,
                    capabilities=[],
                )
            ],
        )
        self.self_check = DiagnoseResult(checks=[], all_pass=True)
        self.track_result = DiagnoseTrackResult(
            track_id="mock:1", checks=[], all_pass=True
        )
        self.track = Track(id="mock:1", provider="mock", title="Song", artist="Artist")
        self.index_result = IndexAddResult(
            added=1,
            updated=0,
            failed=0,
            entries=[
                IndexAddEntry(
                    path="/data/downloads/a.flac",
                    root="downloads",
                    local_path="a.flac",
                    status="added",
                    file_size=1,
                    mtime_ns=1,
                    content_hash="h",
                )
            ],
        )

    async def library_status(self, *, db_path: Path | None = None) -> StatusPayload:
        self.calls.append(("library_status", {"db_path": db_path}))
        return self.status_payload

    def diagnose_self(self) -> DiagnoseResult:
        self.calls.append(("diagnose_self", {}))
        return self.self_check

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
        return self.track_result

    async def search(self, query: str, *, limit: int) -> list[Track]:
        self.calls.append(("search", {"query": query, "limit": limit}))
        return [self.track]

    async def search_all(self, query: str, *, limit: int) -> SearchResult:
        self.calls.append(("search_all", {"query": query, "limit": limit}))
        return SearchResult(tracks=[self.track])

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
        return self.index_result


def _input_schema(tool: Any) -> dict[str, Any]:
    schema = getattr(tool, "input_schema", None)
    if schema is None:
        schema = getattr(tool, "inputSchema", None)
    assert isinstance(schema, dict)
    return cast(dict[str, Any], schema)


def _payload(result: Any) -> dict[str, Any]:
    structured = getattr(result, "structured_content", None)
    if isinstance(structured, dict):
        return cast(dict[str, Any], structured)
    if isinstance(result, tuple):
        result = result[0]
    content = getattr(result, "content", result)
    block = content[0] if isinstance(content, list) else content
    text = getattr(block, "text", None)
    if text is None and isinstance(block, tuple):
        text = getattr(block[0], "text", None)
    assert isinstance(text, str)
    return cast(dict[str, Any], json.loads(text))


@pytest.mark.asyncio
async def test_create_server_registers_exact_tools_and_schemas() -> None:
    server = server_module.create_server(FakeServices())

    tools = await server.list_tools()
    by_name = {tool.name: tool for tool in tools}
    assert set(by_name) == {
        "library_status",
        "diagnose",
        "search",
        "add_to_index",
    }
    assert sorted(_input_schema(by_name["library_status"])["properties"]) == ["db_path"]
    assert sorted(_input_schema(by_name["diagnose"])["properties"]) == [
        "db_path",
        "local_path",
        "track_id",
    ]
    assert sorted(_input_schema(by_name["search"])["properties"]) == [
        "limit",
        "query",
        "type",
    ]
    assert sorted(_input_schema(by_name["add_to_index"])["properties"]) == [
        "db_path",
        "external_id",
        "paths",
        "provider",
        "root",
    ]
    assert _input_schema(by_name["search"])["required"] == ["query"]
    assert _input_schema(by_name["add_to_index"])["required"] == ["paths"]
    assert by_name["search"].description is not None
    assert "LibraryService.search" in by_name["search"].description


@pytest.mark.asyncio
async def test_create_server_defaults_to_live_services() -> None:
    server = server_module.create_server()

    tools = await server.list_tools()
    assert {tool.name for tool in tools} == {
        "library_status",
        "diagnose",
        "search",
        "add_to_index",
    }


@pytest.mark.asyncio
async def test_registered_tools_call_fake_services() -> None:
    services = FakeServices()
    server = server_module.create_server(services)

    status = _payload(await server.call_tool("library_status", {"db_path": "index.db"}))
    assert status["ok"] is True
    assert services.calls[0] == (
        "library_status",
        {"db_path": Path("index.db")},
    )

    self_diag = _payload(await server.call_tool("diagnose", {}))
    assert self_diag["mode"] == "self"
    track_diag = _payload(await server.call_tool("diagnose", {"track_id": "mock:1"}))
    assert track_diag["mode"] == "track"

    search = _payload(await server.call_tool("search", {"query": "song", "limit": 3}))
    assert search["ok"] is True
    assert search["tracks"][0]["id"] == "mock:1"

    add = _payload(
        await server.call_tool(
            "add_to_index",
            {"paths": ["/data/downloads/a.flac"], "root": "downloads"},
        )
    )
    assert add["ok"] is True
    assert add["added"] == 1


def test_mcp_server_class_falls_back_to_mcp1_fastmcp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeFastMCP:
        pass

    def fake_import(name: str) -> Any:
        if name == "mcp.server.mcpserver":
            raise ModuleNotFoundError("No module named 'mcp.server.mcpserver'")
        if name == "mcp.server.fastmcp":
            return MagicMock(FastMCP=FakeFastMCP)
        raise AssertionError(name)

    monkeypatch.setattr("importlib.import_module", fake_import)

    assert server_module._mcp_server_class() is FakeFastMCP


def test_create_server_retries_without_log_level_for_mcp1(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[dict[str, Any]] = []

    class FakeServer:
        def __init__(self, name: str, **kwargs: Any) -> None:
            if "log_level" in kwargs:
                raise ValueError("log_level cannot be None in mcp 1.x")
            created.append({"name": name, "kwargs": kwargs})

        def tool(self, **kwargs: Any) -> Any:
            def decorator(fn: Any) -> Any:
                return fn

            return decorator

    monkeypatch.setattr(server_module, "_mcp_server_class", lambda: FakeServer)

    server = server_module.create_server(FakeServices())

    assert isinstance(server, FakeServer)
    assert created == [{"name": "subshim", "kwargs": {}}]


def test_configure_stdio_logging_writes_to_stderr_and_falls_back(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import subshim.core.config as config_module

    old_settings = config_module.settings
    valid = tmp_path / "config.yaml"
    valid.write_text(
        "upstreams:\n"
        "  - name: local\n"
        "    type: local\n"
        "    url: /music\n"
        "clients:\n"
        "  - username: u\n"
        "    password: p\n",
        encoding="utf-8",
    )
    invalid = tmp_path / "invalid.yaml"
    invalid.write_text(
        "upstreams:\n"
        "  - name: local\n"
        "    type: local\n"
        "    url: /music\n"
        "clients:\n"
        "  - username: u\n"
        "    password: p\n"
        "logging:\n"
        "  level: nope\n",
        encoding="utf-8",
    )
    try:
        server_module._configure_stdio_logging(valid)
        structlog.get_logger("subshim.tests").info("stdio_event")
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "stdio_event" in captured.err

        server_module._configure_stdio_logging(invalid)
        structlog.get_logger("subshim.tests").info("fallback_event")
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "fallback_event" in captured.err
    finally:
        config_module.settings = old_settings


def test_serve_stdio_configures_logging_and_runs_stdio(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[Any] = []

    class FakeServer:
        def run(self, *, transport: str) -> None:
            events.append(("run", transport))

    def fake_create(services: Any) -> Any:
        events.append(("create", services, services._config_path))
        return FakeServer()

    monkeypatch.setattr(
        server_module,
        "_configure_stdio_logging",
        lambda path: events.append(("logging", path)),
    )
    monkeypatch.setattr(server_module, "create_server", fake_create)

    server_module.serve_stdio(config_path=Path("config.yaml"))

    assert events[0] == ("logging", Path("config.yaml"))
    assert events[1][0] == "create"
    assert events[1][2] == Path("config.yaml")
    assert events[2] == ("run", "stdio")


@pytest.mark.asyncio
async def test_live_services_wires_config_and_services(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_settings = SimpleNamespace(storage=SimpleNamespace(sqlite_path="library.db"))
    load_paths: list[Any] = []

    def fake_load_config(config_path: Path | None) -> Settings:
        load_paths.append(config_path)
        return cast("Settings", fake_settings)

    async def fake_status(
        *, db_path: Path | None = None, settings: Any = None
    ) -> StatusPayload:
        assert settings is fake_settings
        return StatusPayload(
            index=IndexSummary(
                path="library-index.db",
                exists=False,
                user_version=None,
                expected_version=1,
                total=0,
                downloads=0,
                persisted=0,
                last_scan_id=None,
            ),
            trash=TrashSummary(roots={}, total=0),
            providers=[],
        )

    def fake_self_check(config_path: Path | None = None) -> DiagnoseResult:
        load_paths.append(("self_check", config_path))
        return DiagnoseResult(checks=[], all_pass=True)

    def fake_track_checks(
        track_id: str,
        *,
        db_path: Path | None = None,
        local_path: Path | None = None,
    ) -> DiagnoseTrackResult:
        load_paths.append(("track", track_id, db_path, local_path))
        return DiagnoseTrackResult(track_id=track_id, checks=[], all_pass=True)

    async def fake_add(
        paths: list[str],
        *,
        settings: Any,
        db_path: Path | None = None,
        root: str | None = None,
        provider: str | None = None,
        external_id: str | None = None,
    ) -> IndexAddResult:
        load_paths.append(
            ("add", paths, settings, db_path, root, provider, external_id)
        )
        return IndexAddResult(added=0, updated=0, failed=0, entries=[])

    monkeypatch.setattr(runtime_module, "load_config", fake_load_config)
    monkeypatch.setattr("subshim.services.status_service.status", fake_status)
    monkeypatch.setattr("subshim.services.diagnose_service.self_check", fake_self_check)
    monkeypatch.setattr(
        "subshim.services.diagnose_service.track_checks", fake_track_checks
    )
    monkeypatch.setattr("subshim.services.library_index.add_paths_to_index", fake_add)
    live = LiveServices(config_path=Path("/etc/subshim/config.yaml"))

    status = await live.library_status(db_path=Path("index.db"))
    assert status.index.total == 0
    assert load_paths[0] == Path("/etc/subshim/config.yaml")

    self_result = live.diagnose_self()
    assert self_result.all_pass is True
    track_result = live.diagnose_track(
        "mock:1", db_path=Path("db"), local_path=Path("a")
    )
    assert track_result.track_id == "mock:1"
    add_result = await live.add_to_index(
        ["/data/downloads/a.flac"],
        db_path=Path("index.db"),
        root="downloads",
        provider="local",
        external_id="ext-1",
    )
    assert add_result.added == 0
    assert ("self_check", Path("/etc/subshim/config.yaml")) in load_paths
    assert (
        "track",
        "mock:1",
        Path("db"),
        Path("a"),
    ) in load_paths
    assert (
        "add",
        ["/data/downloads/a.flac"],
        fake_settings,
        Path("index.db"),
        "downloads",
        "local",
        "ext-1",
    ) in load_paths


@pytest.mark.asyncio
async def test_live_services_search_builds_and_closes_library_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[Any] = []
    closed: list[bool] = []
    track = Track(id="mock:1", provider="mock", title="Song", artist="Artist")

    class FakeProviderRegistry:
        def __init__(self) -> None:
            created.append(self)

        async def close_all(self) -> None:
            closed.append(True)

    class FakeCandidateRegistry:
        async def load_discovered(self, registry: Any, settings: Any) -> None:
            created.append((registry, settings))

    class FakeLibraryService:
        def __init__(self, *, provider_registry: Any, storage: Any) -> None:
            created.append((provider_registry, storage))

        async def search(self, query: str, *, limit: int) -> list[Track]:
            created.append(("search", query, limit))
            return [track]

        async def search_all(
            self,
            query: str,
            *,
            limit: int,
            artist_count: int = 10,
            album_count: int = 10,
        ) -> SearchResult:
            created.append(("search_all", query, limit, artist_count, album_count))
            return SearchResult(tracks=[track])

    class FakeStorage:
        def __init__(self, db_path: str) -> None:
            created.append(("storage", db_path))

    settings = MagicMock()
    settings.storage = MagicMock(sqlite_path="library.db")
    monkeypatch.setattr(runtime_module, "load_config", lambda path: settings)
    monkeypatch.setattr(runtime_module, "ProviderRegistry", FakeProviderRegistry)
    monkeypatch.setattr(
        runtime_module, "ProviderCandidateRegistry", FakeCandidateRegistry
    )
    monkeypatch.setattr(runtime_module, "SQLiteTrackIndex", FakeStorage)
    monkeypatch.setattr(runtime_module, "LibraryService", FakeLibraryService)

    live = LiveServices()

    tracks = await live.search("song", limit=2)
    result = await live.search_all("song", limit=3)

    assert tracks == [track]
    assert result.tracks == [track]
    assert ("search", "song", 2) in created
    assert ("search_all", "song", 3, 3, 3) in created
    assert ("storage", "library.db") in created
    assert closed == [True, True]
