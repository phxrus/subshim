from __future__ import annotations

import asyncio
import importlib
import json
import os
import platform
import signal
import sys
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import TYPE_CHECKING, Annotated, Any, cast

import aiofiles
import typer
from rich.console import Console
from rich.table import Table

from subshim.cli.config import config_app
from subshim.core.circuit_breaker import CircuitOpenError, call_provider
from subshim.core.models import Quality
from subshim.core.provider import ProviderRegistry

if TYPE_CHECKING:
    from subshim.core.config import Settings
    from subshim.core.storage import TrackIndex
    from subshim.services.lyrics import LyricsFetcher
    from subshim.services.playlist_sync import PlaylistSyncJob, SyncResult

_RESULT_FIELDS = "provider external_id local_path candidate status error".split()

app = typer.Typer(
    name="subshim",
    help="Subshim - thin Subsonic proxy to external music sources",
    add_completion=False,
    invoke_without_command=True,
)
console = Console()

# B11 graceful shutdown: set once shutdown has begun. A second signal while
# shutting down exits immediately instead of waiting for the drain and
# teardown timeouts. Uvicorn installs its own signal handlers (it overrides
# these on Unix); this handler applies the same rule wherever uvicorn does
# not intercept the signal, and it is exercised directly by tests without
# sending real signals so it stays safe on Windows CI.
_shutting_down: bool = False


def _handle_shutdown_signal(signum: int, frame: FrameType | None) -> None:
    """Handle SIGTERM/SIGINT: first starts graceful shutdown, second exits now."""
    global _shutting_down

    if _shutting_down:
        # Second signal during shutdown: exit immediately, do not wait for
        # the drain/teardown timeouts.
        os._exit(0)
    _shutting_down = True


def _print_version() -> None:
    from subshim import __version__, build_commit

    console.print(f"Subshim {__version__} (commit {build_commit()})")


def _version_callback(value: bool) -> None:
    if value:
        _print_version()
        raise typer.Exit(code=0)


@app.callback()
def _subshim_main(
    version: Annotated[
        bool,
        typer.Option("--version", help="Show the version."),
    ] = False,
) -> None:
    _version_callback(version)


plugins_app = typer.Typer(
    name="plugins",
    help="Providers + Enrichers",
)
app.add_typer(plugins_app, name="plugins")

library_app = typer.Typer(
    name="library",
    help="Library index management",
)
app.add_typer(library_app, name="library")

backup_app = typer.Typer(name="backup", help="Library index backup")
library_app.add_typer(backup_app, name="backup")

trash_app = typer.Typer(
    name="trash",
    help="Library trash management",
)
library_app.add_typer(trash_app, name="trash")

playlists_app = typer.Typer(
    name="playlists",
    help="Playlist sync to local M3U8 files",
)
app.add_typer(playlists_app, name="playlists")

lyrics_app = typer.Typer(
    name="lyrics",
    help="Lyrics lookup and export",
)
app.add_typer(lyrics_app, name="lyrics")

mcp_app = typer.Typer(
    name="mcp",
    help="MCP server over stdio (requires the optional mcp extra)",
)
app.add_typer(mcp_app, name="mcp")
app.add_typer(config_app, name="config")


@app.command()
def serve(
    config: Annotated[
        Path,
        typer.Option(
            "--config",
            "-c",
            help=(
                "Path to the configuration file. If it does not exist, serve "
                "logs a warning and starts with defaults and environment "
                "variables"
            ),
        ),
    ] = Path("./config.yaml"),
    host: str | None = typer.Option(
        None,
    ),
    port: int | None = typer.Option(
        None, "--port", help="Port to bind (overrides config)"
    ),
) -> None:
    """Start the HTTP server."""

    if host:
        os.environ["SUBSHIM_SERVER__HOST"] = host
    if port:
        os.environ["SUBSHIM_SERVER__PORT"] = str(port)

    # A missing config is not logged as plain text: the startup banner emits a
    # structured startup_problem (see subshim/api/main.py lifespan) instead of
    # a stray stderr line, in both json and console modes.

    # Load config through the environment
    os.environ["SUBSHIM_CONFIG_FILE"] = str(config)

    import uvicorn

    from subshim.api.main import get_app
    from subshim.core.config import _windows_data_dir, get_settings, load_config
    from subshim.core.preflight import PreflightError, preflight_runtime_dirs
    from subshim.logging_setup import configure_logging

    load_config(config, allow_missing=True)
    settings = get_settings()
    configure_logging(settings.logging)

    signal.signal(signal.SIGINT, _handle_shutdown_signal)
    signal.signal(signal.SIGTERM, _handle_shutdown_signal)

    try:
        preflight_runtime_dirs(settings)
    except PreflightError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from None

    # Windows default data_dir: /data/library.db does not exist on Windows, so
    # config.py falls back to %LOCALAPPDATA%/Subshim. Warn once at startup so
    # operators know where the DB, covers, and downloads will live.
    if platform.system() == "Windows" and not settings.data_dir:
        win_path = _windows_data_dir(data_dir=None, env=os.environ, home=Path.home())
        print(
            f"WARNING: SUBSHIM_DATA_DIR is not set on Windows; "
            f"data_dir defaults to {win_path} instead of /data "
            f"(sqlite_path={settings.storage.sqlite_path}). "
            f"Set SUBSHIM_DATA_DIR to override.",
            file=sys.stderr,
        )

    uvicorn.run(
        get_app(config_path=config),
        host=settings.server.host,
        port=settings.server.port,
        log_config=None,  # logging via structlog
        access_log=False,  # per-request debug logs come from the app middleware
    )


@app.command()
def migrate_mappings(
    input: Annotated[
        Path,
        typer.Option(
            "--input",
            "-i",
            help="Path to .mappings.json",
        ),
    ],
    db: Annotated[
        Path,
        typer.Option(
            "--db",
            "-d",
            help="Path to the SQLite database",
        ),
    ] = Path("/data/library.db"),
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Only show what will be done",
        ),
    ] = False,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Overwrite existing records",
        ),
    ] = False,
    batch_size: Annotated[
        int,
        typer.Option(
            "--batch-size",
            help="Batch size",
        ),
    ] = 1000,
) -> None:
    """Migrate .mappings.json (octo-fiesta) to SQLite."""
    asyncio.run(_migrate_mappings(input, db, dry_run, force, batch_size))


async def _migrate_mappings(
    input_path: Path,
    db_path: Path,
    dry_run: bool,
    force: bool,
    batch_size: int,
) -> None:
    console.print(f"[blue]📖 Reading {input_path}...[/blue]")

    if not input_path.exists():
        console.print(f"[red]Error: File not found: {input_path}[/red]")
        sys.exit(1)

    async with aiofiles.open(input_path, encoding="utf-8") as f:
        data = json.loads(await f.read())

    if data.get("version") != 1:
        console.print(f"[red]Error: Unsupported version: {data.get('version')}[/red]")
        sys.exit(1)

    tracks = data.get("tracks", [])
    console.print(f"[green]✅ Version 1, {len(tracks)} tracks found[/green]")

    if dry_run:
        console.print("[yellow]🔍 Dry run — changes are not saved[/yellow]")
        return

    from subshim.storage.sqlite import SQLiteTrackIndex

    storage = SQLiteTrackIndex(str(db_path))
    await storage.initialize()

    console.print(f"[blue]🔗 Opening DB {db_path}...[/blue]")

    success = 0
    skipped = 0
    errors = 0

    for i, track_data in enumerate(tracks):
        try:
            from subshim.core.storage import TrackMapping

            mapping = TrackMapping(
                provider=track_data["provider"],
                external_id=track_data["externalId"],
                local_path=track_data["localPath"],
                content_hash=track_data.get("contentHash"),
                file_size=None,
                title=track_data["title"],
                artist=track_data["artist"],
                album=track_data.get("album"),
                album_artist=track_data.get("albumArtist"),
                album_id=track_data.get("albumId"),
                artist_id=track_data.get("artistId"),
                duration_seconds=track_data.get("durationSeconds"),
                track_number=track_data.get("trackNumber"),
                disc_number=track_data.get("discNumber"),
                year=track_data.get("year"),
                genre=track_data.get("genre"),
                artist_genres=json.dumps(track_data.get("artistGenres"))
                if track_data.get("artistGenres")
                else None,
                isrc=track_data.get("isrc"),
                explicit=track_data.get("explicit"),
                cover_url=track_data.get("coverUrl"),
                downloaded_quality=track_data.get("downloadedQuality", "unknown"),
                downloaded_at=track_data.get(
                    "downloadedAt",
                    datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                ),
            )

            # Check whether the record already exists
            existing = await storage.get(mapping.provider, mapping.external_id)
            if existing and not force:
                skipped += 1
                continue

            await storage.upsert(mapping)
            success += 1

            if (i + 1) % batch_size == 0:
                console.print(f"  Processed {i + 1}/{len(tracks)}...")

        except Exception as e:  # noqa: BLE001 - one bad track must not abort the whole migration
            console.print(
                f"[red]  Error in track {track_data.get('externalId')}: {e}[/red]"
            )
            errors += 1

    console.print("[green]✅ Migration complete:[/green]")
    console.print(f"  Success: {success}")
    console.print(f"  Skipped: {skipped}")
    console.print(f"  Errors: {errors}")

    await storage.close()


