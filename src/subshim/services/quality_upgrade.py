"""Playback-triggered library quality upgrade (ADR-0038).

The service checks local library tracks against other providers using only the
frozen plugin API (free-text ``search`` and ``open_stream``), verifies all
matches locally, and reuses the existing upgrade fetch/replace units when a
strictly better stream is available. Every playback hook is asynchronous and
failure-isolated; the caller never waits for a check.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import aiofiles
import structlog

from subshim.core.circuit_breaker import call_provider
from subshim.core.config import Settings, get_settings
from subshim.core.models import Quality, Track, TrackMetadata
from subshim.core.provider import MusicProvider, ProviderFeature, ProviderRegistry
from subshim.core.quality import TrackQuality, quality_rank
from subshim.core.storage import TrackIndex, TrackMapping
from subshim.core.tagging import apply_tags, read_audio_info
from subshim.services.id_resolution import resolve_provider_id
from subshim.services.upgrade_apply import UpgradeCandidate, apply_candidate
from subshim.storage.sqlite_index import LibraryIndexStore

logger = structlog.get_logger()

_SEARCH_LIMIT = 10
_DURATION_TOLERANCE_SECONDS = 2

CoverFetcher = Callable[[str], Awaitable[bytes | None]]
IndexStoreFactory = Callable[[], LibraryIndexStore]
NowFactory = Callable[[], datetime]
SettingsGetter = Callable[[], Settings]
PrepareResult = tuple[int, str]


def normalize_isrc(value: object) -> str | None:
    """Normalize an ISRC for exact comparison; empty/absent becomes ``None``."""
    if not isinstance(value, str):
        return None
    normalized = value.strip().upper()
    return normalized or None


def normalize_mbid(value: object) -> str | None:
    """Normalize a MusicBrainz recording ID for exact comparison."""
    if not isinstance(value, str):
        return None
    normalized = value.strip().casefold()
    return normalized or None


def normalize_match_text(value: object) -> str | None:
    """Collapse whitespace and casefold text for fallback matching."""
    if not isinstance(value, str):
        return None
    normalized = " ".join(value.split()).casefold()
    return normalized or None


def normalize_text(value: object) -> str | None:
    """Alias for :func:`normalize_match_text`."""
    return normalize_match_text(value)


def _valid_bitrate(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value > 0 else None


def _valid_codec(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    codec = value.strip()
    return codec or None


def _valid_duration(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value > 0 else None


def _quality_from_named(value: object) -> TrackQuality | None:
    if isinstance(value, Quality):
        name = value.value
    elif isinstance(value, str):
        name = value
    else:
        return None
    if not name.strip():
        return None
    quality = TrackQuality.from_quality_name(name)
    if quality.rank() is None or encode_best_quality(quality) is None:
        return None
    return quality


def resolve_current_quality(mapping: TrackMapping) -> TrackQuality | None:
    """Quality of the local row from audio facts, then a recognized named value."""
    facts = TrackQuality(
        bitrate=_valid_bitrate(mapping.bitrate),
        codec=_valid_codec(mapping.codec),
    )
    if facts.rank() is not None:
        return facts
    return _quality_from_named(mapping.downloaded_quality)


def resolve_candidate_quality(track: Track) -> TrackQuality | None:
    """Usable candidate quality from facts, named quality, or ``extra.quality``."""
    facts = TrackQuality(
        bitrate=_valid_bitrate(track.bitrate),
        codec=_valid_codec(track.codec),
    )
    if facts.rank() is not None:
        if encode_best_quality(facts) is None:
            return None
        return facts
    named = _quality_from_named(track.downloaded_quality)
    if named is not None:
        return named
    extra = track.extra
    if isinstance(extra, dict):
        return _quality_from_named(extra.get("quality"))
    return None


def encode_best_quality(quality: TrackQuality) -> str | None:
    """Serialize a usable quality as ``<lowercase-codec>[:<bitrate-bps>]``."""
    codec = _valid_codec(quality.codec)
    if codec is None or quality.rank() is None:
        return None
    normalized_codec = codec.lower()
    if ":" in normalized_codec:
        return None
    bitrate = _valid_bitrate(quality.bitrate)
    if bitrate is not None:
        return f"{normalized_codec}:{bitrate}"
    return normalized_codec


def decode_best_quality(value: str | None) -> TrackQuality | None:
    """Parse a serialized ``best_quality`` descriptor back into a quality."""
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    codec_part, separator, bitrate_part = raw.partition(":")
    codec = _valid_codec(codec_part)
    if codec is None:
        return None
    codec = codec.lower()
    bitrate: int | None = None
    if separator:
        if not bitrate_part or ":" in bitrate_part:
            return None
        try:
            bitrate = int(bitrate_part)
        except ValueError:
            return None
        if bitrate <= 0:
            return None
    quality = TrackQuality(bitrate=bitrate, codec=codec)
    if quality.rank() is None:
        return None
    return quality


encode_quality = encode_best_quality
decode_quality = decode_best_quality


def effective_threshold(settings: Settings) -> str | None:
    """Return the configured upgrade threshold name, or ``None`` when unset/invalid."""
    cfg = settings.library.quality_upgrade
    raw = (
        cfg.min_quality if cfg.min_quality is not None else settings.library.min_quality
    )
    if not isinstance(raw, str):
        return None
    name = raw.strip().upper()
    if quality_rank(name) is None:
        return None
    return name


def build_isrc_quality_match(
    provider_id: str, external_id: str, isrc: str
) -> dict[str, Any]:
    """Build the stored ``quality_match`` object for an ISRC match."""
    return {
        "kind": "isrc",
        "provider": provider_id,
        "external_id": external_id,
        "isrc": normalize_isrc(isrc) or "",
    }


def build_musicbrainz_quality_match(
    provider_id: str,
    external_id: str,
    musicbrainz_trackid: str,
    *,
    isrc: str | None = None,
) -> dict[str, Any]:
    """Build the stored ``quality_match`` object for a MusicBrainz ID match."""
    match: dict[str, Any] = {
        "kind": "musicbrainz",
        "provider": provider_id,
        "external_id": external_id,
        "musicbrainz_trackid": normalize_mbid(musicbrainz_trackid) or "",
    }
    normalized_isrc = normalize_isrc(isrc)
    if normalized_isrc is not None:
        match["isrc"] = normalized_isrc
    return match


def build_title_artist_duration_quality_match(
    provider_id: str,
    external_id: str,
    title: str,
    artist: str,
    duration_seconds: int,
    candidate_duration_seconds: int,
) -> dict[str, Any]:
    """Build the stored ``quality_match`` object for the guarded fallback."""
    return {
        "kind": "title_artist_duration",
        "provider": provider_id,
        "external_id": external_id,
        "title": normalize_match_text(title) or "",
        "artist": normalize_match_text(artist) or "",
        "duration_seconds": duration_seconds,
        "candidate_duration_seconds": candidate_duration_seconds,
    }


build_isrc_match = build_isrc_quality_match
build_mbid_match = build_musicbrainz_quality_match
build_fallback_match = build_title_artist_duration_quality_match


@dataclass
class _CurrentSnapshot:
    """Current-track fields read from the row and optionally filled by ``get_track``."""

    title: str | None
    artist: str | None
    duration_seconds: int | None
    isrc: str | None
    bitrate: int | None
    codec: str | None
    musicbrainz_trackid: str | None = None


@dataclass(frozen=True)
class _MatchedCandidate:
    provider: MusicProvider
    external_id: str
    quality: TrackQuality
    match: dict[str, Any]


@dataclass
class _PreparedFacts:
    bitrate: int | None = None
    codec: str | None = None
    best_quality: str | None = None
    best_provider: str | None = None
    quality_match: dict[str, Any] | None = None
    file_size: int | None = None
    content_hash: str | None = None
    ready: bool = False


@dataclass
class _ApplyState:
    """Mutable state shared with the prepare closure during one apply attempt."""

    facts: _PreparedFacts = field(default_factory=_PreparedFacts)


def _isrc_conflict(current: str | None, candidate: str | None) -> bool:
    return current is not None and candidate is not None and current != candidate


def _has_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _snapshot_from_mapping(mapping: TrackMapping) -> _CurrentSnapshot:
    return _CurrentSnapshot(
        title=mapping.title if _has_text(mapping.title) else None,
        artist=mapping.artist if _has_text(mapping.artist) else None,
        duration_seconds=_valid_duration(mapping.duration_seconds),
        isrc=normalize_isrc(mapping.isrc),
        bitrate=_valid_bitrate(mapping.bitrate),
        codec=_valid_codec(mapping.codec),
    )


def _fill_snapshot(snapshot: _CurrentSnapshot, fetched: Track | None) -> None:
    if fetched is None:
        return
    if snapshot.title is None and _has_text(fetched.title):
        snapshot.title = fetched.title
    if snapshot.artist is None and _has_text(fetched.artist):
        snapshot.artist = fetched.artist
    if snapshot.duration_seconds is None:
        snapshot.duration_seconds = _valid_duration(fetched.duration_seconds)
    if snapshot.isrc is None:
        snapshot.isrc = normalize_isrc(fetched.isrc)
    if snapshot.musicbrainz_trackid is None:
        snapshot.musicbrainz_trackid = normalize_mbid(fetched.musicbrainz_trackid)


def _extract_external_id(provider: MusicProvider, hit: Track) -> str | None:
    raw_id = hit.id
    if not isinstance(raw_id, str):
        return None
    external_id = raw_id.removeprefix(f"{provider.id}:")
    return external_id or None


def _parse_artist_genres(raw: str | None) -> list[str] | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        parsed = None
    if isinstance(parsed, list):
        values = [str(item).strip() for item in parsed if str(item).strip()]
        return values or None
    if isinstance(parsed, str) and parsed.strip():
        return [parsed.strip()]
    values = [part.strip() for part in raw.split(",") if part.strip()]
    return values or None


def _audio_content_type_allowed(content_type: object) -> bool:
    if content_type is None:
        return True
    if not isinstance(content_type, str):
        return False
    media_type = content_type.split(";", 1)[0].strip().lower()
    if not media_type:
        return True
    if media_type.startswith("audio/"):
        return True
    return media_type in {"application/octet-stream", "binary/octet-stream"}


def _build_track_metadata(
    mapping: TrackMapping, snapshot: _CurrentSnapshot
) -> TrackMetadata:
    title = mapping.title if _has_text(mapping.title) else (snapshot.title or "")
    artist = mapping.artist if _has_text(mapping.artist) else (snapshot.artist or "")
    isrc = (
        mapping.isrc
        if _has_text(mapping.isrc)
        else (snapshot.isrc if _has_text(snapshot.isrc) else None)
    )
    duration = (
        mapping.duration_seconds
        if mapping.duration_seconds is not None
        else snapshot.duration_seconds
    )
    extra = dict(mapping.extra) if isinstance(mapping.extra, dict) else {}
    return TrackMetadata(
        title=title,
        artist=artist,
        album=mapping.album,
        album_artist=mapping.album_artist,
        duration_seconds=duration,
        track_number=mapping.track_number,
        disc_number=mapping.disc_number,
        year=mapping.year,
        genre=mapping.genre,
        artist_genres=_parse_artist_genres(mapping.artist_genres),
        isrc=isrc,
        explicit=mapping.explicit,
        cover_url=mapping.cover_url,
        musicbrainz_trackid=snapshot.musicbrainz_trackid,
        extra=extra,
    )


async def _hash_and_size(path: Path) -> tuple[int, str]:
    size = path.stat().st_size
    digest = hashlib.sha256()
    async with aiofiles.open(path, "rb") as handle:
        while chunk := await handle.read(1024 * 1024):
            digest.update(chunk)
    return size, digest.hexdigest()


class QualityUpgradeService:
    """Playback/batch-triggered quality upgrade checks for local tracks."""

    def __init__(
        self,
        provider_registry: ProviderRegistry,
        storage: TrackIndex,
        *,
        cover_fetcher: CoverFetcher | None = None,
        index_store_factory: IndexStoreFactory | None = None,
        now_factory: NowFactory | None = None,
        settings_getter: SettingsGetter | None = None,
    ) -> None:
        self._registry = provider_registry
        self._storage = storage
        self._cover_fetcher = cover_fetcher
        self._index_store_factory = index_store_factory
        self._now_factory: NowFactory = now_factory or (lambda: datetime.now(UTC))
        self._settings_getter: SettingsGetter = settings_getter or get_settings
        self._tasks: dict[str, asyncio.Task[None]] = {}

    def _settings(self) -> Settings:
        return self._settings_getter()

    def _now(self) -> datetime:
        now = self._now_factory()
        if now.tzinfo is None:
            return now.replace(tzinfo=UTC)
        return now.astimezone(UTC)

    def _timeout_for(self, provider_id: str) -> float | None:
        getter = getattr(self._registry, "timeout_for", None)
        if not callable(getter):
            return None
        try:
            value = getter(provider_id)
        except Exception:  # noqa: BLE001 - defensive against minimal registries
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return float(value)

    def _local_location(
        self, mapping: TrackMapping, settings: Settings
    ) -> tuple[str, str, Path] | None:
        local_path = mapping.local_path
        if not isinstance(local_path, str) or not local_path:
            return None
        persisted = Path(settings.download.persisted_dir) / local_path
        if persisted.is_file():
            return "persisted", local_path, persisted
        downloads = Path(settings.download.downloads_dir) / local_path
        if downloads.is_file():
            return "downloads", local_path, downloads
        return None

    async def trigger_after_playback(self, track_id: str) -> asyncio.Task[None] | None:
        """Schedule a background check for a played/downloaded track."""
        try:
            settings = self._settings()
            cfg = settings.library.quality_upgrade
            if not cfg.enabled or not cfg.on_playback:
                return None
            if effective_threshold(settings) is None:
                return None
            provider, external_id, _is_bare = resolve_provider_id(
                track_id, self._registry
            )
            return await self._schedule(provider.id, external_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - playback hook must never fail
            logger.warning(
                "quality_upgrade_trigger_failed",
                track_id=track_id,
                error=str(exc) or type(exc).__name__,
            )
            return None

    async def notify_download_completed(
        self, provider_id: str, external_id: str
    ) -> asyncio.Task[None] | None:
        """Schedule a check once a new background download is indexed."""
        try:
            settings = self._settings()
            cfg = settings.library.quality_upgrade
            if not cfg.enabled or not cfg.on_playback:
                return None
            if effective_threshold(settings) is None:
                return None
            return await self._schedule(provider_id, external_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - download completion must not fail
            logger.warning(
                "quality_upgrade_notify_failed",
                provider=provider_id,
                external_id=external_id,
                error=str(exc) or type(exc).__name__,
            )
            return None

    async def _schedule(
        self, provider_id: str, external_id: str
    ) -> asyncio.Task[None] | None:
        key = f"{provider_id}:{external_id}"
        existing = self._tasks.get(key)
        if existing is not None and not existing.done():
            return existing

        settings = self._settings()
        cfg = settings.library.quality_upgrade
        if not cfg.enabled or effective_threshold(settings) is None:
            return None
        mapping = await self._storage.get(provider_id, external_id)
        if mapping is None:
            return None
        if self._local_location(mapping, settings) is None:
            return None

        # Re-check after the await so concurrent callers share one task.
        existing = self._tasks.get(key)
        if existing is not None and not existing.done():
            return existing
        task = asyncio.create_task(
            self._run_check_task(provider_id, external_id),
            name=f"quality-upgrade-{key}",
        )
        self._tasks[key] = task
        task.add_done_callback(partial(self._on_task_done, key))
        return task

    def _on_task_done(self, key: str, task: asyncio.Task[None]) -> None:
        if self._tasks.get(key) is task:
            self._tasks.pop(key, None)

    async def _run_check_task(self, provider_id: str, external_id: str) -> None:
        try:
            await self.check_track(provider_id, external_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - background task isolation
            logger.warning(
                "quality_upgrade_task_failed",
                provider=provider_id,
                external_id=external_id,
                error=str(exc) or type(exc).__name__,
            )

    async def wait_idle(self) -> None:
        """Wait for all currently scheduled checks to finish."""
        while True:
            pending = [task for task in list(self._tasks.values()) if not task.done()]
            if not pending:
                return
            await asyncio.gather(*pending, return_exceptions=True)

    async def aclose(self) -> None:
        """Cancel and await all scheduled checks."""
        tasks = list(self._tasks.values())
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()

    async def check_track(self, provider_id: str, external_id: str) -> bool:
        """Run one TTL-gated quality check.

        Returns ``True`` when this call claimed the track (including failed
        checks after the claim), and ``False`` when the check was skipped.
        """
        claimed = False
        try:
            settings = self._settings()
            if not settings.library.quality_upgrade.enabled:
                return False
            threshold_name = effective_threshold(settings)
            if threshold_name is None:
                return False
            threshold_rank = quality_rank(threshold_name)
            if threshold_rank is None:
                return False

            mapping = await self._storage.get(provider_id, external_id)
            if mapping is None:
                return False
            location = self._local_location(mapping, settings)
            if location is None:
                return False
            library_root, local_path, _full_path = location

            now = self._now()
            cutoff = (
                now - timedelta(days=settings.library.quality_upgrade.ttl_days)
            ).isoformat()
            current_quality = resolve_current_quality(mapping)

            claimed = await self._storage.claim_quality_check(
                provider_id,
                external_id,
                now=now.isoformat(),
                cutoff=cutoff,
            )
            if not claimed:
                return False

            if current_quality is None:
                await self._storage.update_quality_result(
                    provider_id,
                    external_id,
                    best_quality=None,
                    best_provider=None,
                    quality_match=None,
                )
                return True

            snapshot = _snapshot_from_mapping(mapping)
            matches = await self._collect_matches(
                provider_id, external_id, snapshot, settings
            )
            best: _MatchedCandidate | None = None
            best_rank: tuple[int, int] | None = None
            for candidate in matches:
                rank = candidate.quality.rank()
                if rank is None:
                    continue
                if best_rank is None or rank > best_rank:
                    best = candidate
                    best_rank = rank

            best_quality = (
                encode_best_quality(best.quality) if best is not None else None
            )
            if best_quality is None:
                best = None
                best_rank = None

            current_rank = current_quality.rank()
            should_apply = (
                best is not None
                and best_rank is not None
                and current_rank is not None
                and best_rank > current_rank
                and best_rank >= threshold_rank
            )
            if should_apply and best is not None and current_rank is not None:
                applied = await self._apply_best(
                    mapping=mapping,
                    provider_id=provider_id,
                    external_id=external_id,
                    library_root=library_root,
                    local_path=local_path,
                    candidate=best,
                    snapshot=snapshot,
                    settings=settings,
                    current_rank=current_rank,
                    threshold_rank=threshold_rank,
                )
                if applied:
                    return True

            await self._storage.update_quality_result(
                provider_id,
                external_id,
                best_quality=best_quality,
                best_provider=best.provider.id if best is not None else None,
                quality_match=best.match if best is not None else None,
            )
            return True
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - failure must not escape a check
            logger.warning(
                "quality_upgrade_check_failed",
                provider=provider_id,
                external_id=external_id,
                error=str(exc) or type(exc).__name__,
            )
            return claimed

    def _participants(self, own_provider_id: str) -> list[MusicProvider]:
        providers = list(self._registry.all())
        if not providers:
            return []
        search_ids = {provider.id for provider in self._registry.search_targets()}
        default = self._registry.get_default()
        default_id = default.id if default is not None else None
        participants: list[MusicProvider] = []
        for provider in providers:
            if provider.id == own_provider_id:
                continue
            capabilities = getattr(provider, "capabilities", None) or frozenset()
            if ProviderFeature.SEARCH not in capabilities:
                continue
            if ProviderFeature.STREAM not in capabilities:
                continue
            if provider.id in search_ids or provider.id == default_id:
                participants.append(provider)
        return participants

    async def _fetch_current_track(
        self, provider_id: str, external_id: str
    ) -> Track | None:
        provider = self._registry.get(provider_id)
        if provider is None:
            return None
        try:
            fetched = await call_provider(
                self._registry,
                provider,
                "get_track",
                external_id,
                timeout=self._timeout_for(provider_id),
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - skip phases needing get_track
            logger.warning(
                "quality_upgrade_current_get_track_failed",
                provider=provider_id,
                external_id=external_id,
                error=str(exc) or type(exc).__name__,
            )
            return None
        if isinstance(fetched, Track):
            return fetched
        return None

    async def _search_participant(
        self,
        provider: MusicProvider,
        query: str,
        *,
        provider_id: str,
        external_id: str,
        phase: str,
    ) -> list[Track]:
        try:
            result = await call_provider(
                self._registry,
                provider,
                "search",
                query,
                limit=_SEARCH_LIMIT,
                timeout=self._timeout_for(provider.id),
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - isolate one provider failure
            logger.warning(
                "quality_upgrade_search_failed",
                provider=provider_id,
                external_id=external_id,
                candidate_provider=provider.id,
                phase=phase,
                error=str(exc) or type(exc).__name__,
            )
            return []
        if result is None:
            return []
        if isinstance(result, list):
            raw_hits = result
        elif isinstance(result, tuple):
            raw_hits = list(result)
        else:
            return []
        return [hit for hit in raw_hits if isinstance(hit, Track)]

    async def _collect_matches(
        self,
        provider_id: str,
        external_id: str,
        snapshot: _CurrentSnapshot,
        settings: Settings,
    ) -> list[_MatchedCandidate]:
        participants = self._participants(provider_id)
        matches: list[_MatchedCandidate] = []
        fetched_attempted = False

        async def fetch_and_fill() -> None:
            nonlocal fetched_attempted
            if fetched_attempted:
                return
            fetched_attempted = True
            fetched = await self._fetch_current_track(provider_id, external_id)
            _fill_snapshot(snapshot, fetched)

        if snapshot.isrc is None:
            await fetch_and_fill()

        phase1_found = False
        if snapshot.isrc is not None:
            for provider in participants:
                hits = await self._search_participant(
                    provider,
                    snapshot.isrc,
                    provider_id=provider_id,
                    external_id=external_id,
                    phase="isrc",
                )
                for hit in hits:
                    candidate_external_id = _extract_external_id(provider, hit)
                    if candidate_external_id is None:
                        continue
                    candidate_isrc = normalize_isrc(hit.isrc)
                    if candidate_isrc is None or candidate_isrc != snapshot.isrc:
                        continue
                    phase1_found = True
                    quality = resolve_candidate_quality(hit)
                    if quality is None:
                        continue
                    matches.append(
                        _MatchedCandidate(
                            provider=provider,
                            external_id=candidate_external_id,
                            quality=quality,
                            match=build_isrc_quality_match(
                                provider.id,
                                candidate_external_id,
                                snapshot.isrc,
                            ),
                        )
                    )

        phase2_found = False
        if not phase1_found:
            await fetch_and_fill()
            if snapshot.musicbrainz_trackid is not None:
                for provider in participants:
                    hits = await self._search_participant(
                        provider,
                        snapshot.musicbrainz_trackid,
                        provider_id=provider_id,
                        external_id=external_id,
                        phase="musicbrainz",
                    )
                    for hit in hits:
                        candidate_external_id = _extract_external_id(provider, hit)
                        if candidate_external_id is None:
                            continue
                        candidate_mbid = normalize_mbid(hit.musicbrainz_trackid)
                        if (
                            candidate_mbid is None
                            or candidate_mbid != snapshot.musicbrainz_trackid
                        ):
                            continue
                        if _isrc_conflict(snapshot.isrc, normalize_isrc(hit.isrc)):
                            continue
                        phase2_found = True
                        quality = resolve_candidate_quality(hit)
                        if quality is None:
                            continue
                        matches.append(
                            _MatchedCandidate(
                                provider=provider,
                                external_id=candidate_external_id,
                                quality=quality,
                                match=build_musicbrainz_quality_match(
                                    provider.id,
                                    candidate_external_id,
                                    snapshot.musicbrainz_trackid,
                                    isrc=snapshot.isrc,
                                ),
                            )
                        )

        if (
            settings.library.quality_upgrade.match_mode == "exact+fallback"
            and not phase1_found
            and not phase2_found
        ):
            if (
                snapshot.title is None
                or snapshot.artist is None
                or snapshot.duration_seconds is None
            ):
                await fetch_and_fill()
            normalized_title = normalize_match_text(snapshot.title)
            normalized_artist = normalize_match_text(snapshot.artist)
            current_duration = _valid_duration(snapshot.duration_seconds)
            if (
                normalized_title is not None
                and normalized_artist is not None
                and current_duration is not None
            ):
                query = f"{snapshot.artist or ''} {snapshot.title or ''}".strip()
                for provider in participants:
                    hits = await self._search_participant(
                        provider,
                        query,
                        provider_id=provider_id,
                        external_id=external_id,
                        phase="title_artist_duration",
                    )
                    for hit in hits:
                        candidate_external_id = _extract_external_id(provider, hit)
                        if candidate_external_id is None:
                            continue
                        if (
                            normalize_match_text(hit.title) != normalized_title
                            or normalize_match_text(hit.artist) != normalized_artist
                        ):
                            continue
                        candidate_duration = _valid_duration(hit.duration_seconds)
                        if candidate_duration is None:
                            continue
                        if (
                            abs(current_duration - candidate_duration)
                            > _DURATION_TOLERANCE_SECONDS
                        ):
                            continue
                        if _isrc_conflict(snapshot.isrc, normalize_isrc(hit.isrc)):
                            continue
                        quality = resolve_candidate_quality(hit)
                        if quality is None:
                            continue
                        matches.append(
                            _MatchedCandidate(
                                provider=provider,
                                external_id=candidate_external_id,
                                quality=quality,
                                match=build_title_artist_duration_quality_match(
                                    provider.id,
                                    candidate_external_id,
                                    snapshot.title or "",
                                    snapshot.artist or "",
                                    current_duration,
                                    candidate_duration,
                                ),
                            )
                        )

        return matches

    async def _apply_best(
        self,
        *,
        mapping: TrackMapping,
        provider_id: str,
        external_id: str,
        library_root: str,
        local_path: str,
        candidate: _MatchedCandidate,
        snapshot: _CurrentSnapshot,
        settings: Settings,
        current_rank: tuple[int, int],
        threshold_rank: tuple[int, int],
    ) -> bool:
        try:
            if self._index_store_factory is not None:
                index_store = self._index_store_factory()
            else:
                index_db = (
                    Path(settings.storage.sqlite_path).parent / "library-index.db"
                )
                index_store = LibraryIndexStore(index_db)
        except Exception as exc:  # noqa: BLE001 - apply setup failure is isolated
            logger.warning(
                "quality_upgrade_index_setup_failed",
                provider=provider_id,
                external_id=external_id,
                candidate_provider=candidate.provider.id,
                candidate_external_id=candidate.external_id,
                error=str(exc) or type(exc).__name__,
            )
            return False

        state = _ApplyState()

        async def prepare(part_path: Path, content_type: str | None) -> PrepareResult:
            if not _audio_content_type_allowed(content_type):
                raise ValueError(
                    f"unsupported candidate content_type: {content_type!r}"
                )
            tagging = settings.tagging
            if tagging.enabled:
                metadata = _build_track_metadata(mapping, snapshot)
                cover_bytes: bytes | None = None
                if tagging.embed_cover and self._cover_fetcher is not None:
                    cover_ref = mapping.cover_url or mapping.external_id
                    if cover_ref:
                        cover_id = (
                            cover_ref
                            if cover_ref.startswith(f"{mapping.provider}:")
                            else f"{mapping.provider}:{cover_ref}"
                        )
                        try:
                            cover_bytes = await self._cover_fetcher(cover_id)
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:  # noqa: BLE001 - cover is optional
                            logger.warning(
                                "quality_upgrade_cover_fetch_failed",
                                provider=provider_id,
                                external_id=external_id,
                                cover_id=cover_id,
                                error=str(exc) or type(exc).__name__,
                            )
                            cover_bytes = None
                apply_tags(
                    part_path,
                    metadata,
                    embed_cover=tagging.embed_cover,
                    cover_bytes=cover_bytes,
                    cover_max_size=tagging.cover_max_size,
                )

            info = read_audio_info(part_path)
            if info is None:
                raise ValueError("audio probe failed for candidate temp file")
            bitrate = _valid_bitrate(info.bitrate)
            codec = _valid_codec(info.codec)
            actual_quality = TrackQuality(bitrate=bitrate, codec=codec)
            actual_rank = actual_quality.rank()
            encoded = encode_best_quality(actual_quality)
            if actual_rank is None or encoded is None:
                raise ValueError("candidate audio quality could not be established")
            if actual_rank <= current_rank:
                raise ValueError(
                    "candidate audio quality is not strictly better than current"
                )
            if actual_rank < threshold_rank:
                raise ValueError("candidate audio quality is below threshold")

            size, content_hash = await _hash_and_size(part_path)
            state.facts.bitrate = bitrate
            state.facts.codec = codec
            state.facts.best_quality = encoded
            state.facts.best_provider = candidate.provider.id
            state.facts.quality_match = candidate.match
            state.facts.file_size = size
            state.facts.content_hash = content_hash
            state.facts.ready = True
            return size, content_hash

        try:
            try:
                await index_store.initialize()
            except Exception as exc:  # noqa: BLE001 - isolated apply setup failure
                logger.warning(
                    "quality_upgrade_index_init_failed",
                    provider=provider_id,
                    external_id=external_id,
                    candidate_provider=candidate.provider.id,
                    candidate_external_id=candidate.external_id,
                    error=str(exc) or type(exc).__name__,
                )
                return False

            try:
                await apply_candidate(
                    UpgradeCandidate(
                        library_root=library_root,
                        library_local_path=local_path,
                        provider=candidate.provider,
                        provider_track_id=candidate.external_id,
                    ),
                    index_store=index_store,
                    registry=self._registry,
                    prepare=prepare,
                    non_clobbering_trash=True,
                    trash_mtime=time.time(),
                    atomic_replace=True,
                    quality_hint=Quality.LOSSLESS,
                    preserve_part_suffix=True,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - apply failure keeps old file
                rollback = getattr(exc, "rollback", None)
                stranded_at: object = None
                if rollback is not None and not getattr(rollback, "old_restored", True):
                    stranded_at = getattr(rollback, "stranded_at", None)
                logger.warning(
                    "quality_upgrade_apply_failed",
                    provider=provider_id,
                    external_id=external_id,
                    candidate_provider=candidate.provider.id,
                    candidate_external_id=candidate.external_id,
                    local_path=local_path,
                    error=str(exc) or type(exc).__name__,
                    stranded_at=str(stranded_at) if stranded_at is not None else None,
                )
                return False

            if not state.facts.ready:
                logger.warning(
                    "quality_upgrade_prepare_missing",
                    provider=provider_id,
                    external_id=external_id,
                    candidate_provider=candidate.provider.id,
                    candidate_external_id=candidate.external_id,
                )
                return True

            try:
                await self._storage.update_quality_after_replace(
                    provider_id,
                    external_id,
                    content_hash=state.facts.content_hash,
                    file_size=state.facts.file_size,
                    bitrate=state.facts.bitrate,
                    codec=state.facts.codec,
                    quality_checked_at=self._now().isoformat(),
                    best_quality=state.facts.best_quality,
                    best_provider=state.facts.best_provider,
                    quality_match=state.facts.quality_match,
                )
            except Exception as exc:  # noqa: BLE001 - file is already valid
                logger.warning(
                    "quality_upgrade_metadata_update_failed",
                    provider=provider_id,
                    external_id=external_id,
                    candidate_provider=candidate.provider.id,
                    candidate_external_id=candidate.external_id,
                    error=str(exc) or type(exc).__name__,
                )
            return True
        finally:
            try:
                await index_store.close()
            except Exception as exc:  # noqa: BLE001 - never undo a finished swap
                logger.warning(
                    "quality_upgrade_index_close_failed",
                    provider=provider_id,
                    external_id=external_id,
                    error=str(exc) or type(exc).__name__,
                )
