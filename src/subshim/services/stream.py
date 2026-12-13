from __future__ import annotations

import asyncio
import hashlib
import os
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import aiofiles
import structlog

from subshim.core.config import Settings, TaggingConfig, get_settings
from subshim.core.media import guess_image_content_type
from subshim.core.models import Quality, StreamHandle, Track
from subshim.core.path_template import PathTemplate
from subshim.core.provider import MusicProvider, ProviderRegistry
from subshim.core.storage import TrackIndex, TrackMapping
from subshim.core.tagging import apply_tags
from subshim.services.lyrics import LyricsResult, LyricsService

logger = structlog.get_logger()


def _escape_au_tag(artist: str) -> str:
    """Sanitize an artist string for safe embedding in an ``[au:...]`` LRC tag.

    Strips control characters (including ``\r``, ``\n``) and ``]`` so the tag
    can never span multiple lines or be closed early by the artist string
    itself. The result is always a single line with no raw newlines.
    """
    return "".join(ch for ch in artist if ch != "]" and ord(ch) >= 0x20)


def _render_lrc(result: LyricsResult) -> str:
    """Render parsed lyrics as LRC text.

    Synced lines carry stamps that LRCLIB returned; plain lyrics are left as
    plain lines so no timestamps are invented. When LRCLIB gives an artist,
    emit an ``[au:...]`` metadata tag at the top.
    """
    rendered: list[str] = []
    if result.artist:
        rendered.append(f"[au:{_escape_au_tag(result.artist)}]")
    if not result.synced:
        rendered.extend(line.value for line in result.lines)
        return "\n".join(rendered) + "\n"
    for line in result.lines:
        start = line.start or 0
        minutes, remainder = divmod(start, 60_000)
        seconds, millis = divmod(remainder, 1000)
        rendered.append(
            f"[{minutes:02d}:{seconds:02d}.{millis // 10:02d}] {line.value}"
        )
    return "\n".join(rendered) + "\n"