@app.command()
def version() -> None:
    """Show the version."""
    _print_version()


@mcp_app.command(name="serve")
def mcp_serve(
    config: Annotated[
        Path,
        typer.Option(
            "--config",
            "-c",
            help="Path to the configuration file",
        ),
    ] = Path("./config.yaml"),
) -> None:
    """Start the MCP server over stdio (requires the optional mcp extra)."""
    try:
        importlib.import_module("mcp")
        from subshim.mcp.server import serve_stdio
    except ModuleNotFoundError as exc:
        if exc.name is None or not (exc.name == "mcp" or exc.name.startswith("mcp.")):
            raise
        typer.echo(
            'The MCP server requires the optional "mcp" extra. '
            'Install it with: pip install "subshim[mcp]"',
            err=True,
        )
        raise typer.Exit(code=1) from None
    serve_stdio(config_path=config)


@app.command()
def status(
    db: Annotated[
        Path | None,
        typer.Option(
            "--db",
            "-d",
            help="Path to the library index database (default: from config)",
        ),
    ] = None,
    format: Annotated[
        str,
        typer.Option(
            "--format",
            "-f",
            help="Output format: json or table",
        ),
    ] = "table",
) -> None:
    """Show read-only status of the library index and providers.

    Counts library files by root, trash files per root, last scan id, and every
    provider candidate's status with declared capabilities. Nothing mutates.
    """
    asyncio.run(_status(db=db, format=format))


async def _status(db: Path | None = None, *, format: str = "table") -> None:
    from subshim.core.config import get_settings, load_config

    try:
        load_config()
        settings = get_settings()
    except Exception as exc:  # noqa: BLE001 - surface config errors cleanly
        console.print(f"[red]Error: {exc}[/red]")
        sys.exit(1)

    from subshim.services.status_service import status as status_service

    payload = await status_service(db_path=db, settings=settings)

    if format == "json":
        console.print_json(
            data={
                "index": {
                    "path": payload.index.path,
                    "exists": payload.index.exists,
                    "user_version": payload.index.user_version,
                    "expected_version": payload.index.expected_version,
                    "total": payload.index.total,
                    "downloads": payload.index.downloads,
                    "persisted": payload.index.persisted,
                    "last_scan_id": payload.index.last_scan_id,
                    "error": payload.index.error,
                },
                "trash": {
                    "roots": payload.trash.roots,
                    "total": payload.trash.total,
                },
                "providers": [
                    {
                        "name": p.name,
                        "id": p.id,
                        "source": p.source,
                        "declared_plugin_api": p.declared_plugin_api,
                        "status": p.status,
                        "reason": p.reason,
                        "error": p.error,
                        "capabilities": p.capabilities,
                    }
                    for p in payload.providers
                ],
            }
        )
        return

    table = Table(title="Status")
    table.add_column("Section", style="cyan", overflow="fold")
    table.add_column("Key", style="green", overflow="fold")
    table.add_column("Value", overflow="fold")

    idx = payload.index
    table.add_row("index", "path", idx.path)
    table.add_row("index", "exists", str(idx.exists))
    table.add_row("index", "user_version", str(idx.user_version))
    table.add_row("index", "expected_version", str(idx.expected_version))
    table.add_row("index", "total", str(idx.total))
    table.add_row("index", "downloads", str(idx.downloads))
    table.add_row("index", "persisted", str(idx.persisted))
    table.add_row("index", "last_scan_id", str(idx.last_scan_id))
    table.add_row("index", "error", idx.error or "—")
    for root_name, count in payload.trash.roots.items():
        table.add_row("trash", root_name, str(count))
    table.add_row("trash", "total", str(payload.trash.total))
    for p in payload.providers:
        table.add_row(
            "provider",
            p.name,
            f"id={p.id or '—'} status={p.status} "
            f"caps={','.join(p.capabilities) or '—'} reason={p.reason or '—'}",
        )

    console.print(table)


@app.command()
def diagnose(
    track_id: Annotated[
        str | None,
        typer.Argument(help="Track id to diagnose (fixture DB + local file checks)"),
    ] = None,
    db: Annotated[
        Path | None,
        typer.Option(
            "--db",
            "-d",
            help="Fixture database path for track checks",
        ),
    ] = None,
    local: Annotated[
        Path | None,
        typer.Option(
            "--local",
            "-l",
            help="Local file path for track checks",
        ),
    ] = None,
) -> None:
    """Run a self-check, or diagnose a track against fixture DB + local file.

    Without an argument it checks config, testkit importability, conformance
    command name and provider entry points. With a track id it runs ordered
    per-track checks (fixture db, local file, db-track, local-file-content).
    Skip never fails; exit code is non-zero only on a hard fail.
    """
    if track_id is None:
        asyncio.run(_diagnose_self())
        return

    from subshim.services.diagnose_service import track_checks

    result = track_checks(track_id, db_path=db, local_path=local)
    _print_diagnose_track(result)
    sys.exit(0 if result.all_pass else 1)


async def _diagnose_self() -> None:
    from subshim.services.diagnose_service import self_check

    result = self_check()
    table = Table(title="Diagnose — self-check")
    table.add_column("Check", style="cyan", overflow="fold")
    table.add_column("Status", style="green", overflow="fold", min_width=8)
    table.add_column("Detail", overflow="fold")
    for check in result.checks:
        table.add_row(check.name, check.status, check.detail or "—")
    console.print(table)
    sys.exit(0 if result.all_pass else 1)


def _print_diagnose_track(result: Any) -> None:
    table = Table(title=f"Diagnose — track {getattr(result, 'track_id', '')}")
    table.add_column("Check", style="cyan", overflow="fold")
    table.add_column("Status", style="green", overflow="fold", min_width=8)
    table.add_column("Reason", overflow="fold")
    for check in result.checks:
        table.add_row(check.name, check.status, check.reason or "—")
    console.print(table)


@app.command()
def search(
    query: Annotated[str, typer.Argument(help="Search query")],
    limit: Annotated[
        int, typer.Option("--limit", "-l", help="Maximum number of results")
    ] = 20,
    json: Annotated[
        bool,
        typer.Option("--json", "-j", help="Emit machine-readable JSON"),
    ] = False,
) -> None:
    """Search the library across providers."""
    asyncio.run(_search(query, limit=limit, json=json))


async def _search(query: str, *, limit: int = 20, json: bool = False) -> None:
    from subshim.api.main import get_library_service
    from subshim.core.config import get_settings, load_config
    from subshim.services.library import ProviderUnavailableError

    load_config()
    get_settings()

    service = get_library_service()
    try:
        tracks = await service.search(query, limit=limit)
    except ProviderUnavailableError as exc:
        console.print(f"[red]Error: {exc}[/red]")
        sys.exit(1)

    if json:
        console.print_json(data=[track.model_dump() for track in tracks])
    else:
        table = Table(title=f"Search: {query}")
        table.add_column("Id", style="cyan", overflow="fold")
        table.add_column("Provider", style="green", overflow="fold")
        table.add_column("Title", overflow="fold")
        table.add_column("Artist", overflow="fold")
        for track in tracks:
            table.add_row(
                track.id,
                track.provider,
                track.title,
                track.artist,
            )
        console.print(table)


