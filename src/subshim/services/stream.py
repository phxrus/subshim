from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import os
import shutil
import time
from collections.abc import AsyncIterator
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import formatdate
from pathlib import Path
from typing import Any, cast

import aiofiles
import structlog

from subshim.core.circuit_breaker import CircuitOpenError, call_provider
from subshim.core.config import Settings, TaggingConfig, get_settings
from subshim.core.media import guess_image_content_type
from subshim.core.metrics import get_metrics
from subshim.core.models import Quality, StreamHandle, Track
from subshim.core.path_template import PathTemplate
from subshim.core.provider import MusicProvider, ProviderRegistry
from subshim.core.storage import TrackIndex, TrackMapping
from subshim.core.tagging import apply_tags, read_audio_info
from subshim.services.cache import DownloadQuotaSweeper
from subshim.services.cover_sidecar import write_cover_sidecar
from subshim.services.id_resolution import fallback_providers, resolve_provider_id
from subshim.services.lyrics import (
    LyricsResult,
    LyricsService,
    render_lrc,
)
from subshim.services.quality_upgrade import QualityUpgradeService

logger = structlog.get_logger()


@dataclass
class _DownloadProgress:
    """Per-attempt progress passed from the download wrapper to its body."""

    started: bool = False
    bytes_downloaded: int = 0


class RangeNotSatisfiableError(Exception):
    """The requested Range cannot be satisfied for the stream."""

    def __init__(self, total: int | None = None) -> None:
        self.total = total
        super().__init__("Range not satisfiable")


class InsufficientSpaceError(RuntimeError):
    """A new download was refused because ``download.min_free_bytes`` is not met."""


class DownloadValidationError(RuntimeError):
    """A downloaded file failed validation and was never promoted."""

    def __init__(
        self, reason: str, *, expected_bytes: int | None, actual_bytes: int
    ) -> None:
        super().__init__(
            f"Download validation failed ({reason}): "
            f"expected {expected_bytes} bytes, got {actual_bytes}"
        )
        self.reason = reason
        self.expected_bytes = expected_bytes
        self.actual_bytes = actual_bytes


_SUFFIX_BY_CONTENT_TYPE = {
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/flac": ".flac",
    "audio/x-flac": ".flac",
    "audio/mp4": ".mp4",
    "audio/x-m4a": ".m4a",
    "audio/m4a": ".m4a",
    "audio/ogg": ".ogg",
    "audio/opus": ".opus",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
}

_CONTENT_TYPE_BY_SUFFIX = {
    ".flac": "audio/flac",
    ".mp3": "audio/mpeg",
    ".mp4": "audio/mp4",
    ".m4a": "audio/mp4",
    ".m4b": "audio/mp4",
    ".ogg": "audio/ogg",
    ".opus": "audio/opus",
    ".wav": "audio/wav",
}


def _download_suffix(handle: Any, quality: Quality | None) -> str:
    """Pick the download suffix from the provider handle's container first.

    Providers may expose an explicit ``extension``; otherwise map
    ``StreamHandle.content_type``. Only fall back to the requested quality
    when neither identifies a supported container (for providers/handles
    that do not report content type).
    """
    extension = getattr(handle, "extension", None)
    if isinstance(extension, str):
        normalized = extension.strip().lower()
        if normalized and not normalized.startswith("."):
            normalized = "." + normalized
        if normalized in _CONTENT_TYPE_BY_SUFFIX:
            return normalized
    content_type = getattr(handle, "content_type", None)
    if isinstance(content_type, str):
        media_type = content_type.split(";", 1)[0].strip().lower()
        suffix = _SUFFIX_BY_CONTENT_TYPE.get(media_type)
        if suffix is not None:
            return suffix
    return ".flac" if quality == Quality.LOSSLESS else ".mp3"


def _existing_ancestor(path: Path) -> Path:
    """Return the nearest existing directory at or above ``path``."""
    probe = path
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    return probe


def _has_min_free_space(target_dir: Path, required_bytes: int) -> bool:
    """Check free space on the filesystem that will hold ``target_dir``.

    ``0`` disables the check. A ``disk_usage`` failure is logged and treated
    as fail-open so a stat error never blocks streaming.
    """
    if required_bytes <= 0:
        return True
    try:
        available = shutil.disk_usage(_existing_ancestor(target_dir)).free
    except OSError as exc:
        logger.warning(
            "download_disk_usage_failed",
            target=str(target_dir),
            error=str(exc),
        )
        return True
    if available < required_bytes:
        logger.warning(
            "download_insufficient_space",
            target=str(target_dir),
            available_bytes=available,
            required_bytes=required_bytes,
        )
        return False
    return True


def _download_validation_reason(
    part_path: Path, expected_bytes: int | None
) -> tuple[str | None, int]:
    """Return ``(failure_reason, actual_bytes)`` for a completed ``.part`` file."""
    actual_bytes = part_path.stat().st_size
    if actual_bytes <= 0:
        return "empty", actual_bytes
    if expected_bytes is not None and actual_bytes != expected_bytes:
        return "content_length_mismatch", actual_bytes
    return None, actual_bytes


