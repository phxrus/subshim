"""MCP server adapter for Subshim (requires the optional ``mcp`` extra).

Imports the MCP Python SDK lazily so the base install and ``subshim --help``
never require it. Supports both SDK generations: mcp 2.x renamed ``FastMCP`` to
``mcp.server.mcpserver.MCPServer``; mcp 1.x keeps
``mcp.server.fastmcp.FastMCP``. Both expose the same decorator and listing
surface used here.
"""

from __future__ import annotations

import importlib
import sys
import time
from pathlib import Path
from typing import Any

from subshim import __version__, build_commit
from subshim.core.config import get_settings
from subshim.logging_setup import log_startup_banner
from subshim.mcp import tools as tool_handlers
from subshim.mcp.runtime import LiveServices
from subshim.mcp.tools import SubshimServices


def _mcp_server_class() -> Any:
    """Return MCPServer (mcp 2.x) or FastMCP (mcp 1.x)."""
    module: Any
    try:
        module = importlib.import_module("mcp.server.mcpserver")
    except ImportError:
        fallback: Any = importlib.import_module("mcp.server.fastmcp")
        return fallback.FastMCP
    return module.MCPServer


def _configure_stdio_logging(config_path: Path | None) -> None:
    """Route structured logs to stderr because stdout carries MCP JSON-RPC."""
    from subshim.core.config import LoggingConfig, get_settings, load_config
    from subshim.logging_setup import configure_logging

    try:
        load_config(config_path, allow_missing=True)
        logging_config = get_settings().logging
    except Exception:  # noqa: BLE001 - invalid config is reported by the tools
        logging_config = LoggingConfig()
    configure_logging(logging_config, stream=sys.stderr)


def create_server(services: SubshimServices | None = None) -> Any:
    """Build an MCP server with the four Subshim tools registered."""
    resolved_services: SubshimServices = (
        services if services is not None else LiveServices()
    )
    server_cls = _mcp_server_class()
    try:
        server = server_cls("subshim", log_level=None)
    except (TypeError, ValueError):
        # mcp 1.x validates log_level as a non-None Literal.
        server = server_cls("subshim")

    async def library_status_tool(db_path: str | None = None) -> dict[str, Any]:
        return await tool_handlers.library_status(resolved_services, db_path=db_path)

    async def diagnose_tool(
        track_id: str | None = None,
        db_path: str | None = None,
        local_path: str | None = None,
    ) -> dict[str, Any]:
        return await tool_handlers.diagnose(
            resolved_services,
            track_id=track_id,
            db_path=db_path,
            local_path=local_path,
        )

    async def search_tool(
        query: str,
        limit: int = 20,
        type: str = "tracks",
    ) -> dict[str, Any]:
        return await tool_handlers.search(
            resolved_services, query=query, limit=limit, type=type
        )

    async def add_to_index_tool(
        paths: list[str] | str,
        root: str | None = None,
        provider: str | None = None,
        external_id: str | None = None,
        db_path: str | None = None,
    ) -> dict[str, Any]:
        return await tool_handlers.add_to_index(
            resolved_services,
            paths=paths,
            root=root,
            provider=provider,
            external_id=external_id,
            db_path=db_path,
        )

    server.tool(
        name="library_status",
        description=(
            "Read-only library status: library index counts and schema "
            "version per root (downloads/persisted), trash counts per root, "
            "and each provider candidate's status and declared capabilities."
        ),
    )(library_status_tool)
    server.tool(
        name="diagnose",
        description=(
            "Run diagnostics: without track_id the self-check (config, "
            "testkit, conformance command, provider entry points); with "
            "track_id ordered per-track checks against db_path and local_path."
        ),
    )(diagnose_tool)
    server.tool(
        name="search",
        description=(
            "Search the library through the Service layer. type defaults to "
            "'tracks' (LibraryService.search); 'albums', 'artists' and 'all' "
            "use LibraryService.search_all. limit is 1-100."
        ),
    )(search_tool)
    server.tool(
        name="add_to_index",
        description=(
            "Add one or more local files under the configured downloads or "
            "persisted root to the local library index. Records size, mtime "
            "and sha256 in library-index.db; never moves, copies or tags files."
        ),
    )(add_to_index_tool)

    return server


def serve_stdio(config_path: Path | None = None) -> None:
    """Run the MCP server over stdio with the given Subshim config."""
    _configure_stdio_logging(config_path)
    settings = get_settings()
    started = time.perf_counter()
    config_path_str = str(config_path or "(none)")
    listen = f"{settings.server.host}:{settings.server.port}"
    log_startup_banner(
        version=__version__,
        commit=build_commit(),
        config_path=config_path_str,
        level=settings.logging.level,
        log_format=settings.logging.format,
        listen=listen,
        providers=[],
        enrichers=[],
        ready_seconds=time.perf_counter() - started,
    )
    server = create_server(LiveServices(config_path=config_path))
    server.run(transport="stdio")