@plugins_app.command(name="list")
def plugins_list(
    config: Annotated[
        Path | None,
        typer.Option(
            "--config",
            "-c",
            help="Path to the configuration file",
        ),
    ] = None,
) -> None:
    """List providers and their statuses.

    Reads the candidate registry (epic 2.1.2) and prints every candidate in a
    human-readable table. The exit code is 0 even if some providers were skipped
    or failed; non-zero only on a real CLI error. No configuration file is
    required: enumerating installed entry points must work right after
    ``pip install``, so an absent config only means every provider is skipped
    with ``no_config``. An unreadable or invalid config still fails loudly.
    """
    import asyncio
    import importlib.metadata

    from pydantic import ValidationError

    from subshim.core.config import (
        Settings,
        find_config_file,
        get_settings,
        load_config,
    )
    from subshim.core.enricher_registry import (
        EnricherCandidateRegistry,
    )
    from subshim.core.provider import (
        PLUGIN_API_VERSION,
    )
    from subshim.core.provider import (
        ProviderRegistry as CoreProviderRegistry,
    )
    from subshim.core.provider_registry import (
        ProviderCandidateRegistry,
    )

    config_path = config if config is not None else find_config_file()
    try:
        load_config(config_path)
        settings = get_settings()
    except ValidationError:
        # Item 157: `plugins list` only enumerates entry points, so a missing
        # config file must not raise "At least one upstream is required".
        if config_path is not None:
            raise
        settings = Settings.model_construct(upstreams=[])

    core_registry = CoreProviderRegistry()
    candidate_registry = ProviderCandidateRegistry()
    asyncio.run(candidate_registry.load_discovered(core_registry, settings))

    # Package versions by entry point name
    versions: dict[str, str | None] = {}
    for ep in importlib.metadata.entry_points(group="subshim.providers"):
        versions[ep.name] = (
            ep.dist.metadata.get("Version") if ep.dist is not None else None
        )

    table = Table(title="Providers")
    table.add_column("Name", style="cyan", overflow="fold")
    table.add_column("ID", style="green", overflow="fold")
    table.add_column("Source", style="magenta", overflow="fold")
    table.add_column("Package version")
    table.add_column("Plugin API (declared / expected)")
    table.add_column("Status", style="green", overflow="fold", min_width=8)
    table.add_column("Skip reason", overflow="fold")
    table.add_column("Error", overflow="fold")
    table.add_column("Capabilities", overflow="fold", min_width=20)

    for c in candidate_registry.candidates():
        declared = c.declared_plugin_api or "—"
        caps = (
            ", ".join(cap.value for cap in (c.declared_capabilities or []))
            if c.declared_capabilities
            else "—"
        )
        table.add_row(
            c.name,
            c.id or "—",
            c.source or "—",
            versions.get(c.name) or "—",
            f"{declared} / {PLUGIN_API_VERSION}",
            c.status.value,
            c.reason or "—",
            c.error or "—",
            caps,
        )

    console.print(table)

    # Enrichers (subshim.enrichers entry-point group)
    enricher_registry = EnricherCandidateRegistry()
    asyncio.run(enricher_registry.load_discovered(settings))

    # Package versions by entry point name for enrichers
    enricher_versions: dict[str, str | None] = {}
    for ep in importlib.metadata.entry_points(group="subshim.enrichers"):
        enricher_versions[ep.name] = (
            ep.dist.metadata.get("Version") if ep.dist is not None else None
        )

    table = Table(title="Enrichers")
    table.add_column("Name", style="cyan", overflow="fold")
    table.add_column("ID", style="green", overflow="fold")
    table.add_column("Source", style="magenta", overflow="fold")
    table.add_column("Package version")
    table.add_column("Plugin API (declared / expected)")
    table.add_column("Status", style="green", overflow="fold", min_width=8)
    table.add_column("Skip reason", overflow="fold")
    table.add_column("Error", overflow="fold")
    table.add_column("Capabilities", overflow="fold", min_width=20)
    table.add_column("Priority", overflow="fold", min_width=8)
    table.add_column("Enabled", overflow="fold", min_width=8)

    for ec in enricher_registry.candidates():
        declared = ec.declared_plugin_api or "—"
        caps = (
            ", ".join(cap.value for cap in (ec.declared_capabilities or []))
            if ec.declared_capabilities
            else "—"
        )
        table.add_row(
            ec.name,
            ec.id or "—",
            ec.source or "—",
            enricher_versions.get(ec.name) or "—",
            f"{declared} / {PLUGIN_API_VERSION}",
            ec.status.value,
            ec.reason or "—",
            ec.error or "—",
            caps,
            str(ec.priority) if ec.priority is not None else "—",
            str(ec.enabled).lower(),
        )

    console.print(table)


@plugins_app.command(name="sync")
def plugins_sync(
    manifest: Annotated[
        Path,
        typer.Option(
            "--manifest",
            help="Path to the plugins manifest (exact-pinned plugins.yaml)",
        ),
    ] = Path("/config/plugins.yaml"),
    target: Annotated[
        Path | None,
        typer.Option(
            "--target",
            help=("Plugin target directory (defaults to SUBSHIM_PLUGINS_DIR)"),
        ),
    ] = None,
) -> None:
    """Install pinned plugins from the manifest into the plugins target."""
    from subshim.core.plugin_sync import (
        PluginSyncError,
        resolve_target,
        sync_plugins,
    )

    try:
        target_dir = resolve_target(target)
        result = sync_plugins(manifest, target_dir)
    except PluginSyncError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    if result.changed:
        typer.echo(f"Synced {len(result.plugins)} plugin(s) to {result.target}")
    else:
        typer.echo(f"Plugins already up to date in {result.target}")


@app.command(name="preview-path")
def preview_path(
    template: Annotated[
        str,
        typer.Option(
            "--template",
            "-t",
            help="Template path (default: {artist}/{album}/{track:02d} - {title})",
        ),
    ] = "{artist}/{album}/{track:02d} - {title}",
    artist: Annotated[
        str, typer.Option("--artist", "-a", help="Artist")
    ] = "Sample Artist",
    album: Annotated[str, typer.Option("--album", help="Album")] = "Sample Album",
    title: Annotated[str, typer.Option("--title", help="Track title")] = "Sample Track",
    track: Annotated[int | None, typer.Option("--track", help="Track number")] = None,
    year: Annotated[int | None, typer.Option("--year", help="Year")] = None,
    genre: Annotated[str, typer.Option("--genre", help="Genre")] = "",
) -> None:
    """Show the rendered path for a track without moving files."""
    from subshim.core.models import TrackMetadata
    from subshim.core.path_template import PathTemplate

    metadata = TrackMetadata(
        title=title,
        artist=artist,
        album=album or None,
        track_number=track,
        year=year,
        genre=genre or None,
    )
    try:
        rendered = PathTemplate(template).render(metadata)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    console.print(str(rendered))


@library_app.command(name="index")
def library_index(
    db: Annotated[
        Path | None,
        typer.Option(
            "--db",
            "-d",
            help="Path to the library index database",
        ),
    ] = None,
    json: Annotated[
        bool,
        typer.Option(
            "--json",
            "-j",
            help="Emit machine-readable JSON instead of the table",
        ),
    ] = False,
) -> None:
    """Show library index status (schema, counts, last scan)."""
    asyncio.run(_library_index(db, json=json))


async def _library_index(db_path: Path | None, json: bool = False) -> None:
    from subshim.core.config import default_data_dir
    from subshim.storage.sqlite_index import LibraryIndexStore

    path = Path(db_path) if db_path else Path(default_data_dir()) / "library-index.db"

    store = LibraryIndexStore(path)
    try:
        await store.initialize()
    except RuntimeError as exc:
        console.print(f"[red]Error: {exc}[/red]")
        sys.exit(1)

    total = await store.total_count()
    downloads = await store.root_count("downloads")
    persisted = await store.root_count("persisted")
    last_scan = await store.last_scan_id()
    user_version = await store.user_version()

    status = {
        "path": str(path),
        "exists": True,
        "user_version": user_version,
        "expected_version": LibraryIndexStore.USER_VERSION,
        "total": total,
        "downloads": downloads,
        "persisted": persisted,
        "last_scan_id": last_scan,
    }

    if json:
        console.print_json(data=status)
    else:
        table = Table(title="Library index status")
        table.add_column("Key", style="cyan", overflow="fold")
        table.add_column("Value", style="green", overflow="fold")

        table.add_row("Path", str(path))
        table.add_row("Exists", "yes")
        table.add_row("user_version", str(user_version))
        table.add_row("Expected version", str(LibraryIndexStore.USER_VERSION))
        table.add_row("Total files", str(total))
        table.add_row("Downloads", str(downloads))
        table.add_row("Persisted", str(persisted))
        table.add_row(
            "Last scan id",
            str(last_scan) if last_scan is not None else "—",
        )

        console.print(table)
    await store.close()


@library_app.command(name="duplicates")
def library_duplicates(
    by: str = typer.Option("isrc", "--by", help="Duplicate key: isrc or hash."),
    json: bool = typer.Option(
        False, "--json", "-j", help="Emit JSON instead of a table."
    ),
    apply: bool = typer.Option(
        False, "--apply", help="Move losers to trash and delete them from the index."
    ),
    db: Annotated[
        Path | None,
        typer.Option("--db", "-d", help="Path to the library database."),
    ] = None,
) -> None:
    """Find duplicate tracks in the library database (read-only unless --apply)."""
    if by not in {"isrc", "hash"}:
        console.print(f"[red]Error: invalid --by value {by!r}; use isrc or hash[/red]")
        sys.exit(1)
    asyncio.run(_library_duplicates(path=db, by=by, json=json, apply=apply))