def _cleanup_download_temps(
    paths: tuple[Path, ...], *, provider_id: str, external_id: str
) -> None:
    """Remove temporary download files; log and continue if a unlink fails."""
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning(
                "download_cleanup_failed",
                provider=provider_id,
                external_id=external_id,
                path=str(path),
                error=str(exc),
            )


@dataclass(frozen=True)
class _ByteRange:
    start: int | None = None
    end: int | None = None
    suffix: int | None = None


def parse_range_header(value: str) -> _ByteRange:
    """Parse a single ``bytes=`` Range header.

    Raises RangeNotSatisfiableError for malformed or multi-range values.
    """
    unit, sep, rest = value.strip().partition("=")
    rest = rest.strip()
    if not sep or unit.strip().lower() != "bytes" or not rest or "," in rest:
        raise RangeNotSatisfiableError
    if rest.startswith("-"):
        digits = rest[1:]
        if not digits.isdigit() or int(digits) <= 0:
            raise RangeNotSatisfiableError
        return _ByteRange(suffix=int(digits))
    start_text, sep, end_text = rest.partition("-")
    if not sep or not start_text.isdigit():
        raise RangeNotSatisfiableError
    start = int(start_text)
    if not end_text:
        return _ByteRange(start=start)
    if not end_text.isdigit():
        raise RangeNotSatisfiableError
    end = int(end_text)
    if end < start:
        raise RangeNotSatisfiableError
    return _ByteRange(start=start, end=end)


def resolve_byte_range(byte_range: _ByteRange, total: int) -> tuple[int, int]:
    """Resolve a parsed Range against ``total``; raise RangeNotSatisfiableError."""
    if total <= 0:
        raise RangeNotSatisfiableError(total)
    if byte_range.suffix is not None:
        start = max(0, total - byte_range.suffix)
        return start, total - 1
    start = byte_range.start or 0
    if start >= total:
        raise RangeNotSatisfiableError(total)
    end = total - 1 if byte_range.end is None else min(byte_range.end, total - 1)
    return start, end


def _content_range_total(value: str | None) -> int | None:
    if not value:
        return None
    _, sep, total_text = value.rpartition("/")
    if sep and total_text.isdigit():
        return int(total_text)
    return None


def _accepts_range_header(provider: MusicProvider) -> bool:
    try:
        return "range_header" in inspect.signature(provider.open_stream).parameters
    except (TypeError, ValueError):
        return False


async def _slice_handle(
    handle: StreamHandle, byte_range: _ByteRange, total: int | None
) -> StreamHandle:
    """Slice a full 200 stream to the requested Range, setting 206 metadata."""
    if total is None:
        return handle
    try:
        start, end = resolve_byte_range(byte_range, total)
    except RangeNotSatisfiableError:
        await handle.close()
        raise
    length = end - start + 1
    content_range = f"bytes {start}-{end}/{total}"

    async def ranged_iterator() -> AsyncIterator[bytes]:
        skipped = 0
        remaining = length
        try:
            async for chunk in handle:
                if remaining <= 0:
                    break
                if skipped < start:
                    if skipped + len(chunk) <= start:
                        skipped += len(chunk)
                        continue
                    chunk = chunk[start - skipped :]
                    skipped = start
                if len(chunk) > remaining:
                    chunk = chunk[:remaining]
                remaining -= len(chunk)
                yield chunk
        finally:
            await handle.close()

    ranged = StreamHandle(ranged_iterator(), handle.content_type, length)
    ranged.status_code = 206  # type: ignore[attr-defined]
    ranged.content_range = content_range  # type: ignore[attr-defined]
    for attr in ("etag", "last_modified"):
        value = getattr(handle, attr, None)
        if value is not None:
            setattr(ranged, attr, value)
    return ranged


