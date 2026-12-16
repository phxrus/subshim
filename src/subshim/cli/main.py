from __future__ import annotations

import asyncio
import json
import os
import platform
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import aiofiles
import typer
from rich.console import Console
from rich.table import Table

app = typer.Typer(
    name="subshim",
    help="Subshim - thin Subsonic proxy to external music sources",
    add_completion=False,
)
console = Console()

plugins_app = typer.Typer(
    name="plugins",
    help="Provider management",
)
app.add_typer(plugins_app, name="plugins")

library_app = typer.Typer(
    name="library",
    help="Library index management",
)
app.add_typer(library_app, name="library")


@app.command()
def serve(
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
    host: str | None = typer.Option(
        None,
    ),
    port: int | None = typer.Option(
        None, "--port", help="Port to bind (overrides config)"
    ),
) -> None:
    """Start the HTTP server."""

    if host:
        os.environ["SUBSHIM_SERVER_HOST"] = host
    if port:
        os.environ["SUBSHIM_SERVER_PORT"] = str(port)

    # Load config through the environment
    os.environ["SUBSHIM_CONFIG_FILE"] = str(config)

    import uvicorn

    from subshim.api.main import get_app
    from subshim.core.config import _windows_data_dir, get_settings, load_config

    load_config(config)
    settings = get_settings()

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
        get_app(),
        host=settings.server.host,
        port=settings.server.port,
        log_config=None,  # logging via structlog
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
        console.print(f"[red]❌ File not found: {input_path}[/red]")
        sys.exit(1)

    async with aiofiles.open(input_path, encoding="utf-8") as f:
        data = json.loads(await f.read())

    if data.get("version") != 1:
        console.print(f"[red]❌ Unsupported version: {data.get('version')}[/red]")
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
                f"[red]  ❌ Error in track {track_data.get('externalId')}: {e}[/red]"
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
    from subshim import __version__

    console.print(f"Subshim {__version__}")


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
        console.print(f"[red]❌ {exc}[/red]")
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


def main() -> None:
    app()


if __name__ == "__main__":
    main()