async def _library_duplicates(
    path: Path | None, by: str, json: bool, apply: bool = False
) -> None:
    from sqlite3 import Error as SqliteError

    from subshim.core.config import default_data_dir
    from subshim.core.models import Track
    from subshim.services.duplicate_keys import find_duplicate_keys
    from subshim.services.duplicates_apply import apply_all, choose_winner
    from subshim.services.library import mapping_to_track
    from subshim.storage.sqlite import SQLiteTrackIndex

    db_path = Path(path) if path else Path(default_data_dir()) / "library.db"

    if not db_path.exists():
        console.print(f"[red]Error: library database not found: {db_path}[/red]")
        sys.exit(1)

    storage = SQLiteTrackIndex(str(db_path))
    try:
        await storage.initialize()
    except (RuntimeError, SqliteError) as exc:
        console.print(f"[red]Error: {exc}[/red]")
        sys.exit(1)

    try:
        await storage.count()
    except (RuntimeError, SqliteError) as exc:
        await storage.close()
        console.print(f"[red]Error: cannot read library database: {exc}[/red]")
        sys.exit(1)

    tracks: list[Track] = []
    limit = 50
    offset = 0
    try:
        while True:
            mappings = await storage.search(query=None, limit=limit, offset=offset)
            if not mappings:
                break
            for mapping in mappings:
                tracks.append(mapping_to_track(mapping, mapping.provider))
            offset += len(mappings)
    except (RuntimeError, SqliteError) as exc:
        await storage.close()
        console.print(f"[red]Error: cannot read library database: {exc}[/red]")
        sys.exit(1)

    groups = find_duplicate_keys(tracks, keys=by)
    if not groups:
        console.print(f"No duplicates found by {by}.")
        await storage.close()
        return

    library_root = db_path.parent

    if json:
        results = []
        for group in groups:
            winner_index, reason = choose_winner(tracks, group)
            members = []
            for idx in group:
                member = tracks[idx].model_dump()
                member["keep"] = idx == winner_index
                member["reason"] = reason if idx == winner_index else None
                member["planned_loser"] = idx != winner_index
                members.append(member)
            results.append(
                {
                    "winner": tracks[winner_index].id,
                    "reason": reason,
                    "members": members,
                }
            )
        payload = {"by": by, "groups": results}
        console.print_json(data=payload)
        await storage.close()
        return

    if apply:
        applied_results = await apply_all(
            storage, tracks, groups, library_root=library_root, dry_run=False
        )
        summary = {
            "groups": len(applied_results),
            "kept": len(applied_results),
            "trashed": sum(len(r.applied) for r in applied_results),
            "skipped": sum(len(r.skipped) for r in applied_results),
            "failed": sum(len(r.failed) for r in applied_results),
        }
        for result in applied_results:
            winner = tracks[result.winner_index]
            console.print(f"[green]keep {winner.id}[/green] — {result.reason}")
            for index, _source, destination in result.applied:
                console.print(
                    f"  [yellow]trash[/yellow] {tracks[index].id} -> {destination}"
                )
            for index in result.skipped:
                console.print(f"  [red]skip[/red] {tracks[index].id} (no local file)")
            for index, error in result.failed:
                console.print(f"  [red]fail[/red] {tracks[index].id}: {error}")
        console.print(
            f"Kept: {summary['kept']}, trashed: {summary['trashed']}, "
            f"skipped: {summary['skipped']}, failed: {summary['failed']}"
        )
        await storage.close()
        return

    dry_results = await apply_all(
        storage, tracks, groups, library_root=library_root, dry_run=True
    )
    for result in dry_results:
        winner = tracks[result.winner_index]
        console.print(f"keep {winner.id} — {result.reason}")
        for index, _source, _destination in result.applied:
            loser = tracks[index]
            console.print(f"  would trash {loser.id}")
        for index in result.skipped:
            loser = tracks[index]
            console.print(f"  skip {loser.id} (no local file)")
    table = Table(title=f"Duplicates by {by}")
    table.add_column("Id", style="cyan", overflow="fold")
    table.add_column("Provider", style="green")
    table.add_column("Title", style="yellow")
    table.add_column("Content hash", style="magenta")
    for group in groups:
        for idx in group:
            track = tracks[idx]
            table.add_row(
                track.id,
                track.provider or "",
                track.title,
                track.content_hash or "—",
            )
        table.add_section()
    console.print(table)
    await storage.close()


@library_app.command(name="upgrade")
def library_upgrade(
    config: Annotated[
        Path,
        typer.Option(
            "--config",
            "-c",
            help="Path to the configuration file",
            exists=True,
            readable=True,
        ),
    ] = Path("./config.yaml"),
    db: Annotated[
        Path | None,
        typer.Option(
            "--db",
            "-d",
            help="Path to the library index database",
        ),
    ] = None,
    json: Annotated[
        bool,
        typer.Option(
            "--json",
            "-j",
            help="Emit machine-readable JSON instead of the table",
        ),
    ] = False,
    apply: bool = typer.Option(False, "--apply", help="Fetch and replace upgrades"),
    max_candidates: int = typer.Option(20, "--max-candidates", help="Search cap"),
) -> None:
    """Find library tracks below ``library.min_quality`` that can be upgraded.

    Dry run by default. With ``--apply`` each candidate's better copy is
    fetched, replaced and indexed; one failed track does not stop the rest.
    Search is bounded by ``--max-candidates``. When ``library.min_quality`` is
    not set it prints ``min_quality is not set`` and lists no candidates.
    """
    if max_candidates < 1:
        console.print("[red]Error: --max-candidates must be at least 1[/red]")
        sys.exit(1)
    asyncio.run(
        _library_upgrade(
            config,
            db,
            json=json,
            apply=apply,
            max_candidates=max_candidates,
        )
    )


async def _library_upgrade(
    config: Path,
    db_path: Path | None = None,
    *,
    json: bool = False,
    apply: bool = False,
    max_candidates: int = 20,
    registry: ProviderRegistry | None = None,
) -> None:
    from subshim.core.config import default_data_dir, get_settings, load_config
    from subshim.core.quality import (
        TrackQuality,
        is_upgrade_candidate,
        quality_rank,
    )
    from subshim.services.upgrade_apply import UpgradeCandidate, apply_candidate
    from subshim.storage.sqlite import SQLiteTrackIndex
    from subshim.storage.sqlite_index import LibraryIndexStore

    load_config(config)
    settings = get_settings()
    min_quality = settings.library.min_quality

    result: dict[str, Any] = {
        "schema_version": 1,
        "min_quality": min_quality,
        "candidates": [],
    }

    if min_quality is None:
        if json:
            console.print_json(data=result)
        else:
            table = Table(title="Library upgrade")
            table.add_column("Message", style="cyan", overflow="fold")
            table.add_row("min_quality is not set")
            console.print(table)
        return

    if registry is None:
        registry = ProviderRegistry()

    if db_path is None:
        db_path = Path(default_data_dir()) / "library-index.db"

    index = SQLiteTrackIndex(str(db_path))
    await index.initialize()
    try:
        tracks = await index.search()
    finally:
        await index.close()

    limit = quality_rank(min_quality)
    # min_quality is validated by LibraryConfig.validate_min_quality to be either
    # None (handled above) or a known quality name, so quality_rank never
    # returns None here; this is a defensive guard only.
    if limit is None:
        return
    targets = registry.search_targets()

    candidates: list[dict[str, Any]] = []
    matches: list[tuple[Any, Any] | None] = []
    for track in tracks:
        if len(candidates) >= max_candidates:
            break
        current = TrackQuality.from_quality_name(track.downloaded_quality)
        if not is_upgrade_candidate(current, min_quality):
            continue
        # Search providers for a copy that meets the threshold.
        query = f"{track.artist} {track.title}".strip()
        match: tuple[Any, Any] | None = None
        for provider in targets:
            try:
                found = await call_provider(
                    registry, provider, "search", query, limit=5
                )
            except CircuitOpenError:
                continue
            for hit in found:
                hit_quality = TrackQuality(
                    bitrate=hit.bitrate,
                    codec=hit.codec,
                )
                hit_rank = hit_quality.rank()
                if hit_rank is not None and hit_rank >= limit:
                    match = (provider, hit)
                    break
            if match is not None:
                break
        candidates.append(
            {
                "provider": track.provider,
                "external_id": track.external_id,
                "local_path": track.local_path,
                "current_quality": track.downloaded_quality,
                "threshold": min_quality,
                "upgrade_available": match is not None,
            }
        )
        matches.append(match)

    result["candidates"] = candidates

    if apply:
        index_store = LibraryIndexStore(Path(default_data_dir()) / "library-index.db")
        await index_store.initialize()
        summary = {"applied": 0, "failed": 0, "skipped": 0}
        try:
            for entry, match in zip(candidates, matches, strict=True):
                entry.update(candidate=None, status="skipped", error=None)
                if match is not None:
                    provider, hit = match
                    track_id = hit.id.removeprefix(f"{provider.id}:")
                    kind = type(provider).__name__
                    identity = f"provider={provider.id}/{kind}, track={track_id}"
                    entry["candidate"] = identity
                    root = "downloads"
                    if await aiofiles.os.path.exists(
                        Path(settings.download.persisted_dir) / entry["local_path"]
                    ):
                        root = "persisted"
                    candidate = UpgradeCandidate(
                        library_root=root,
                        library_local_path=entry["local_path"],
                        provider=provider,
                        provider_track_id=track_id,
                    )
                    try:
                        await apply_candidate(candidate, index_store=index_store)
                    except Exception as exc:  # noqa: BLE001 - continue per track
                        entry["status"] = "failed"
                        error = str(exc)
                        entry["error"] = (
                            error if identity in error else f"{error} ({identity})"
                        )
                    else:
                        entry["status"] = "applied"
                summary[entry["status"]] += 1
        finally:
            await index_store.close()
        result["summary"] = summary

    if json:
        console.print_json(data=result)
        return

    table = Table(title="Library upgrade")
    table.add_column("Provider", style="cyan", overflow="fold")
    table.add_column("External id", style="green", overflow="fold")
    table.add_column("Local path", style="yellow", overflow="fold")
    if apply:
        table.add_column("Candidate", style="blue", overflow="fold")
        table.add_column("Status", style="magenta", overflow="fold")
        table.add_column("Error", style="red", overflow="fold")
        for row in candidates:
            table.add_row(*(row[field] or "—" for field in _RESULT_FIELDS))
        console.print(table)
        console.print(
            f"Applied: {summary['applied']}, Failed: {summary['failed']}, "
            f"Skipped: {summary['skipped']}"
        )
        return
    table.add_column("Current quality", style="magenta", overflow="fold")
    table.add_column("Threshold", style="magenta", overflow="fold")
    table.add_column("Upgrade available", style="red", overflow="fold")
    for entry in candidates:
        table.add_row(
            entry["provider"],
            entry["external_id"],
            entry["local_path"] or "—",
            entry["current_quality"],
            entry["threshold"],
            "yes" if entry["upgrade_available"] else "no",
        )
    console.print(table)