class StreamService:
    """Service for streaming and downloading tracks."""

    def __init__(
        self,
        provider_registry: ProviderRegistry,
        storage: TrackIndex,
        lyrics_service: LyricsService | None = None,
        quality_upgrade_service: QualityUpgradeService | None = None,
    ) -> None:
        self._registry = provider_registry
        self._storage = storage
        self._lyrics_service = lyrics_service
        self._quality_upgrade_service = quality_upgrade_service
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._downloads_in_flight: set[str] = set()
        self._download_tasks: dict[str, asyncio.Task[TrackMapping | None]] = {}
        self._active_temp_paths: set[Path] = set()
        self._active_download_paths: set[Path] = set()

    def _resolve_provider_info(
        self, track_id: str, *, strip_track_kind: bool = True
    ) -> tuple[MusicProvider, str, bool]:
        provider, external_id, is_bare = resolve_provider_id(
            track_id, self._registry, strip_track_kind=strip_track_kind
        )
        logger.debug(
            "provider_resolved",
            requested_id=track_id,
            provider=provider.id,
            default=is_bare,
        )
        return provider, external_id, is_bare

    def _resolve_provider(
        self, track_id: str, *, strip_track_kind: bool = True
    ) -> tuple[MusicProvider, str]:
        provider, external_id, _is_bare = self._resolve_provider_info(
            track_id, strip_track_kind=strip_track_kind
        )
        return provider, external_id

    async def open_stream(
        self,
        track_id: str,
        *,
        quality: Quality | None = None,
        cache: bool = True,
        range_header: str | None = None,
    ) -> StreamHandle:
        """Open a stream for playback.

        Behavior:
        1. Check whether the file exists locally (in storage)
        2. If it does — serve it from the file (Range requests are supported)
        3. If not — with ``cache=True`` and downloads enabled, wait for the
           shared download task (bounded to 8 s) and serve the local file once
           it exists; otherwise fall back to proxying the provider and
           scheduling the download in the background.

        A single response is either entirely a proxy or entirely the local
        file - never a proxy that turns into a local file mid-stream. When
        ``range_header`` is set it is forwarded to providers that accept it;
        if the upstream ignores it, the stream is sliced locally so the
        response still carries the correct status and Content-Length.
        """
        started = time.perf_counter()
        provider, external_id = self._resolve_provider(track_id)
        try:
            return await self._open_stream_for_provider(
                provider,
                external_id,
                quality=quality,
                cache=cache,
                range_header=range_header,
            )
        finally:
            logger.debug(
                "stream_open_completed",
                provider=provider.id,
                external_id=external_id,
                duration_ms=round((time.perf_counter() - started) * 1000, 1),
            )

    async def _open_stream_for_provider(
        self,
        provider: MusicProvider,
        external_id: str,
        *,
        quality: Quality | None = None,
        cache: bool = True,
        range_header: str | None = None,
    ) -> StreamHandle:
        byte_range = parse_range_header(range_header) if range_header else None

        # Check the local cache
        mapping = await self._storage.get(provider.id, external_id)
        if mapping and mapping.local_path:
            logger.debug(
                "cache_hit",
                provider=provider.id,
                external_id=external_id,
                cache="stream",
            )
            # File exists locally — serve it from the file
            try:
                local_handle = await self._open_local_file(mapping.local_path)
            except FileNotFoundError:
                redownload_task = (
                    self._schedule_download(provider.id, external_id, quality)
                    if cache
                    else None
                )
                logger.warning(
                    "local_file_missing",
                    provider=provider.id,
                    external_id=external_id,
                    local_path=mapping.local_path,
                    redownload_scheduled=redownload_task is not None,
                )
                raise
            if byte_range is not None:
                return await _slice_handle(
                    local_handle, byte_range, local_handle.content_length
                )
            return local_handle

        logger.debug(
            "cache_miss",
            provider=provider.id,
            external_id=external_id,
            cache="stream",
        )
        # Local-first: when caching/download is enabled, wait for the shared
        # download task (bounded to 8 s) and serve the local file once it
        # exists. A single response is either entirely a proxy or entirely the
        # local file - never a proxy that turns into a local file mid-stream.
        # If the download is still in flight after the timeout, or it fails,
        # fall back to the existing proxy path without blocking the stream.
        download_scheduled = False
        if cache and get_settings().download.enabled:
            wait_task = self._schedule_download(provider.id, external_id, quality)
            download_scheduled = wait_task is not None
            if wait_task is not None:
                try:
                    await asyncio.wait_for(asyncio.shield(wait_task), timeout=8.0)
                except Exception as exc:  # noqa: BLE001 - fall back to proxying
                    logger.debug(
                        "download_wait_fallback_to_proxy",
                        provider=provider.id,
                        external_id=external_id,
                        error=str(exc) or type(exc).__name__,
                    )
                mapping = await self._storage.get(provider.id, external_id)
                if mapping and mapping.local_path:
                    ready_handle: StreamHandle | None = None
                    try:
                        ready_handle = await self._open_local_file(mapping.local_path)
                    except FileNotFoundError:
                        ready_handle = None
                    if ready_handle is not None:
                        if byte_range is not None:
                            return await _slice_handle(
                                ready_handle, byte_range, ready_handle.content_length
                            )
                        return ready_handle
        # No file — proxy from the provider
        if byte_range is not None and _accepts_range_header(provider):
            handle = cast(
                StreamHandle,
                await call_provider(
                    self._registry,
                    provider,
                    "open_stream",
                    external_id,
                    quality=quality,
                    range_header=range_header,
                ),
            )
        else:
            handle = cast(
                StreamHandle,
                await call_provider(
                    self._registry,
                    provider,
                    "open_stream",
                    external_id,
                    quality=quality,
                ),
            )

        status_code = int(getattr(handle, "status_code", 200))
        if status_code == 416:
            total = _content_range_total(getattr(handle, "content_range", None))
            await handle.close()
            raise RangeNotSatisfiableError(total)
        if byte_range is not None and status_code == 200:
            handle = await _slice_handle(handle, byte_range, handle.content_length)

        if cache and not download_scheduled:
            self._schedule_download(provider.id, external_id, quality)
        return handle

    def _schedule_download(
        self, provider_id: str, external_id: str, quality: Quality | None
    ) -> asyncio.Task[TrackMapping | None] | None:
        """Schedule a background track download if enabled and not already running.

        Returns the shared task for ``{provider_id}:{external_id}`` (creating it
        on the first call and reusing it afterwards), or ``None`` when
        downloads are disabled.
        """
        if not get_settings().download.enabled:
            return None

        key = f"{provider_id}:{external_id}"
        existing = self._download_tasks.get(key)
        if existing is not None:
            return existing
        self._downloads_in_flight.add(key)

        task: asyncio.Task[TrackMapping | None] = asyncio.create_task(
            self._run_background_download(key, quality=quality),
            name=f"download-{key}",
        )
        self._download_tasks[key] = task
        # Keep a reference so the task is not garbage-collected before it finishes.
        self._background_tasks.add(task)

        def _cleanup(done: asyncio.Task[TrackMapping | None]) -> None:
            self._background_tasks.discard(done)
            self._downloads_in_flight.discard(key)
            self._download_tasks.pop(key, None)

        task.add_done_callback(_cleanup)
        return task

    async def _run_background_download(
        self, track_id: str, *, quality: Quality | None
    ) -> TrackMapping | None:
        """Wrapper around download_track: logs errors instead of raising them."""
        try:
            mapping = await self.download_track(track_id, quality=quality)
        except InsufficientSpaceError:
            # Already logged as ``download_insufficient_space``: the refusal
            # is an expected outcome, not a background download failure.
            return None
        except DownloadValidationError:
            # Already logged as ``download_validation_failed`` and the temp
            # files were cleaned up in download_track.
            return None
        except Exception as exc:  # noqa: BLE001 - a background task must not crash the service
            logger.warning(
                "background_download_failed",
                track_id=track_id,
                error=str(exc),
            )
            return None
        if mapping is not None and self._quality_upgrade_service is not None:
            try:
                await self._quality_upgrade_service.notify_download_completed(
                    mapping.provider, mapping.external_id
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - notification must not fail a download
                logger.warning(
                    "quality_upgrade_notify_failed",
                    provider=mapping.provider,
                    external_id=mapping.external_id,
                    error=str(exc) or type(exc).__name__,
                )
        return mapping

    async def aclose(self) -> None:
        """Cancel all background downloads and wait for them to finish."""
        tasks = list(self._background_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._background_tasks.clear()
        self._download_tasks.clear()
        self._downloads_in_flight.clear()
        self._active_temp_paths.clear()
        self._active_download_paths.clear()
        if self._lyrics_service is not None:
            await self._lyrics_service.aclose()

    def is_active_temp(self, path: Path) -> bool:
        """Return whether ``path`` is a temp file of an in-flight download."""
        return path in self._active_temp_paths

    def is_active_download(self, path: Path) -> bool:
        """Return whether ``path`` belongs to an in-flight download."""
        return path in self._active_temp_paths or path in self._active_download_paths

    def _enforce_download_quota(self, downloads_dir: Path) -> None:
        """Enforce ``download.max_total_bytes`` without ever failing a download."""
        try:
            settings = get_settings()
            max_total_bytes = settings.download.max_total_bytes
            if max_total_bytes <= 0:
                return
            DownloadQuotaSweeper(
                downloads_dir,
                max_total_bytes,
                is_protected=self.is_active_download,
                exclude_dir=Path(settings.download.persisted_dir),
            ).enforce()
        except Exception as exc:  # noqa: BLE001 - quota cleanup must not fail a download
            logger.warning(
                "download_quota_failed",
                path=str(downloads_dir),
                error=str(exc),
            )

    async def _resolve_local_file(self, local_path: str) -> Path | None:
        """Resolve local file path checking persisted_dir first, then downloads_dir."""
        settings = get_settings()
        # Check persisted_dir first (promoted tracks)
        persisted_path = Path(settings.download.persisted_dir) / local_path
        if persisted_path.exists():
            # Late heal: a .lrc sidecar may still sit in downloads_dir for a
            # track promoted by a build before patch29.
            try:
                stray_lrc = (
                    Path(settings.download.downloads_dir) / local_path
                ).with_suffix(".lrc")
                if stray_lrc.exists():
                    target_lrc = persisted_path.with_suffix(".lrc")
                    if not target_lrc.exists():
                        shutil.move(str(stray_lrc), str(target_lrc))
                        logger.info(
                            "promote_lyrics_moved_late",
                            local_path=local_path,
                            to=str(target_lrc),
                        )
                    else:
                        stray_lrc.unlink()
            except OSError as exc:
                logger.warning(
                    "promote_lyrics_move_failed",
                    local_path=local_path,
                    error=str(exc),
                )
            return persisted_path
        # Fallback to downloads_dir (tmp tracks)
        downloads_path = Path(settings.download.downloads_dir) / local_path
        if downloads_path.exists():
            return downloads_path
        return None

    async def _open_local_file(self, local_path: str) -> StreamHandle:
        """Open a local file for streaming with Range support."""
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

        # Determine content-type by extension
        suffix = full_path.suffix.lower()
        content_type = _CONTENT_TYPE_BY_SUFFIX.get(suffix, "application/octet-stream")
        stat_result = full_path.stat()
        content_length = stat_result.st_size

        async def file_iterator() -> AsyncIterator[bytes]:
            async with aiofiles.open(full_path, "rb") as f:
                while chunk := await f.read(8192):
                    yield chunk

        handle = StreamHandle(file_iterator(), content_type, content_length)
        handle.etag = (  # type: ignore[attr-defined]
            f'"{stat_result.st_size:x}-{stat_result.st_mtime_ns:x}"'
        )
        handle.last_modified = formatdate(  # type: ignore[attr-defined]
            stat_result.st_mtime, usegmt=True
        )
        return handle

    async def get_cover(self, cover_id: str) -> bytes | None:
        """Get cover art by ID, caching it on disk.

        Behavior:
        1. Cache hit (record + file on disk) — serve the bytes from the file.
        2. Record exists but the file does not — delete the record and ask the provider.
        3. Miss — query the provider, write the file and the record (with LRU eviction).
        4. `cover_cache_dir` is empty — proxy without caching.

        Canonical entity IDs (``artist:<id>``, ``album:<id>``, ``song:<id>``,
        ``track:<id>`` or ``playlist:<id>``) resolve to the entity's cover art
        ID before the provider is called. Raw cover art IDs pass through
        unchanged.

        Returns ``None`` when the provider has no cover for ``cover_id`` or
        the canonical entity does not exist or has no artwork.
        """
        try:
            provider, external_id, is_bare = self._resolve_provider_info(
                cover_id, strip_track_kind=False
            )
        except ValueError:
            logger.debug("cover_provider_not_found", cover_id=cover_id)
            return None

        settings = get_settings()
        cache_dir = settings.storage.cover_cache_dir
        if not cache_dir:
            return await self._fetch_cover(
                provider, external_id, cover_id=cover_id, is_bare=is_bare
            )

        url_hash = hashlib.sha256(cover_id.encode()).hexdigest()[:32]

        # Check the cover cache
        cached_path = await self._storage.cover_get(url_hash)
        if cached_path:
            path = Path(cached_path)
            if path.is_file():
                logger.debug(
                    "cache_hit",
                    provider=provider.id,
                    external_id=external_id,
                    cache="cover",
                )
                async with aiofiles.open(path, "rb") as f:
                    return await f.read()
            # No file — the record is stale
            await self._storage.cover_delete(url_hash)

        logger.debug(
            "cache_miss",
            provider=provider.id,
            external_id=external_id,
            cache="cover",
        )
        # Not in the cache — ask the provider(s)
        cover_bytes = await self._fetch_cover(
            provider, external_id, cover_id=cover_id, is_bare=is_bare
        )
        if cover_bytes is None:
            return None

        try:
            await self._store_cover(
                url_hash, cover_id, cover_bytes, Path(cache_dir), settings
            )
        except Exception as exc:  # noqa: BLE001 - the cache is not critical: serve the bytes as-is
            logger.warning(
                "cover_cache_write_failed",
                url_hash=url_hash,
                error=str(exc),
            )
        return cover_bytes

    async def _fetch_cover(
        self,
        provider: MusicProvider,
        external_id: str,
        *,
        cover_id: str,
        is_bare: bool,
    ) -> bytes | None:
        """Fetch artwork from one provider, or probe candidates for bare IDs."""
        if not is_bare:
            cover_target = await self._resolve_cover_target(provider, external_id)
            if cover_target is None:
                return None
            return cast(
                bytes | None,
                await call_provider(
                    self._registry, provider, "get_cover", cover_target
                ),
            )

        candidates = [provider, *fallback_providers(self._registry, provider)]
        first_error_envelope: bytes | None = None
        for candidate in candidates:
            try:
                cover_target = await self._resolve_cover_target(candidate, external_id)
                if cover_target is None:
                    continue
                fetched = cast(
                    bytes | None,
                    await call_provider(
                        self._registry, candidate, "get_cover", cover_target
                    ),
                )
            except Exception as exc:  # noqa: BLE001 - bare IDs probe every provider
                logger.debug(
                    "bare_id_probe_failed",
                    requested_id=cover_id,
                    provider=candidate.id,
                    operation="get_cover",
                    error=str(exc),
                )
                continue
            if fetched is None:
                continue
            if self._is_error_envelope(fetched):
                if first_error_envelope is None:
                    first_error_envelope = fetched
                continue
            if candidate is not provider:
                logger.debug(
                    "provider_resolved",
                    requested_id=cover_id,
                    provider=candidate.id,
                    default=False,
                    fallback=True,
                )
            return fetched
        return first_error_envelope

    @staticmethod
    def _is_error_envelope(data: bytes) -> bool:
        """Return whether provider bytes are a failed Subsonic JSON envelope."""
        if not data[:64].lstrip().startswith(b"{"):
            return False
        try:
            payload = json.loads(data)
        except (UnicodeDecodeError, ValueError):
            return False
        if not isinstance(payload, dict):
            return False
        body = payload.get("subsonic-response")
        return isinstance(body, dict) and body.get("status") == "failed"

    @staticmethod
    def _is_not_found(error: BaseException) -> bool:
        """Return whether a provider error means the requested entity is absent."""
        if getattr(error, "code", None) == 70:
            return True
        response = getattr(error, "response", None)
        return getattr(response, "status_code", None) in (404, 410)

    async def _resolve_cover_target(
        self, provider: MusicProvider, external_id: str
    ) -> str | None:
        """Resolve a canonical entity ID to the provider's cover art ID.

        ``artist:<id>``, ``album:<id>``, ``playlist:<id>`` and
        ``song:<id>``/``track:<id>`` are canonical Subshim entity IDs; their
        artwork ID comes from the entity's ``cover_url``. A canonical song
        lookup that misses or has no ``cover_url`` falls back to its
        kind-stripped external ID as raw artwork. Raw cover art IDs
        (``ar-...``, ``al-...``, ``mf-...``, ``pl-...``) pass through
        unchanged. Returns ``None`` when the entity does not exist or has no
        cover art.
        """
        kind, sep, raw_id = external_id.partition(":")
        if not sep or kind not in {"artist", "album", "playlist", "song", "track"}:
            return external_id

        try:
            if kind == "artist":
                artist = await call_provider(
                    self._registry, provider, "get_artist", raw_id
                )
                cover_url = cast(str | None, artist.cover_url if artist else None)
            elif kind == "album":
                album = await call_provider(
                    self._registry, provider, "get_album", raw_id
                )
                cover_url = cast(str | None, album.cover_url if album else None)
            elif kind == "playlist":
                playlist = await call_provider(
                    self._registry, provider, "get_playlist", raw_id
                )
                cover_url = cast(str | None, playlist.cover_url if playlist else None)
            else:
                track = await call_provider(
                    self._registry, provider, "get_track", raw_id
                )
                cover_url = cast(str | None, track.cover_url if track else None)
        except Exception as exc:  # noqa: BLE001 - missing entity becomes no artwork
            if not self._is_not_found(exc):
                raise
            logger.debug(
                "cover_entity_not_found",
                provider=provider.id,
                entity_type=kind,
                external_id=raw_id,
            )
            cover_url = None

        if cover_url:
            return cover_url.removeprefix(f"{provider.id}:")
        if kind in {"song", "track"}:
            return raw_id
        return None

    async def _tag_downloaded_file(
        self,
        provider: MusicProvider,
        external_id: str,
        final_path: Path,
        track: Track,
    ) -> bytes | None:
        """Write tags into the downloaded file; errors do not fail the download.

        ``lyrics`` embedding was removed from the download path
        (P2#17): the ``.lrc`` sidecar is written in the background instead.
        Returns the fetched cover bytes (when a cover was needed for embedding
        or the cover sidecar) so the caller can reuse them.
        """
        tagging: TaggingConfig = get_settings().tagging
        write_sidecar = tagging.write_cover_sidecar
        if not tagging.enabled and not write_sidecar:
            return None

        cover_bytes: bytes | None = None
        cover_ref = track.cover_url or external_id
        need_cover = (tagging.enabled and tagging.embed_cover) or write_sidecar
        if need_cover and cover_ref:
            try:
                fetched = await self.get_cover(f"{provider.id}:{cover_ref}")
            except Exception as exc:  # noqa: BLE001 - cover art is not critical
                logger.warning(
                    "cover_fetch_failed",
                    provider=provider.id,
                    external_id=external_id,
                    error=str(exc),
                )
            else:
                cover_bytes = fetched

        if tagging.enabled:
            try:
                apply_tags(
                    final_path,
                    track,
                    embed_cover=tagging.embed_cover,
                    cover_bytes=cover_bytes,
                    cover_max_size=tagging.cover_max_size,
                )
            except Exception as exc:  # noqa: BLE001 - tags must not fail the download
                logger.warning(
                    "tagging_failed",
                    provider=provider.id,
                    external_id=external_id,
                    path=str(final_path),
                    error=str(exc),
                )
        return cover_bytes

    async def _resolve_lyrics(
        self, final_path: Path, track: Track
    ) -> LyricsResult | None:
        """Fetch lyrics once and write the ``.lrc`` sidecar; never fail the download."""
        if self._lyrics_service is None:
            return None
        started = time.perf_counter()
        try:
            result = await self._lyrics_service.fetch(track)
        except Exception as exc:  # noqa: BLE001 — lyrics must never fail a download
            logger.warning(
                "lyrics_sidecar_write_failed",
                provider=track.provider,
                path=str(final_path),
                error=str(exc) or type(exc).__name__,
                duration_ms=round((time.perf_counter() - started) * 1000),
            )
            return None
        if result is None or not result.lines:
            return None
        try:
            sidecar_path = final_path.with_suffix(".lrc")
            tmp_path = sidecar_path.with_name(sidecar_path.name + ".tmp")
            try:
                async with aiofiles.open(
                    tmp_path, "w", encoding="utf-8", newline="\n"
                ) as sidecar:
                    await sidecar.write(render_lrc(result))
                os.replace(tmp_path, sidecar_path)
            except BaseException:
                with suppress(OSError):
                    tmp_path.unlink(missing_ok=True)
                raise
        except Exception as exc:  # noqa: BLE001 — lyrics must never fail a download
            logger.warning(
                "lyrics_sidecar_write_failed",
                provider=track.provider,
                path=str(final_path),
                error=str(exc) or type(exc).__name__,
                duration_ms=round((time.perf_counter() - started) * 1000),
            )
        return result

    async def _store_cover(
        self,
        url_hash: str,
        url: str,
        data: bytes,
        cache_dir: Path,
        settings: Settings,
    ) -> None:
        """Write a cover to disk, evicting LRU records when the limit is exceeded."""
        new_size = len(data)
        max_size = settings.storage.cover_cache_max_size
        # A single cover exceeds the limit — do not cache it at all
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
        """Download a track and save it locally, recording B9a metrics.

        Returns:
            TrackMapping with local_path, state, downloaded_quality, downloaded_at.
        """
        progress = _DownloadProgress()
        result = "failed"
        failure_reason: str | None = "other"
        metrics = get_metrics()
        try:
            mapping = await self._download_track_inner(
                track_id, quality=quality, progress=progress
            )
            if not progress.started:
                # A cached file returned before any provider/download work.
                return mapping
            result = "promoted"
            failure_reason = None
            return mapping
        except InsufficientSpaceError:
            result = "refused_space"
            failure_reason = "insufficient_space"
            raise
        except DownloadValidationError as exc:
            result = "validation_failed"
            failure_reason = {
                "empty": "validation_empty",
                "content_length_mismatch": "validation_content_length_mismatch",
            }.get(exc.reason, "other")
            progress.bytes_downloaded = max(
                progress.bytes_downloaded, exc.actual_bytes or 0
            )
            raise
        except asyncio.CancelledError:
            result = "cancelled"
            failure_reason = "cancelled"
            raise
        except CircuitOpenError:
            result = "failed"
            failure_reason = "circuit_open"
            raise
        except TimeoutError:
            result = "failed"
            failure_reason = "timeout"
            raise
        except OSError:
            result = "failed"
            failure_reason = "io"
            raise
        except Exception:
            result = "failed"
            failure_reason = "upstream_error"
            raise
        finally:
            if progress.started:
                try:
                    metrics.download_finished(
                        result=result,
                        bytes_downloaded=progress.bytes_downloaded,
                        failure_reason=failure_reason,
                    )
                except Exception:
                    logger.warning("download_metrics_update_failed", exc_info=True)

    async def _download_track_inner(
        self,
        track_id: str,
        *,
        quality: Quality | None = None,
        progress: _DownloadProgress,
    ) -> TrackMapping:
        """Download a track and save it locally.

        Returns:
            TrackMapping with local_path, state, downloaded_quality, downloaded_at.
        """
        settings = get_settings()
        provider, external_id = self._resolve_provider(track_id)

        # Check the cache first — if the file already exists, do not call the provider
        existing = await self._storage.get(provider.id, external_id)
        if existing and existing.local_path:
            full_path = await self._resolve_local_file(existing.local_path)
            if full_path is not None:
                return existing

        progress.started = True
        download_started = time.perf_counter()
        try:
            get_metrics().download_started()
        except Exception:
            logger.warning("download_metrics_update_failed", exc_info=True)

        # Fetch track metadata
        track = await call_provider(self._registry, provider, "get_track", external_id)
        if track is None:
            raise ValueError(f"Track not found: {track_id}")

        # Render the relative path from the template
        template_started = time.perf_counter()
        template = settings.path_template or "{artist}/{title}"
        rendered = PathTemplate(template).render(track)
        template_duration_ms = round((time.perf_counter() - template_started) * 1000, 1)

        # Download path. The suffix is provisional until the provider handle
        # is open: the free-space guard runs before opening a provider stream,
        # then the handle's container/content type decides the real suffix.
        downloads_dir = Path(settings.download.downloads_dir)
        provisional = rendered
        provisional_suffix = ".flac" if quality == Quality.LOSSLESS else ".mp3"
        if not str(provisional).endswith(provisional_suffix):
            provisional = provisional.with_suffix(provisional_suffix)
        if not _has_min_free_space(
            downloads_dir / str(provisional), settings.download.min_free_bytes
        ):
            raise InsufficientSpaceError(
                f"Insufficient free space for download in {downloads_dir}: "
                f"requires at least {settings.download.min_free_bytes} free bytes"
            )

        # Stream the download into a temporary .part file
        stream_handle = await call_provider(
            self._registry, provider, "open_stream", external_id, quality=quality
        )
        expected_bytes: int | None = getattr(stream_handle, "content_length", None)
        try:
            suffix = _download_suffix(stream_handle, quality)
            if not str(rendered).endswith(suffix):
                rendered = rendered.with_suffix(suffix)
            rel_path = str(rendered)
            final_path = downloads_dir / rel_path
            downloads_dir.mkdir(parents=True, exist_ok=True)
            final_path.parent.mkdir(parents=True, exist_ok=True)

            part_path = final_path.with_suffix(final_path.suffix + ".part")
            tag_path = final_path.with_name(
                final_path.stem + ".tagging" + final_path.suffix
            )

            # These temp paths belong to an active download: the orphan sweep
            # must never delete them even if older than the threshold.
            self._active_temp_paths.add(part_path)
            self._active_temp_paths.add(tag_path)

            def _release_temp_paths() -> None:
                self._active_temp_paths.discard(part_path)
                self._active_temp_paths.discard(tag_path)

            try:
                async with aiofiles.open(part_path, "wb") as f:
                    async for chunk in stream_handle:
                        await f.write(chunk)
                        progress.bytes_downloaded += len(chunk)
                reason, actual_bytes = _download_validation_reason(
                    part_path, expected_bytes
                )
                if reason is not None:
                    logger.warning(
                        "download_validation_failed",
                        provider=provider.id,
                        external_id=external_id,
                        target=str(final_path),
                        reason=reason,
                        expected_bytes=expected_bytes,
                        actual_bytes=actual_bytes,
                    )
                    raise DownloadValidationError(
                        reason,
                        expected_bytes=expected_bytes,
                        actual_bytes=actual_bytes,
                    )
            except BaseException:
                # A failed or invalid download must leave no temp files behind.
                _cleanup_download_temps(
                    (part_path, tag_path),
                    provider_id=provider.id,
                    external_id=external_id,
                )
                raise
        finally:
            await stream_handle.close()

        # Tagging rewrites the file in place (mutagen), so it must happen
        # before the file becomes visible at final_path: otherwise a stream
        # opened at the same time gets a stale Content-Length and shifted
        # bytes, and Range seeks stall in the player. The .tagging temp file
        # is never served - it is atomically moved into place only after
        # tagging completes.
        os.replace(part_path, tag_path)
        cover_bytes: bytes | None = None
        tagger_duration_ms = 0.0
        storage_duration_ms = 0.0
        self._active_download_paths.add(final_path)
        try:
            tagger_started = time.perf_counter()
            try:
                cover_bytes = await self._tag_downloaded_file(
                    provider,
                    external_id,
                    tag_path,
                    track,
                )
                os.replace(tag_path, final_path)
            finally:
                _release_temp_paths()
            tagger_duration_ms = round((time.perf_counter() - tagger_started) * 1000, 1)
            tagging = settings.tagging
            if tagging.write_cover_sidecar:
                await write_cover_sidecar(
                    final_path,
                    cover_bytes,
                    cover_max_size=tagging.cover_max_size,
                    provider=provider.id,
                    external_id=external_id,
                )

            # Record the facts of the file that was actually written (after
            # tagging rewrote it), not the provider's nominal quality claim.
            try:
                file_size: int | None = final_path.stat().st_size
            except OSError:
                file_size = None
            audio_info = read_audio_info(final_path)
            bitrate = (
                audio_info.bitrate
                if audio_info is not None and audio_info.bitrate is not None
                else track.bitrate
            )
            codec = (
                audio_info.codec
                if audio_info is not None and audio_info.codec
                else track.codec
            )

            # Save to the index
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
                file_size=file_size,
                bitrate=bitrate,
                codec=codec,
                downloaded_at=now,
                state=state,
                extra=track.extra,
            )
            storage_started = time.perf_counter()
            await self._storage.upsert(mapping)
            storage_duration_ms = round(
                (time.perf_counter() - storage_started) * 1000, 1
            )
            self._enforce_download_quota(downloads_dir)
        finally:
            self._active_download_paths.discard(final_path)

        logger.debug(
            "download_profile",
            provider=provider.id,
            external_id=external_id,
            duration_ms=round((time.perf_counter() - download_started) * 1000, 1),
            breakdown={
                "path_template": {"duration_ms": template_duration_ms},
                "tagger": {"duration_ms": tagger_duration_ms},
                "storage": {"duration_ms": storage_duration_ms},
            },
        )

        # Lyrics must not sit on the playback path: the .lrc sidecar is
        # written in the background, after the file is published and indexed.
        # A failure there never blocks upsert or streaming.
        lyrics_task = asyncio.create_task(
            self._resolve_lyrics(final_path, track),
            name=f"lyrics-{provider.id}:{external_id}",
        )
        self._background_tasks.add(lyrics_task)
        lyrics_task.add_done_callback(self._background_tasks.discard)
        return mapping
