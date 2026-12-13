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
    help="Управление провайдерами",
)
app.add_typer(plugins_app, name="plugins")


@app.command()
def serve(
    config: Annotated[
        Path,
        typer.Option(
            "--config",
            "-c",
            help="Путь к файлу конфигурации",
            exists=True,
            readable=True,
        ),
    ] = Path("./config.yaml"),
    host: str | None = typer.Option(
        None,
    ),
    port: int | None = typer.Option(
        None, "--port", help="Порт для бинда (переопределяет config)"
    ),
) -> None:
    """Запустить HTTP сервер."""

    if host:
        os.environ["SUBSHIM_SERVER_HOST"] = host
    if port:
        os.environ["SUBSHIM_SERVER_PORT"] = str(port)

    # Загружаем конфиг через env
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
        log_config=None,  # используем structlog
    )


@app.command()
def migrate_mappings(
    input: Annotated[
        Path,
        typer.Option(
            "--input",
            "-i",
            help="Путь к .mappings.json",
        ),
    ],
    db: Annotated[
        Path,
        typer.Option(
            "--db",
            "-d",
            help="Путь к SQLite БД",
        ),
    ] = Path("/data/library.db"),
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Только показать что будет сделано",
        ),
    ] = False,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Перезаписать существующие записи",
        ),
    ] = False,
    batch_size: Annotated[
        int,
        typer.Option(
            "--batch-size",
            help="Размер батча",
        ),
    ] = 1000,
) -> None:
    """Миграция из .mappings.json (octo-fiesta) в SQLite."""
    asyncio.run(_migrate_mappings(input, db, dry_run, force, batch_size))


async def _migrate_mappings(
    input_path: Path,
    db_path: Path,
    dry_run: bool,
    force: bool,
    batch_size: int,
) -> None:
    console.print(f"[blue]📖 Чтение {input_path}...[/blue]")

    if not input_path.exists():
        console.print(f"[red]❌ Файл не найден: {input_path}[/red]")
        sys.exit(1)

    async with aiofiles.open(input_path, encoding="utf-8") as f:
        data = json.loads(await f.read())

    if data.get("version") != 1:
        console.print(f"[red]❌ Неподдерживаемая версия: {data.get('version')}[/red]")
        sys.exit(1)

    tracks = data.get("tracks", [])
    console.print(f"[green]✅ Версия 1, найдено {len(tracks)} треков[/green]")

    if dry_run:
        console.print("[yellow]🔍 Dry run — изменения не сохраняются[/yellow]")
        return

    from subshim.storage.sqlite import SQLiteTrackIndex

    storage = SQLiteTrackIndex(str(db_path))
    await storage.initialize()

    console.print(f"[blue]🔗 Открытие БД {db_path}...[/blue]")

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

            # Проверяем существование
            existing = await storage.get(mapping.provider, mapping.external_id)
            if existing and not force:
                skipped += 1
                continue

            await storage.upsert(mapping)
            success += 1

            if (i + 1) % batch_size == 0:
                console.print(f"  Обработано {i + 1}/{len(tracks)}...")

        except Exception as e:  # noqa: BLE001 - one bad track must not abort the whole migration
            console.print(
                f"[red]  ❌ Ошибка в треке {track_data.get('externalId')}: {e}[/red]"
            )
            errors += 1

    console.print("[green]✅ Миграция завершена:[/green]")
    console.print(f"  Успешно: {success}")
    console.print(f"  Пропущено: {skipped}")
    console.print(f"  Ошибок: {errors}")

    await storage.close()


@app.command()
def version() -> None:
    """Показать версию."""
    from subshim import __version__

    console.print(f"Subshim {__version__}")


@plugins_app.command(name="list")
def plugins_list(
    config: Annotated[
        Path | None,
        typer.Option(
            "--config",
            "-c",
            help="Путь к файлу конфигурации",
        ),
    ] = None,
) -> None:
    """Список провайдеров и их статусов.

    Читает реестр кандидатов (эпик 2.1.2) и выводит всех кандидатов
    в человекочитаемой таблице. Код возврата 0 даже если часть
    провайдеров пропущена или упала; ненулевой — только при реальной
    ошибке самого CLI.
    """
    import asyncio
    import importlib.metadata

    from subshim.core.config import get_settings, load_config
    from subshim.core.provider import (
        PLUGIN_API_VERSION,
    )
    from subshim.core.provider import (
        ProviderRegistry as CoreProviderRegistry,
    )
    from subshim.core.provider_registry import (
        ProviderCandidateRegistry,
    )

    load_config(config)
    settings = get_settings()

    core_registry = CoreProviderRegistry()
    candidate_registry = ProviderCandidateRegistry()
    asyncio.run(candidate_registry.load_discovered(core_registry, settings))

    # Версии пакетов по имени entry point
    versions: dict[str, str | None] = {}
    for ep in importlib.metadata.entry_points(group="subshim.providers"):
        versions[ep.name] = (
            ep.dist.metadata.get("Version") if ep.dist is not None else None
        )

    table = Table(title="Провайдеры")
    table.add_column("Имя", style="cyan", overflow="fold")
    table.add_column("ID", style="green", overflow="fold")
    table.add_column("Источник", style="magenta", overflow="fold")
    table.add_column("Версия пакета")
    table.add_column("Plugin API (объявлен / ожидается)")
    table.add_column("Статус", style="green", overflow="fold", min_width=8)
    table.add_column("Причина пропуска", overflow="fold")
    table.add_column("Ошибка", overflow="fold")
    table.add_column("Возможности", overflow="fold", min_width=20)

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
            help="Путь шаблона (по умолчанию: {artist}/{album}/{track:02d} - {title})",
        ),
    ] = "{artist}/{album}/{track:02d} - {title}",
    artist: Annotated[
        str, typer.Option("--artist", "-a", help="Исполнитель")
    ] = "Sample Artist",
    album: Annotated[str, typer.Option("--album", help="Альбом")] = "Sample Album",
    title: Annotated[
        str, typer.Option("--title", help="Название трека")
    ] = "Sample Track",
    track: Annotated[int | None, typer.Option("--track", help="Номер трека")] = None,
    year: Annotated[int | None, typer.Option("--year", help="Год")] = None,
    genre: Annotated[str, typer.Option("--genre", help="Жанр")] = "",
) -> None:
    """Показать отрендеренный путь для трека без перемещения файлов."""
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


def main() -> None:
    app()


if __name__ == "__main__":
    main()