@library_app.command(name="scan")
def library_scan(
    config: Annotated[
        Path,
        typer.Option(
            "--config",
            "-c",
            help="Path to the configuration file",
            exists=True,
            readable=True,
        ),
    ] = Path("./config.yaml"),
    db: Annotated[
        Path | None,
        typer.Option(
            "--db",
            "-d",
            help="Path to the library index database",
        ),
    ] = None,
    library_db: Annotated[
        Path | None,
        typer.Option(
            "--library-db",
            help="Path to the library database (library.db) holding expected paths",
        ),
    ] = None,
    fix: Annotated[
        bool,
        typer.Option(
            "--fix",
            help=(
                "Delete stale index rows for missing and untracked entries "
                "only; never touch the library. Modified entries are never "
                "auto-fixed."
            ),
        ),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help=(
                "Report missing, untracked and modified entries without "
                "writing anything (the default). Cannot be combined with "
                "--fix."
            ),
        ),
    ] = False,
    json: Annotated[
        bool,
        typer.Option(
            "--json",
            "-j",
            help="Emit machine-readable JSON instead of the table",
        ),
    ] = False,
) -> None:
    """Scan the library: compare expected paths vs observed rows.

    Dry-run is the default: report missing, untracked and modified entries
    without writing anything. ``--fix`` is index-only: it removes stale index
    rows and never renames, deletes or tags a file in the library.

    ``--dry-run`` and ``--fix`` are mutually exclusive: the combination is
    rejected with a non-zero exit because dry-run must never write while
    --fix must write.
    """
    if dry_run and fix:
        console.print(
            "[red]Error: --dry-run and --fix cannot be used together: "
            "--dry-run reports without writing; --fix writes index rows.[/red]"
        )
        sys.exit(1)
    from subshim.core.config import get_settings, load_config

    load_config(config)
    get_settings()
    asyncio.run(_library_scan(db, library_db=library_db, fix=fix, json=json))


async def _library_scan(
    db_path: Path | None = None,
    *,
    library_db: Path | None = None,
    fix: bool = False,
    json: bool = False,
    downloads_dir: Path | None = None,
    persisted_dir: Path | None = None,
    emit_json: Callable[[object], None] | None = None,
) -> None:
    from subshim.core.config import default_data_dir, get_settings
    from subshim.services.library_classify import (
        FileClass,
        IndexedFile,
        classify_library,
    )
    from subshim.storage.sqlite import SQLiteTrackIndex
    from subshim.storage.sqlite_index import LibraryIndexStore

    if db_path is not None:
        index_path = Path(db_path)
    else:
        index_path = Path(default_data_dir()) / "library-index.db"
    if library_db is not None:
        lib_path = Path(library_db)
    else:
        lib_path = Path(get_settings().storage.sqlite_path)

    if downloads_dir is None:
        downloads_dir = Path(get_settings().download.downloads_dir)
    if persisted_dir is None:
        persisted_dir = Path(get_settings().download.persisted_dir)
    roots = {"downloads": downloads_dir, "persisted": persisted_dir}

    store = LibraryIndexStore(index_path)
    track_index = None
    try:
        await store.initialize()
    except RuntimeError as exc:
        console.print(f"[red]Error: {exc}[/red]")
        sys.exit(1)

    track_index = SQLiteTrackIndex(str(lib_path))
    try:
        try:
            await track_index.initialize()
        except RuntimeError as exc:
            console.print(f"[red]Error: {exc}[/red]")
            sys.exit(1)
        if track_index._conn is None:
            await track_index.close()
            raise RuntimeError("Connection not initialized")
        expected = [
            str(row["local_path"])
            for row in track_index._conn.execute(
                "SELECT DISTINCT local_path FROM tracks"
            ).fetchall()
        ]

        if store._conn is None:
            raise RuntimeError("Connection not initialized")
        observed_rows = store._conn.execute(
            "SELECT root, local_path, file_size, mtime_ns, content_hash "
            "FROM library_files"
        ).fetchall()
        observed = [
            IndexedFile(
                root=str(row["root"]),
                local_path=str(row["local_path"]),
                file_size=int(row["file_size"]),
                mtime_ns=int(row["mtime_ns"]),
                content_hash=row["content_hash"],
            )
            for row in observed_rows
        ]

        classification = await classify_library(
            expected=expected,
            observed=observed,
            roots=roots,
            hash_file=store.hash_file,
        )

        missing = [
            {"kind": "missing", "local_path": f.local_path, "root": f.root}
            for f in classification.of(FileClass.MISSING)
        ]
        untracked = [
            {"kind": "untracked", "local_path": f.local_path, "root": f.root}
            for f in classification.of(FileClass.UNTRACKED)
        ]
        modified = [
            {"kind": "modified", "local_path": f.local_path, "root": f.root}
            for f in classification.of(FileClass.MODIFIED)
        ]

        result = {
            "schema_version": 1,
            "missing": missing,
            "untracked": untracked,
            "modified": modified,
        }

        if json:
            if emit_json is not None:
                emit_json(result)
            else:
                console.print_json(data=result)
        else:
            table = Table(title="Library scan")
            table.add_column("Class", style="cyan", overflow="fold")
            table.add_column("Local path", style="green", overflow="fold")
            table.add_column("Root", style="yellow", overflow="fold")

            def render(findings: list[dict[str, Any]]) -> None:
                for entry in findings:
                    table.add_row(
                        entry["kind"],
                        entry["local_path"],
                        entry["root"] or "—",
                    )

            render(missing)
            render(untracked)
            render(modified)
            console.print(table)

        fixed = 0
        if fix:
            if store._conn is None:
                raise RuntimeError("Connection not initialized")
            # Missing entries whose indexed row's file is gone from disk (root set)
            # are stale index rows: remove them. Missing entries never indexed
            # (root None) cannot be added to the index without observing the file.
            for entry in missing:
                if entry["root"] is not None:
                    store._conn.execute(
                        "DELETE FROM library_files WHERE root = ? AND local_path = ?",
                        (entry["root"], entry["local_path"]),
                    )
                    store._conn.commit()
                    fixed += 1
            # Untracked entries are index rows the library does not expect: remove them.
            for entry in untracked:
                store._conn.execute(
                    "DELETE FROM library_files WHERE root = ? AND local_path = ?",
                    (entry["root"], entry["local_path"]),
                )
                store._conn.commit()
                fixed += 1
            # Modified entries are never auto-fixed (ADR-0015 / roadmap 3.1.5).
            message = f"Fixed {fixed} index row(s); modified entries left as-is."
            console.print(f"[yellow]{message}[/yellow]")
    finally:
        await store.close()
        if track_index is not None:
            await track_index.close()


