"""Playlist sync: resolve provider playlists to local M3U8 files (ADR-0021).

Pull-only: a job fetches a provider playlist, resolves every entry to a local
file via the track index and renders/writes an extended M3U8 file. The output
M3U8 file is the source of truth for the previous sync; no separate state is
stored. Configuration and the CLI live outside this module; the background
auto-update loop in ``api.main`` calls ``run_auto_update_pass``. The module
takes explicit dependencies only and never reads global settings.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast

import aiofiles
import aiofiles.os
import structlog
from structlog.contextvars import bound_contextvars, get_contextvars

from subshim.adapters.m3u8 import parse_m3u8, path_line, render_m3u8, write_m3u8_atomic
from subshim.core.circuit_breaker import call_provider
from subshim.core.config import PlaylistEntryConfig, PlaylistSyncConfig, Settings
from subshim.core.models import Playlist
from subshim.core.provider import ProviderFeature, ProviderRegistry
from subshim.core.storage import TrackIndex, TrackMapping

logger = structlog.get_logger(__name__)


class PlaylistSyncError(RuntimeError):
    """A playlist sync job could not be computed or applied."""


@dataclass(frozen=True)
class PlaylistSyncJob:
    """One playlist to sync to an output M3U8 file.

    ``name`` is the job's display name; when empty, the service uses the
    provider playlist name instead. The service never generates a name: the
    CLI/configuration layer builds the job.
    """

    name: str
    provider: str
    playlist_id: str
    output: Path


def build_playlist_sync_job(entry: PlaylistEntryConfig) -> PlaylistSyncJob:
    """Build one sync job from a configured playlist entry."""
    return PlaylistSyncJob(
        name=entry.name,
        provider=entry.provider,
        playlist_id=entry.playlist_id,
        output=Path(entry.output),
    )


@dataclass(frozen=True)
class SyncEntry:
    """One provider playlist entry resolved against the local track index."""

    position: int
    external_id: str
    artist: str
    title: str
    duration_seconds: int | None
    local_path: Path | None


@dataclass(frozen=True)
class PlaylistDiff:
    """Difference between the freshly computed entries and the previous M3U8.

    ``added`` lists entries whose rendered path line was not in the previous
    file; ``removed`` lists previous path lines that no longer match an entry;
    ``moved`` lists entries present in both whose relative order changed;
    ``unchanged_count`` counts the entries present in both in the same
    relative order; ``missing_local`` lists playlist entries with no local file
    (they are not rendered).
    """

    added: list[SyncEntry]
    removed: list[str]
    moved: list[SyncEntry]
    unchanged_count: int
    missing_local: list[SyncEntry]


@dataclass(frozen=True)
class SyncResult:
    """Outcome of one sync run.

    ``total`` is the number of playlist entries, ``written`` is the number of
    entries in the rendered M3U8 (so ``written + missing_local == total``), and
    ``applied`` is True only when the file was actually written (apply mode
    and content changed). ``changed`` reports whether the rendered content
    differs from the existing file (or the file is absent).
    """

    job: PlaylistSyncJob
    total: int
    written: int
    missing_local: int
    diff: PlaylistDiff
    changed: bool
    applied: bool


@dataclass(frozen=True)
class AutoUpdateSummary:
    """Outcome of one background auto-update pass."""

    attempted: int
    failed: int
    changed: int
    trace_id: str


@dataclass(frozen=True)
class _SyncPlan:
    """Internal plan shared by compute and sync."""

    job: PlaylistSyncJob
    entries: list[SyncEntry]
    diff: PlaylistDiff
    rendered: str
    existing_text: str | None


def _playlist_lookup_id(provider_id: str, playlist_id: str) -> str:
    """Strip an optional composite ``<provider>:`` prefix from a playlist id."""
    return playlist_id.removeprefix(f"{provider_id}:")


async def _resolve_local_path(
    mapping: TrackMapping | None,
    roots: Mapping[str, Path] | None,
) -> Path | None:
    """Resolve a track index row to the local file path.

    The index stores ``local_path`` relative to the downloads or persisted
    library root. When ``roots`` is given (keys ``"downloads"`` and
    ``"persisted"``) the persisted root is preferred, matching the stream
    resolver and ADR-0015; a file present in neither root is missing. Without
    roots the index path is used as-is.
    """
    if mapping is None:
        return None
    raw = mapping.local_path.strip()
    if not raw:
        return None
    relative = Path(raw)
    if roots is None or relative.is_absolute():
        return relative
    candidates: list[Path] = []
    persisted = roots.get("persisted")
    downloads = roots.get("downloads")
    if persisted is not None:
        candidates.append(Path(persisted) / relative)
    if downloads is not None:
        candidates.append(Path(downloads) / relative)
    if not candidates:
        return relative
    for candidate in candidates:
        if await aiofiles.os.path.exists(candidate):
            return candidate
    return None


async def _fetch_playlist(
    job: PlaylistSyncJob, provider_registry: ProviderRegistry
) -> Playlist:
    """Fetch the playlist from the named provider with clear errors."""
    provider = provider_registry.get(job.provider)
    if provider is None:
        raise PlaylistSyncError(f"Unknown provider: {job.provider}")
    capabilities: frozenset[ProviderFeature] = (
        getattr(provider, "capabilities", None) or frozenset()
    )
    if ProviderFeature.PLAYLISTS not in capabilities:
        raise PlaylistSyncError(
            f"Provider {job.provider} does not support playlists: "
            f"capability {ProviderFeature.PLAYLISTS.value!r} is not declared"
        )
    playlist_id = _playlist_lookup_id(job.provider, job.playlist_id)
    try:
        playlist = cast(
            Playlist | None,
            await call_provider(
                provider_registry, provider, "get_playlist", playlist_id
            ),
        )
    except Exception as exc:
        raise PlaylistSyncError(
            f"Provider {job.provider} failed to fetch playlist {playlist_id!r}: {exc}"
        ) from exc
    if playlist is None:
        raise PlaylistSyncError(
            f"Playlist not found: {playlist_id!r} on provider {job.provider}"
        )
    return playlist


async def _build_entries(
    job: PlaylistSyncJob,
    playlist: Playlist,
    track_index: TrackIndex,
    roots: Mapping[str, Path] | None,
) -> list[SyncEntry]:
    """Build SyncEntry rows from a provider playlist in playlist order."""
    entries: list[SyncEntry] = []
    for position, track in enumerate(playlist.entries):
        external_id = track.id.removeprefix(f"{job.provider}:")
        mapping = await track_index.get(job.provider, external_id)
        local_path = await _resolve_local_path(mapping, roots)
        entries.append(
            SyncEntry(
                position=position,
                external_id=external_id,
                artist=track.artist,
                title=track.title,
                duration_seconds=track.duration_seconds,
                local_path=local_path,
            )
        )
    return entries


def _lcs_kept_current_indices(previous: list[str], current: list[str]) -> set[int]:
    """Return indices into ``current`` belonging to a longest common subsequence."""
    n, m = len(previous), len(current)
    if n == 0 or m == 0:
        return set()
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            if previous[i] == current[j]:
                dp[i][j] = dp[i + 1][j + 1] + 1
            else:
                dp[i][j] = max(dp[i + 1][j], dp[i][j + 1])
    kept: set[int] = set()
    i = j = 0
    while i < n and j < m:
        if previous[i] == current[j]:
            kept.add(j)
            i += 1
            j += 1
        elif dp[i][j + 1] >= dp[i + 1][j]:
            # Prefer marking the current entry as moved on ties: on a swap the
            # entry that moved earlier in the new order is the one reported.
            j += 1
        else:
            i += 1
    return kept


def _diff_entries(
    entries: list[SyncEntry],
    *,
    base_dir: Path | None,
    previous_lines: list[str],
) -> PlaylistDiff:
    """Compare the freshly computed entries with the previous M3U8 path lines."""
    missing_local = [entry for entry in entries if entry.local_path is None]
    current: list[tuple[SyncEntry, str]] = [
        (entry, path_line(entry.local_path, base_dir))
        for entry in entries
        if entry.local_path is not None
    ]

    previous_positions: dict[str, list[int]] = defaultdict(list)
    for index, line in enumerate(previous_lines):
        previous_positions[line].append(index)
    next_match: Counter[str] = Counter()
    matched_previous: set[int] = set()
    common_current: list[tuple[SyncEntry, str]] = []
    added: list[SyncEntry] = []
    for entry, line in current:
        positions = previous_positions.get(line, [])
        match_number = next_match[line]
        if match_number < len(positions):
            matched_previous.add(positions[match_number])
            next_match[line] += 1
            common_current.append((entry, line))
        else:
            added.append(entry)

    removed = [
        line
        for index, line in enumerate(previous_lines)
        if index not in matched_previous
    ]
    common_previous_lines = [
        line for index, line in enumerate(previous_lines) if index in matched_previous
    ]
    kept = _lcs_kept_current_indices(
        common_previous_lines, [line for _, line in common_current]
    )
    moved = [
        entry
        for index, (entry, _line) in enumerate(common_current)
        if index not in kept
    ]
    unchanged_count = len(common_current) - len(moved)

    return PlaylistDiff(
        added=added,
        removed=removed,
        moved=moved,
        unchanged_count=unchanged_count,
        missing_local=missing_local,
    )


async def _read_existing_m3u8(path: Path) -> str | None:
    """Read the existing output file, or None when it does not exist."""
    try:
        async with aiofiles.open(path, encoding="utf-8") as handle:
            return await handle.read()
    except FileNotFoundError:
        return None


async def _plan(
    job: PlaylistSyncJob,
    provider_registry: ProviderRegistry,
    track_index: TrackIndex,
    roots: Mapping[str, Path] | None,
) -> _SyncPlan:
    """Fetch, resolve, read the previous M3U8 and build the diff and output."""
    playlist = await _fetch_playlist(job, provider_registry)
    effective_job = replace(job, name=job.name or playlist.name)
    entries = await _build_entries(effective_job, playlist, track_index, roots)
    existing_text = await _read_existing_m3u8(effective_job.output)
    previous_lines = parse_m3u8(existing_text) if existing_text is not None else []
    base_dir = effective_job.output.parent
    diff = _diff_entries(entries, base_dir=base_dir, previous_lines=previous_lines)
    rendered = render_m3u8(entries, base_dir=base_dir)
    return _SyncPlan(
        job=effective_job,
        entries=entries,
        diff=diff,
        rendered=rendered,
        existing_text=existing_text,
    )


async def compute_playlist_sync(
    job: PlaylistSyncJob,
    provider_registry: ProviderRegistry,
    track_index: TrackIndex,
    *,
    roots: Mapping[str, Path] | None = None,
) -> tuple[list[SyncEntry], PlaylistDiff]:
    """Compute playlist entries and their diff against the existing M3U8.

    Fetches the playlist through the provider registry, resolves each entry
    via the track index and compares it with the currently rendered path lines
    from ``job.output``. No file writes happen.

    Args:
        job: The playlist sync job (provider, playlist id, output path).
        provider_registry: Registry used to look up the provider by name.
        track_index: Track index used to resolve entries to local files.
        roots: Optional mapping with ``"downloads"`` and ``"persisted"``
            library root directories, injected by the caller so this service
            does not read settings.

    Returns:
        The playlist entries in playlist order and the computed diff.

    Raises:
        PlaylistSyncError: Unknown provider, missing PLAYLISTS capability, or
            a missing/failed playlist fetch.
    """
    plan = await _plan(job, provider_registry, track_index, roots)
    return plan.entries, plan.diff


async def sync_playlist(
    job: PlaylistSyncJob,
    provider_registry: ProviderRegistry,
    track_index: TrackIndex,
    *,
    apply: bool,
    roots: Mapping[str, Path] | None = None,
) -> SyncResult:
    """Compute and optionally write one playlist sync.

    With ``apply=False`` the result is a dry run: nothing is written. With
    ``apply=True`` the M3U8 is written atomically when the content changed (or
    the file is absent).

    Raises:
        PlaylistSyncError: Unknown provider, missing PLAYLISTS capability, or
            a missing/failed playlist fetch.
    """
    started = time.perf_counter()
    logger.info(
        "playlist_sync_started",
        name=job.name,
        provider=job.provider,
        playlist_id=job.playlist_id,
        output=str(job.output),
        apply=apply,
    )
    try:
        plan = await _plan(job, provider_registry, track_index, roots)
        changed = plan.existing_text is None or plan.rendered != plan.existing_text
        applied = apply and changed
        if applied:
            await asyncio.to_thread(write_m3u8_atomic, plan.job.output, plan.rendered)
        total = len(plan.entries)
        missing_local = len(plan.diff.missing_local)
        result = SyncResult(
            job=plan.job,
            total=total,
            written=total - missing_local,
            missing_local=missing_local,
            diff=plan.diff,
            changed=changed,
            applied=applied,
        )
    except Exception as exc:
        logger.error(
            "playlist_sync_failed",
            name=job.name,
            provider=job.provider,
            playlist_id=job.playlist_id,
            error=str(exc) or type(exc).__name__,
            error_type=type(exc).__name__,
            duration_ms=round((time.perf_counter() - started) * 1000, 1),
        )
        raise
    logger.info(
        "playlist_sync_completed",
        name=result.job.name,
        provider=result.job.provider,
        playlist_id=result.job.playlist_id,
        total=result.total,
        written=result.written,
        missing_local=result.missing_local,
        added=len(result.diff.added),
        removed=len(result.diff.removed),
        moved=len(result.diff.moved),
        applied=result.applied,
        changed=result.changed,
        duration_ms=round((time.perf_counter() - started) * 1000, 1),
    )
    return result


def _resolve_trace_id() -> str:
    """Return the context trace id or generate a fresh one for this pass."""
    existing = get_contextvars().get("trace_id")
    if existing is not None and str(existing):
        return str(existing)
    return uuid.uuid4().hex


def _playlist_sync_config(
    settings: Settings | PlaylistSyncConfig,
) -> PlaylistSyncConfig:
    if isinstance(settings, PlaylistSyncConfig):
        return settings
    return settings.playlist_sync


def _configured_roots(
    settings: Settings | PlaylistSyncConfig,
) -> Mapping[str, Path] | None:
    if not isinstance(settings, Settings):
        return None
    return {
        "downloads": Path(settings.download.downloads_dir),
        "persisted": Path(settings.download.persisted_dir),
    }


async def run_auto_update_pass(
    settings: Settings | PlaylistSyncConfig,
    provider_registry: ProviderRegistry,
    track_index: TrackIndex,
    roots: Mapping[str, Path] | None = None,
) -> AutoUpdateSummary:
    """Sync every configured playlist once and summarise the pass.

    Each playlist is handled independently: failures are logged and counted
    without aborting the remaining playlists. The pass gets a generated trace
    id when the logging context does not already carry one, so every record of
    the pass shares it.

    Args:
        settings: Full settings or just the ``playlist_sync`` section.
        provider_registry: Registry used to look up the configured providers.
        track_index: Track index used to resolve entries to local files.
        roots: Optional library roots; derived from settings when omitted and
            full settings were passed.

    Returns:
        Counts of attempted, failed and changed playlists plus the pass trace
        id.
    """
    playlist_sync = _playlist_sync_config(settings)
    if roots is None:
        roots = _configured_roots(settings)

    trace_id = _resolve_trace_id()
    pass_started = time.perf_counter()
    attempted = 0
    failed = 0
    changed = 0

    with bound_contextvars(trace_id=trace_id):
        for entry in playlist_sync.playlists:
            attempted += 1
            job = build_playlist_sync_job(entry)
            started = time.perf_counter()
            logger.info(
                "playlist_sync_auto_update_started",
                playlist=entry.name,
                provider=entry.provider,
                playlist_id=entry.playlist_id,
                output=str(job.output),
                trace_id=trace_id,
            )
            try:
                result = await sync_playlist(
                    job,
                    provider_registry,
                    track_index,
                    apply=True,
                    roots=roots,
                )
            except Exception as exc:
                failed += 1
                logger.error(
                    "playlist_sync_auto_update_failed",
                    playlist=entry.name,
                    provider=entry.provider,
                    playlist_id=entry.playlist_id,
                    output=str(job.output),
                    error=str(exc) or type(exc).__name__,
                    error_type=type(exc).__name__,
                    duration_ms=round((time.perf_counter() - started) * 1000, 1),
                    trace_id=trace_id,
                )
                continue

            if result.changed:
                changed += 1
            logger.info(
                "playlist_sync_auto_update_completed",
                playlist=entry.name,
                provider=result.job.provider,
                playlist_id=entry.playlist_id,
                output=str(result.job.output),
                duration_ms=round((time.perf_counter() - started) * 1000, 1),
                changed=result.changed,
                applied=result.applied,
                added=len(result.diff.added),
                removed=len(result.diff.removed),
                moved=len(result.diff.moved),
                missing=result.missing_local,
                missing_local=result.missing_local,
                total=result.total,
                written=result.written,
                trace_id=trace_id,
            )

        logger.info(
            "playlist_sync_auto_update_summary",
            attempted=attempted,
            failed=failed,
            changed=changed,
            duration_ms=round((time.perf_counter() - pass_started) * 1000, 1),
            trace_id=trace_id,
        )

    return AutoUpdateSummary(
        attempted=attempted,
        failed=failed,
        changed=changed,
        trace_id=trace_id,
    )
