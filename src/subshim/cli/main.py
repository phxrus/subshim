from __future__ import annotations

import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import aiofiles
import typer
from rich.console import Console

app = typer.Typer(
    name="subshim",
    help="Subshim - thin Subsonic proxy to external music sources",
    add_completion=False,
)
console = Console()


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
    import os

    if host:
        os.environ["SUBSHIM_SERVER_HOST"] = host
    if port:
        os.environ["SUBSHIM_SERVER_PORT"] = str(port)

    # Загружаем конфиг через env
    os.environ["SUBSHIM_CONFIG_FILE"] = str(config)

    import uvicorn

    from subshim.api.main import get_app
    from subshim.core.config import get_settings, load_config

    load_config(config)
    settings = get_settings()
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

        except Exception as e:  # noqa: BLE001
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
    rendered = PathTemplate(template).render(metadata)
    console.print(str(rendered))


def main() -> None:
    app()


if __name__ == "__main__":
    main()