LIBRARY_EXPORT_SCHEMA_VERSION = 1
_LIBRARY_EXPORT_FIELDS = (
    "root local_path provider external_id file_size mtime_ns "
    "content_hash first_seen_at last_seen_at last_scan_id"
).split()


def parse_library_export(text: str) -> list[dict[str, Any]]:
    """Parse a library index jsonl export, refusing any other schema version."""
    lines = text.splitlines()
    if not lines:
        raise ValueError("Empty library export: missing schema_version header")
    header = json.loads(lines[0])
    version = header.get("schema_version") if isinstance(header, dict) else None
    if version != LIBRARY_EXPORT_SCHEMA_VERSION:
        raise ValueError(f"Unsupported library export schema_version {version!r}")
    records: list[dict[str, Any]] = []
    for line in lines[1:]:
        record = json.loads(line)
        if not isinstance(record, dict):
            raise ValueError("Record is not an object")
        records.append(record)
    return records


@backup_app.command(name="export")
def library_backup_export(
    output: Annotated[
        Path,
        typer.Option("--output", "-o", help="Path to write the jsonl export"),
    ],
    db: Annotated[
        Path | None,
        typer.Option("--db", "-d", help="Path to the library index database"),
    ] = None,
) -> None:
    """Export the library index as versioned jsonl (one record per line)."""
    asyncio.run(_library_backup_export(output, db))


async def _library_backup_export(
    output: Path,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    from subshim.core.config import default_data_dir
    from subshim.storage.sqlite_index import LibraryIndexStore

    path = Path(db_path) if db_path else Path(default_data_dir()) / "library-index.db"
    store = LibraryIndexStore(path)
    try:
        await store.initialize()
    except RuntimeError as exc:
        console.print(f"[red]Error: {exc}[/red]")
        sys.exit(1)
    try:
        conn = cast(Any, store._conn)
        rows = conn.execute(
            "SELECT root, local_path, provider, external_id, file_size, mtime_ns, "
            "content_hash, first_seen_at, last_seen_at, last_scan_id "
            "FROM library_files ORDER BY root, local_path"
        ).fetchall()
        records = [
            {field: row[field] for field in _LIBRARY_EXPORT_FIELDS} for row in rows
        ]
    finally:
        await store.close()

    lines = [
        json.dumps({"schema_version": LIBRARY_EXPORT_SCHEMA_VERSION}),
        *(json.dumps(record, ensure_ascii=False) for record in records),
    ]
    async with aiofiles.open(output, "w", encoding="utf-8", newline="\n") as fh:
        await fh.write("\n".join(lines) + "\n")
    console.print(f"Exported {len(records)} record(s) to {output}")
    return records


def parse_library_restore(text: str) -> list[dict[str, Any]]:
    """Parse a library index jsonl restore file, reusing the export schema.

    Restore shares the versioned jsonl schema from 3.4.1, so validation is
    delegated to ``parse_library_export`` rather than inventing a second format.
    """
    return parse_library_export(text)


@backup_app.command(name="restore")
def library_backup_restore(
    input: Annotated[
        Path,
        typer.Option(
            "--input",
            "-i",
            help="Path to the versioned jsonl restore file",
        ),
    ],
    db: Annotated[
        Path | None,
        typer.Option(
            "--db",
            "-d",
            help="Path to the library index database",
        ),
    ] = None,
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite",
            help="Replace existing index entries with the restore content. "
            "Without it, existing entries are reported as conflicts and skipped.",
        ),
    ] = False,
) -> None:
    """Restore the library index from a versioned jsonl backup.

    Default (add-only): tracks absent from the index are added; tracks that
    already exist are reported as conflicts and are NOT modified. Nothing in
    the default path deletes or modifies existing data. With --overwrite,
    existing entries are replaced by the restore content.
    """
    asyncio.run(_library_backup_restore(input, db, overwrite))


async def _library_backup_restore(
    input: Path,
    db_path: Path | None = None,
    overwrite: bool = False,
) -> None:
    from subshim.core.config import default_data_dir
    from subshim.storage.sqlite_index import LibraryIndexStore

    path = Path(db_path) if db_path else Path(default_data_dir()) / "library-index.db"
    store = LibraryIndexStore(path)
    try:
        await store.initialize()
    except RuntimeError as exc:
        console.print(f"[red]Error: {exc}[/red]")
        sys.exit(1)

    try:
        records = parse_library_restore(input.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        console.print(f"[red]Error: {exc}[/red]")
        await store.close()
        sys.exit(1)

    try:
        conn = cast(Any, store._conn)
        added = 0
        conflicts: list[tuple[str, str]] = []
        overwritten = 0
        for record in records:
            root = str(record["root"])
            local_path = str(record["local_path"])
            row = conn.execute(
                "SELECT 1 FROM library_files WHERE root = ? AND local_path = ?",
                (root, local_path),
            ).fetchone()
            if row is None:
                await store.upsert_file(
                    root=root,
                    local_path=local_path,
                    file_size=int(record["file_size"]),
                    mtime_ns=int(record["mtime_ns"]),
                    provider=record.get("provider"),
                    external_id=record.get("external_id"),
                    content_hash=record.get("content_hash"),
                    first_seen_at=str(record["first_seen_at"]),
                    last_seen_at=str(record["last_seen_at"]),
                    last_scan_id=int(record["last_scan_id"]),
                )
                added += 1
            elif overwrite:
                await store.upsert_file(
                    root=root,
                    local_path=local_path,
                    file_size=int(record["file_size"]),
                    mtime_ns=int(record["mtime_ns"]),
                    provider=record.get("provider"),
                    external_id=record.get("external_id"),
                    content_hash=record.get("content_hash"),
                    first_seen_at=str(record["first_seen_at"]),
                    last_seen_at=str(record["last_seen_at"]),
                    last_scan_id=int(record["last_scan_id"]),
                )
                overwritten += 1
            else:
                conflicts.append((root, local_path))
                console.print(
                    f"[red]Conflict:[/red] {root}/{local_path} already exists, skipped"
                )
    finally:
        await store.close()

    if overwrite:
        console.print(
            f"Restored {len(records)} record(s): added {added}, "
            f"overwritten {overwritten}"
        )
    else:
        console.print(
            f"Restored {len(records)} record(s): added {added}, "
            f"conflicts {len(conflicts)} (skipped, not resolved)"
        )


@trash_app.command(name="purge")
def library_trash_purge(
    config: Annotated[
        Path,
        typer.Option(
            "--config",
            "-c",
            help="Path to the configuration file",
            exists=True,
            readable=True,
        ),
    ] = Path("./config.yaml"),
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help=(
                "Report trash entries older than the retention without "
                "deleting anything (the default). Cannot be combined with "
                "--yes."
            ),
        ),
    ] = False,
    yes: Annotated[
        bool,
        typer.Option(
            "--yes",
            help=(
                "Delete trash entries older than library.trash_retention_days. "
                "Without this flag the command only reports (dry run)."
            ),
        ),
    ] = False,
    json: Annotated[
        bool,
        typer.Option(
            "--json",
            "-j",
            help="Emit machine-readable JSON instead of the table",
        ),
    ] = False,
) -> None:
    """Purge trash entries older than ``library.trash_retention_days``.

    Trash lives in ``<library>/.trash/`` for the ``downloads`` and
    ``persisted`` roots. Dry-run is the default: a plain run or ``--dry-run``
    reports what would be deleted and removes nothing. ``--yes`` is required
    to delete, and cannot be combined with ``--dry-run``.
    """
    if dry_run and yes:
        console.print(
            "[red]Error: --dry-run and --yes cannot be used together: "
            "--dry-run reports without deleting; --yes deletes.[/red]"
        )
        sys.exit(1)
    asyncio.run(_library_trash_purge(config, dry_run=not yes, json=json))