class StreamService:
    """Сервис для стриминга и скачивания треков."""

    def __init__(
        self,
        provider_registry: ProviderRegistry,
        storage: TrackIndex,
        lyrics_service: LyricsService | None = None,
    ) -> None:
        self._registry = provider_registry
        self._storage = storage
        self._lyrics_service = lyrics_service
        self._background_tasks: set[asyncio.Task[TrackMapping | None]] = set()
        self._downloads_in_flight: set[str] = set()

    def _resolve_provider(self, track_id: str) -> tuple[MusicProvider, str]:
        if ":" not in track_id:
            provider = self._registry.get_default()
            if not provider:
                raise ValueError("No providers available")
            return provider, track_id
        provider_id, external_id = track_id.split(":", 1)
        provider = self._registry.get(provider_id)
        if not provider:
            raise ValueError(f"Provider not found: {provider_id}")
        return provider, external_id

    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None, cache: bool = True
    ) -> StreamHandle:
        """Открыть поток для воспроизведения.

        Поведение:
        1. Проверяем, есть ли файл локально (в storage)
        2. Если есть — отдаём из файла (Range requests поддерживаются)
        3. Если нет — проксируем от провайдера и, при ``cache=True``,
           ставим загрузку трека в фон (не ждём её окончания)
        """
        provider, external_id = self._resolve_provider(track_id)

        # Проверяем локальный кэш
        mapping = await self._storage.get(provider.id, external_id)
        if mapping and mapping.local_path:
            # Файл есть локально — отдаём из файла
            return await self._open_local_file(mapping.local_path)

        # Файла нет — проксируем от провайдера
        handle = await provider.open_stream(external_id, quality=quality)
        if cache:
            self._schedule_download(provider.id, external_id, quality)
        return handle

    def _schedule_download(
        self, provider_id: str, external_id: str, quality: Quality | None
    ) -> None:
        """Поставить загрузку трека в фон, если она включена и ещё не идёт."""
        if not get_settings().download.enabled:
            return

        key = f"{provider_id}:{external_id}"
        if key in self._downloads_in_flight:
            return
        self._downloads_in_flight.add(key)

        task: asyncio.Task[TrackMapping | None] = asyncio.create_task(
            self._run_background_download(key, quality=quality),
            name=f"download-{key}",
        )
        # Держим ссылку: иначе задача может быть собрана GC до завершения.
        self._background_tasks.add(task)

        def _cleanup(done: asyncio.Task[TrackMapping | None]) -> None:
            self._background_tasks.discard(done)
            self._downloads_in_flight.discard(key)

        task.add_done_callback(_cleanup)

    async def _run_background_download(
        self, track_id: str, *, quality: Quality | None
    ) -> TrackMapping | None:
        """Обёртка над download_track: логирует ошибки вместо unhandled-исключений."""
        try:
            return await self.download_track(track_id, quality=quality)
        except Exception as exc:  # noqa: BLE001 — фоновая задача не должна ронять сервис
            logger.warning(
                "background_download_failed",
                track_id=track_id,
                error=str(exc),
            )
            return None

    async def aclose(self) -> None:
        """Отменить все фоновые загрузки и дождаться их завершения."""
        tasks = list(self._background_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._background_tasks.clear()
        self._downloads_in_flight.clear()
        if self._lyrics_service is not None:
            await self._lyrics_service.aclose()

    async def _resolve_local_file(self, local_path: str) -> Path | None:
        """Resolve local file path checking persisted_dir first, then downloads_dir."""
        settings = get_settings()
        # Check persisted_dir first (promoted tracks)
        persisted_path = Path(settings.download.persisted_dir) / local_path
        if persisted_path.exists():
            return persisted_path
        # Fallback to downloads_dir (tmp tracks)
        downloads_path = Path(settings.download.downloads_dir) / local_path
        if downloads_path.exists():
            return downloads_path
        return None

    async def _open_local_file(self, local_path: str) -> StreamHandle:
        """Открыть локальный файл для стриминга с поддержкой Range."""
        full_path = await self._resolve_local_file(local_path)

        if full_path is None:
            settings = get_settings()
            candidates = [
                str(Path(settings.download.persisted_dir) / local_path),
                str(Path(settings.download.downloads_dir) / local_path),
            ]
            raise FileNotFoundError(
                f"Local file not found in persisted_dir or downloads_dir: {candidates}"
            )

        # Определяем content-type по расширению
        suffix = full_path.suffix.lower()
        content_type_map = {
            ".flac": "audio/flac",
            ".mp3": "audio/mpeg",
            ".m4a": "audio/mp4",
            ".ogg": "audio/ogg",
            ".opus": "audio/opus",
            ".wav": "audio/wav",
        }
        content_type = content_type_map.get(suffix, "application/octet-stream")
        content_length = full_path.stat().st_size

        async def file_iterator() -> AsyncIterator[bytes]:
            async with aiofiles.open(full_path, "rb") as f:
                while chunk := await f.read(8192):
                    yield chunk

        return StreamHandle(file_iterator(), content_type, content_length)

    async def get_cover(self, cover_id: str) -> bytes:
        """Получить обложку по ID, кэшируя её на диске.

        Поведение:
        1. Попадание в кэш (запись + файл на диске) — отдаём байты из файла.
        2. Запись есть, но файла нет — удаляем запись и идём в провайдер.
        3. Промах — запрашиваем провайдера, пишем файл и запись (с LRU-вытеснением).
        4. `cover_cache_dir` пустой — проксируем без кэша.
        """
        provider, external_id = self._resolve_provider(cover_id)

        settings = get_settings()
        cache_dir = settings.storage.cover_cache_dir
        if not cache_dir:
            return await provider.get_cover(external_id)

        url_hash = hashlib.sha256(cover_id.encode()).hexdigest()[:32]

        # Проверяем кэш обложек
        cached_path = await self._storage.cover_get(url_hash)
        if cached_path:
            path = Path(cached_path)
            if path.is_file():
                async with aiofiles.open(path, "rb") as f:
                    return await f.read()
            # Файла нет — запись протухла
            await self._storage.cover_delete(url_hash)

        # Нет в кэше — просим у провайдера
        cover_bytes = await provider.get_cover(external_id)

        try:
            await self._store_cover(
                url_hash, cover_id, cover_bytes, Path(cache_dir), settings
            )
        except Exception as exc:  # noqa: BLE001 — кэш не критичен: отдаём байты как есть
            logger.warning(
                "cover_cache_write_failed",
                url_hash=url_hash,
                error=str(exc),
            )
        return cover_bytes

    async def _tag_downloaded_file(
        self,
        provider: MusicProvider,
        external_id: str,
        final_path: Path,
        track: Track,
    ) -> None:
        """Записать теги в скачанный файл; ошибки не роняют скачивание."""
        tagging: TaggingConfig = get_settings().tagging
        if not tagging.enabled:
            return

        cover_bytes: bytes | None = None
        cover_ref = track.cover_url or external_id
        if tagging.embed_cover and cover_ref:
            try:
                fetched = await self.get_cover(f"{provider.id}:{cover_ref}")
            except Exception as exc:  # noqa: BLE001 — обложка не критична
                logger.warning(
                    "cover_fetch_failed",
                    provider=provider.id,
                    external_id=external_id,
                    error=str(exc),
                )
            else:
                cover_bytes = fetched

        try:
            apply_tags(
                final_path,
                track,
                embed_cover=tagging.embed_cover,
                cover_bytes=cover_bytes,
                cover_max_size=tagging.cover_max_size,
            )
        except Exception as exc:  # noqa: BLE001 — теги не должны ронять скачивание
            logger.warning(
                "tagging_failed",
                provider=provider.id,
                external_id=external_id,
                path=str(final_path),
                error=str(exc),
            )

    async def _write_lyrics_sidecar(self, final_path: Path, track: Track) -> None:
        """Write an ``.lrc`` sidecar next to the audio file; never fail the download."""
        if self._lyrics_service is None:
            return
        started = time.perf_counter()
        try:
            result = await self._lyrics_service.fetch(track)
            if result is None or not result.lines:
                return
            sidecar_path = final_path.with_suffix(".lrc")
            async with aiofiles.open(
                sidecar_path, "w", encoding="utf-8", newline="\n"
            ) as sidecar:
                await sidecar.write(_render_lrc(result))
        except Exception as exc:  # noqa: BLE001 — lyrics must never fail a download
            logger.warning(
                "lyrics_sidecar_write_failed",
                provider=track.provider,
                path=str(final_path),
                error=str(exc) or type(exc).__name__,
                duration_ms=round((time.perf_counter() - started) * 1000),
            )

    async def _store_cover(
        self,
        url_hash: str,
        url: str,
        data: bytes,
        cache_dir: Path,
        settings: Settings,
    ) -> None:
        """Записать обложку на диск, вытеснив LRU-записи при превышении лимита."""
        new_size = len(data)
        max_size = settings.storage.cover_cache_max_size
        # Одна обложка больше лимита — не кэшируем вовсе
        if new_size > max_size:
            return

        target = cache_dir / url_hash[:2] / url_hash

        total = await self._storage.cover_total_size()
        while total + new_size > max_size:
            evicted_paths = await self._storage.cover_evict_lru(1)
            if not evicted_paths:
                break
            for old_path in evicted_paths:
                Path(old_path).unlink(missing_ok=True)
            total = await self._storage.cover_total_size()

        target.parent.mkdir(parents=True, exist_ok=True)
        async with aiofiles.open(target, "wb") as f:
            await f.write(data)

        await self._storage.cover_set(
            url_hash,
            url=url,
            local_path=str(target.resolve()),
            content_type=guess_image_content_type(data),
            size=new_size,
        )

    async def download_track(
        self, track_id: str, *, quality: Quality | None = None
    ) -> TrackMapping:
        """Скачать трек и сохранить локально.

        Returns:
            TrackMapping с local_path, state, downloaded_quality, downloaded_at.
        """
        settings = get_settings()
        provider, external_id = self._resolve_provider(track_id)

        # Сначала проверяем кэш — если файл уже есть, не вызываем провайдер
        existing = await self._storage.get(provider.id, external_id)
        if existing and existing.local_path:
            full_path = await self._resolve_local_file(existing.local_path)
            if full_path is not None:
                return existing

        # Получаем метаданные трека
        track = await provider.get_track(external_id)
        if track is None:
            raise ValueError(f"Track not found: {track_id}")

        # Рендерим относительный путь из шаблона
        template = settings.path_template or "{artist}/{title}"
        rendered = PathTemplate(template).render(track)

        # Расширение файла
        suffix = ".flac" if quality == Quality.LOSSLESS else ".mp3"
        if not str(rendered).endswith(suffix):
            rendered = rendered.with_suffix(suffix)

        rel_path = str(rendered)

        # Путь к скачиванию
        downloads_dir = Path(settings.download.downloads_dir)
        downloads_dir.mkdir(parents=True, exist_ok=True)
        final_path = downloads_dir / rel_path
        final_path.parent.mkdir(parents=True, exist_ok=True)

        part_path = final_path.with_suffix(final_path.suffix + ".part")

        # Потоковая скачка во временный .part файл
        stream_handle = await provider.open_stream(external_id, quality=quality)
        try:
            async with aiofiles.open(part_path, "wb") as f:
                async for chunk in stream_handle:
                    await f.write(chunk)
        except Exception:
            # Clean up .part file on error
            if part_path.exists():
                part_path.unlink(missing_ok=True)
            raise
        finally:
            await stream_handle.close()

        os.replace(part_path, final_path)

        await self._tag_downloaded_file(provider, external_id, final_path, track)
        await self._write_lyrics_sidecar(final_path, track)

        # Сохраняем в индекс
        state = "persisted" if settings.storage_mode == "persist" else "tmp"
        now = datetime.now(UTC).isoformat()

        mapping = TrackMapping(
            provider=provider.id,
            external_id=external_id,
            local_path=rel_path,
            title=track.title,
            artist=track.artist,
            album=track.album,
            album_artist=track.album_artist,
            album_id=track.album_id,
            artist_id=track.artist_id,
            duration_seconds=track.duration_seconds,
            track_number=track.track_number,
            disc_number=track.disc_number,
            year=track.year,
            genre=track.genre,
            artist_genres=(
                ",".join(track.artist_genres) if track.artist_genres else None
            ),
            isrc=track.isrc,
            explicit=track.explicit,
            cover_url=track.cover_url,
            downloaded_quality=quality or Quality.UNKNOWN,
            bitrate=track.bitrate,
            codec=track.codec,
            downloaded_at=now,
            state=state,
        )
        await self._storage.upsert(mapping)
        return mapping