async def _library_trash_purge(
    config: Path,
    *,
    dry_run: bool = True,
    json: bool = False,
    roots: dict[str, Path] | None = None,
    emit_json: Callable[[object], None] | None = None,
) -> None:
    from subshim.core.config import get_settings, load_config
    from subshim.services.trash import purge_trash

    load_config(config)
    settings = get_settings()
    if roots is None:
        roots = {
            "downloads": Path(settings.download.downloads_dir),
            "persisted": Path(settings.download.persisted_dir),
        }
    result = await purge_trash(
        roots, settings.library.effective_trash_retention_days(), dry_run=dry_run
    )
    payload = {
        "schema_version": 1,
        "dry_run": result.dry_run,
        "retention_days": result.retention_days,
        "purged": [
            {"root": e.root, "path": e.path, "age_days": e.age_days}
            for e in result.purged
        ],
        "kept": [
            {"root": e.root, "path": e.path, "age_days": e.age_days}
            for e in result.kept
        ],
    }
    if json:
        if emit_json is not None:
            emit_json(payload)
        else:
            console.print_json(data=payload)
        return

    table = Table(title="Library trash purge")
    table.add_column("Root", style="cyan", overflow="fold")
    table.add_column("Path", style="green", overflow="fold")
    table.add_column("Age (days)", style="yellow", overflow="fold")
    table.add_column("Action", style="magenta", overflow="fold")
    action = "would purge" if result.dry_run else "purged"
    for entry in result.purged:
        table.add_row(entry.root, entry.path, f"{entry.age_days:.1f}", action)
    for entry in result.kept:
        table.add_row(entry.root, entry.path, f"{entry.age_days:.1f}", "kept")
    console.print(table)
    if result.dry_run:
        console.print(
            "[yellow]Dry run: nothing deleted. Re-run with --yes to delete.[/yellow]"
        )


@playlists_app.command(name="sync")
def playlists_sync(
    name: Annotated[
        str | None,
        typer.Option("--name", help="Sync only the configured playlist with this name"),
    ] = None,
    apply: Annotated[
        bool,
        typer.Option(
            "--apply",
            help=(
                "Write the changed .m3u8 files; without this flag the command "
                "is a dry run and writes nothing."
            ),
        ),
    ] = False,
    json: Annotated[
        bool,
        typer.Option(
            "--json",
            "-j",
            help="Emit machine-readable JSON instead of the summary tables",
        ),
    ] = False,
) -> None:
    """Sync configured provider playlists to local M3U8 files.

    Dry-run is the default: the command computes the diff for every configured
    playlist, reports it, and writes nothing. ``--apply`` writes the changed
    M3U8 files atomically. A failure for one playlist is reported for that
    playlist and does not stop the remaining playlists.
    """
    code = asyncio.run(_playlists_sync(name=name, apply=apply, json_output=json))
    if code:
        raise typer.Exit(code=code)


async def _playlists_sync(
    *,
    name: str | None = None,
    apply: bool = False,
    json_output: bool = False,
    settings: Settings | None = None,
    registry: ProviderRegistry | None = None,
    track_index: TrackIndex | None = None,
    roots: Mapping[str, Path] | None = None,
    emit_json: Callable[[object], None] | None = None,
) -> int:
    from contextlib import redirect_stdout

    from subshim.core.config import get_settings, load_config
    from subshim.core.provider_registry import ProviderCandidateRegistry
    from subshim.services.playlist_sync import build_playlist_sync_job, sync_playlist
    from subshim.storage.sqlite import SQLiteTrackIndex

    if settings is None:
        load_config()
        settings = get_settings()

    configured = list(settings.playlist_sync.playlists)
    if name is not None:
        configured = [entry for entry in configured if entry.name == name]
        if not configured:
            typer.echo(f"Error: unknown playlist name: {name}", err=True)
            return 2
    if not configured:
        if json_output:
            _emit_playlist_results([], json_output=True, emit_json=emit_json)
        else:
            console.print("no playlists configured")
        return 0

    jobs = [build_playlist_sync_job(entry) for entry in configured]
    if roots is None:
        roots = {
            "downloads": Path(settings.download.downloads_dir),
            "persisted": Path(settings.download.persisted_dir),
        }

    resolved_registry = registry
    owns_registry = resolved_registry is None
    if resolved_registry is None:
        resolved_registry = ProviderRegistry()
        candidate_registry = ProviderCandidateRegistry()
        await candidate_registry.load_discovered(resolved_registry, settings)

    resolved_index = track_index
    owns_index = resolved_index is None
    if resolved_index is None:
        try:
            resolved_index = SQLiteTrackIndex(str(settings.storage.sqlite_path))
            await resolved_index.initialize()
        except Exception as exc:
            failed_payloads = [_error_playlist_payload(job, exc) for job in jobs]
            _emit_playlist_results(
                failed_payloads, json_output=json_output, emit_json=emit_json
            )
            if owns_registry:
                await resolved_registry.close_all()
            return 1

    payloads: list[dict[str, Any]] = []
    try:
        for job in jobs:
            try:
                # Service log records go to stderr so JSON mode keeps stdout
                # machine-readable.
                with redirect_stdout(sys.stderr):
                    result = await sync_playlist(
                        job,
                        resolved_registry,
                        resolved_index,
                        apply=apply,
                        roots=roots,
                    )
            except Exception as exc:
                payloads.append(_error_playlist_payload(job, exc))
                continue
            payloads.append(_sync_result_payload(result))
    finally:
        if owns_index:
            await resolved_index.close()
        if owns_registry:
            await resolved_registry.close_all()

    _emit_playlist_results(payloads, json_output=json_output, emit_json=emit_json)
    if not json_output and not apply:
        console.print(
            "[yellow]Dry run: nothing written. Re-run with --apply to write.[/yellow]"
        )
    return 1 if any(payload["error"] is not None for payload in payloads) else 0


def _sync_result_payload(result: SyncResult) -> dict[str, Any]:
    diff = result.diff
    return {
        "name": result.job.name,
        "provider": result.job.provider,
        "playlist_id": result.job.playlist_id,
        "output": str(result.job.output),
        "applied": result.applied,
        "changed": result.changed,
        "added": len(diff.added),
        "removed": len(diff.removed),
        "moved": len(diff.moved),
        "unchanged_count": diff.unchanged_count,
        "missing_local": len(diff.missing_local),
        "error": None,
    }


def _error_playlist_payload(job: PlaylistSyncJob, exc: BaseException) -> dict[str, Any]:
    return {
        "name": job.name,
        "provider": job.provider,
        "playlist_id": job.playlist_id,
        "output": str(job.output),
        "applied": False,
        "changed": False,
        "added": 0,
        "removed": 0,
        "moved": 0,
        "unchanged_count": 0,
        "missing_local": 0,
        "error": str(exc) or type(exc).__name__,
    }


def _emit_playlist_results(
    payloads: list[dict[str, Any]],
    *,
    json_output: bool,
    emit_json: Callable[[object], None] | None,
) -> None:
    if json_output:
        if emit_json is not None:
            emit_json(payloads)
        else:
            typer.echo(json.dumps(payloads, indent=2))
        return
    for payload in payloads:
        _render_playlist_sync_result(payload)


def _render_playlist_sync_result(payload: dict[str, Any]) -> None:
    if payload["error"] is not None:
        action = "failed"
    elif payload["applied"]:
        action = "written"
    elif payload["changed"]:
        action = "would write"
    else:
        action = "unchanged"
    table = Table(title=f"Playlist sync: {payload['name']}")
    table.add_column("Field", style="cyan", overflow="fold")
    table.add_column("Value", style="green", overflow="fold")
    table.add_row("Provider", str(payload["provider"]))
    table.add_row("Playlist id", str(payload["playlist_id"]))
    table.add_row("Output", str(payload["output"]))
    table.add_row("Added", str(payload["added"]))
    table.add_row("Removed", str(payload["removed"]))
    table.add_row("Moved", str(payload["moved"]))
    table.add_row("Unchanged", str(payload["unchanged_count"]))
    table.add_row("Missing local", str(payload["missing_local"]))
    table.add_row("Action", action)
    if payload["error"] is not None:
        table.add_row("Error", str(payload["error"]))
    console.print(table)


@lyrics_app.command(name="fetch")
def lyrics_fetch(
    provider: Annotated[
        str,
        typer.Argument(help="Provider id of the tracked track"),
    ],
    external_id: Annotated[
        str,
        typer.Argument(help="Provider-side track id"),
    ],
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help=(
                "Write the rendered LRC to this path; without it the command "
                "is a dry run and writes nothing."
            ),
        ),
    ] = None,
    json: Annotated[
        bool,
        typer.Option(
            "--json",
            "-j",
            help="Emit one JSON object on stdout instead of the LRC text.",
        ),
    ] = False,
) -> None:
    """Fetch lyrics for a tracked track from LRCLIB.

    Looks up ``(provider, external_id)`` in the library TrackIndex and fetches
    lyrics through LRCLIB. Dry-run is the default: the rendered LRC is printed
    to stdout and nothing is written. ``--output`` writes the rendered LRC to
    that file atomically; ``--json`` prints one JSON object on stdout and
    keeps log records on stderr.
    """
    code = asyncio.run(
        _lyrics_fetch(
            provider,
            external_id,
            output=output,
            json_output=json,
        )
    )
    if code:
        raise typer.Exit(code=code)


def _lyrics_not_found_payload() -> dict[str, Any]:
    return {
        "found": False,
        "synced": False,
        "lines": 0,
        "lrc": "",
        "output": None,
        "written": False,
    }


def _lyrics_result_payload(
    *,
    synced: bool,
    lines: int,
    lrc: str,
    output: Path | None,
    written: bool,
) -> dict[str, Any]:
    return {
        "found": True,
        "synced": synced,
        "lines": lines,
        "lrc": lrc,
        "output": str(output) if output is not None else None,
        "written": written,
    }


def _emit_lyrics_json(
    payload: dict[str, Any], emit_json: Callable[[object], None] | None
) -> None:
    if emit_json is not None:
        emit_json(payload)
    else:
        typer.echo(json.dumps(payload, ensure_ascii=False))


def _lyrics_error(message: str) -> None:
    typer.echo(message, err=True)


def _write_text_atomic(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` atomically as UTF-8 with LF newlines.

    Parent directories are created as needed. The content goes to a temporary
    file in the destination directory and is moved into place with
    ``os.replace``; on failure the temporary file is removed.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


async def _lyrics_fetch(
    provider: str,
    external_id: str,
    *,
    output: Path | None = None,
    json_output: bool = False,
    settings: Settings | None = None,
    track_index: TrackIndex | None = None,
    fetcher: LyricsFetcher | None = None,
    emit_json: Callable[[object], None] | None = None,
) -> int:
    from contextlib import redirect_stdout

    from subshim.core.config import find_config_file, get_settings, load_config
    from subshim.services.library import mapping_to_track
    from subshim.services.lyrics import (
        LyricsService,
        lyrics_plain_text,
        render_lrc,
    )
    from subshim.storage.sqlite import SQLiteTrackIndex

    if settings is None:
        try:
            if find_config_file() is not None:
                load_config()
            else:
                try:
                    get_settings()
                except RuntimeError:
                    load_config()
            settings = get_settings()
        except Exception as exc:
            _lyrics_error(f"Error: cannot load configuration: {exc}")
            if json_output:
                _emit_lyrics_json(_lyrics_not_found_payload(), emit_json)
            return 1

    index = track_index
    owns_index = index is None
    if index is None:
        index = SQLiteTrackIndex(str(settings.storage.sqlite_path))
        try:
            await index.initialize()
        except Exception as exc:
            _lyrics_error(f"Error: cannot open library index: {exc}")
            if json_output:
                _emit_lyrics_json(_lyrics_not_found_payload(), emit_json)
            return 1
    try:
        mapping = await index.get(provider, external_id)
    except Exception as exc:
        _lyrics_error(f"Error: cannot read library index: {exc}")
        if json_output:
            _emit_lyrics_json(_lyrics_not_found_payload(), emit_json)
        return 1
    finally:
        if owns_index:
            await index.close()

    if mapping is None:
        _lyrics_error(f"Error: unknown track: {provider}:{external_id}")
        if json_output:
            _emit_lyrics_json(_lyrics_not_found_payload(), emit_json)
        return 1

    track = mapping_to_track(mapping, provider)
    service: LyricsService | None = None
    try:
        if fetcher is None:
            from subshim.adapters.lrclib import LrclibClient

            service = LyricsService(LrclibClient.create_default())
        else:
            service = LyricsService(fetcher)
        with redirect_stdout(sys.stderr):
            result = await service.fetch(track)
    except Exception as exc:
        _lyrics_error(
            f"Error: failed to fetch lyrics for {provider}:{external_id}: {exc}"
        )
        if json_output:
            _emit_lyrics_json(_lyrics_not_found_payload(), emit_json)
        return 1
    finally:
        if service is not None:
            await service.aclose()

    if result is None or not result.lines:
        _lyrics_error(f"Error: no lyrics found for {provider}:{external_id}")
        if json_output:
            _emit_lyrics_json(_lyrics_not_found_payload(), emit_json)
        return 1

    if result.synced:
        lrc = render_lrc(result)
        line_count = len(result.lines)
    else:
        lrc = lyrics_plain_text(result) or ""
        line_count = 0

    written = False
    if output is not None:
        try:
            await asyncio.to_thread(_write_text_atomic, output, lrc)
        except (OSError, ValueError) as exc:
            _lyrics_error(f"Error: cannot write lyrics to {output}: {exc}")
            if json_output:
                _emit_lyrics_json(
                    _lyrics_result_payload(
                        synced=result.synced,
                        lines=line_count,
                        lrc=lrc,
                        output=output,
                        written=False,
                    ),
                    emit_json,
                )
            return 1
        written = True

    if json_output:
        _emit_lyrics_json(
            _lyrics_result_payload(
                synced=result.synced,
                lines=line_count,
                lrc=lrc,
                output=output,
                written=written,
            ),
            emit_json,
        )
    elif output is not None:
        typer.echo(str(output))
    else:
        typer.echo(lrc if lrc.endswith("\n") else lrc + "\n", nl=False)
    return 0


@app.command()
def enrich(
    track_id: Annotated[
        str,
        typer.Argument(
            help=(
                "Track id to enrich "
                "(<provider>:<external_id> or <provider>:track:<external_id>)"
            )
        ),
    ],
) -> None:
    """Run enabled enrichment plugins for one track already in the library index.

    Honors ``enrichment.enabled`` and per-enricher ``enabled``/``priority``,
    passes audio only when the stored track already has a local path, awaits
    the run, and closes enrichers afterwards. Exits non-zero when enrichment is
    disabled, no enricher is enabled, or the track id is unknown; per-enricher
    failures are printed from the isolated result and still exit zero.
    """
    code = asyncio.run(_enrich(track_id))
    if code:
        raise typer.Exit(code=code)


async def _enrich(track_id: str) -> int:
    from subshim.core.config import get_settings, load_config
    from subshim.services.enrichment_service import (
        EnrichmentDisabledError,
        EnrichmentService,
        UnknownTrackError,
    )
    from subshim.storage.sqlite import SQLiteTrackIndex

    try:
        load_config()
        settings = get_settings()
    except Exception as exc:  # noqa: BLE001 - surface config errors cleanly
        console.print(f"[red]Error: {exc}[/red]")
        return 1

    storage = SQLiteTrackIndex(str(settings.storage.sqlite_path))
    service = EnrichmentService(storage)
    try:
        try:
            await storage.initialize()
        except Exception as exc:  # noqa: BLE001 - surface index errors cleanly
            console.print(f"[red]Error: {exc}[/red]")
            return 1
        await service.start(settings)
        try:
            result = await service.enrich_track_now(track_id)
        except (EnrichmentDisabledError, UnknownTrackError) as exc:
            console.print(f"[red]Error: {exc}[/red]")
            return 1
        _render_enrich_result(track_id, result)
        return 0
    finally:
        try:
            await service.close()
        finally:
            await storage.close()


def _render_enrich_result(track_id: str, result: Any) -> None:
    if result.errors:
        console.print(f"[red]Enricher errors for track {track_id}:[/red]")
        for enricher_id in sorted(result.errors):
            console.print(f"  {enricher_id}: {result.errors[enricher_id]}")
    fields = result.patch.get("fields") if result.patch else None
    if fields:
        console.print_json(data=result.patch)
    else:
        console.print(f"No enrichment fields for track {track_id}")


@app.command()
def download(
    track_id: Annotated[
        str,
        typer.Argument(help="Track id (<provider>:<external_id>)"),
    ],
    quality: Annotated[
        Quality | None,
        typer.Option(
            "--quality",
            "-q",
            help="Download quality (low, medium, high, lossless, unknown)",
        ),
    ] = None,
    json: Annotated[
        bool,
        typer.Option("--json", "-j", help="Emit machine-readable JSON"),
    ] = False,
) -> None:
    """Download a track and save it locally."""
    asyncio.run(_download(track_id, quality=quality, json=json))


async def _download(
    track_id: str, *, quality: Quality | None = None, json: bool = False
) -> None:
    from subshim.api.main import get_stream_service
    from subshim.core.config import get_settings, load_config

    load_config()
    get_settings()

    service = get_stream_service()
    try:
        mapping = await service.download_track(track_id, quality=quality)
    except ValueError as exc:
        console.print(f"[red]Error: {exc}[/red]")
        sys.exit(1)
    except RuntimeError as exc:
        console.print(f"[red]Error: {exc}[/red]")
        sys.exit(1)

    if json:
        console.print_json(data=asdict(mapping))
    else:
        table = Table(title=f"Download: {track_id}")
        table.add_column("Field", style="cyan", overflow="fold")
        table.add_column("Value", style="green", overflow="fold")
        table.add_row("Provider", mapping.provider)
        table.add_row("External id", mapping.external_id)
        table.add_row("Local path", mapping.local_path)
        table.add_row("State", mapping.state)
        table.add_row("Downloaded quality", str(mapping.downloaded_quality))
        table.add_row("Downloaded at", str(mapping.downloaded_at))
        console.print(table)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
