"""Tests for playback-triggered quality upgrade (ADR-0038 item 369)."""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import AsyncGenerator, AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar, cast

import pytest
import yaml
from pydantic import ValidationError
from structlog.testing import capture_logs

import subshim.services.quality_upgrade as quality_module
from subshim.core.config import (
    LibraryConfig,
    QualityUpgradeConfig,
    Settings,
    load_config,
)
from subshim.core.models import (
    Album,
    Artist,
    Quality,
    StreamHandle,
    Track,
)
from subshim.core.provider import MusicProvider, ProviderFeature, ProviderRegistry
from subshim.core.quality import TrackQuality
from subshim.core.storage import TrackIndex, TrackMapping
from subshim.services.quality_upgrade import (
    QualityUpgradeService,
    build_isrc_quality_match,
    build_musicbrainz_quality_match,
    build_title_artist_duration_quality_match,
    decode_best_quality,
    effective_threshold,
    encode_best_quality,
    normalize_isrc,
    normalize_match_text,
    normalize_mbid,
    normalize_text,
    resolve_candidate_quality,
    resolve_current_quality,
)
from subshim.storage.sqlite import SQLiteTrackIndex

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)


class FakeProvider(MusicProvider):
    id = "fake"
    name = "Fake"
    capabilities: ClassVar[frozenset[ProviderFeature]] = frozenset(
        {
            ProviderFeature.SEARCH,
            ProviderFeature.STREAM,
            ProviderFeature.GET_TRACK,
        }
    )

    def __init__(
        self,
        *,
        tracks: list[Track] | None = None,
        search_map: dict[str, list[Track]] | None = None,
        get_track_result: Track | None = None,
        get_track_map: dict[str, Track] | None = None,
        search_error: Exception | None = None,
        get_track_error: Exception | None = None,
        search_gate: asyncio.Event | None = None,
        chunks: list[bytes] | None = None,
        content_type: str = "audio/flac",
        declared: int | None = None,
    ) -> None:
        self._tracks = tracks or []
        self._search_map = search_map
        self._get_track_result = get_track_result
        self._get_track_map = get_track_map
        self._search_error = search_error
        self._get_track_error = get_track_error
        self._search_gate = search_gate
        self._chunks = chunks or [b"new-bytes"]
        self._content_type = content_type
        self._declared = declared
        self.search_calls: list[tuple[str, int]] = []
        self.get_track_calls: list[str] = []
        self.open_calls: list[tuple[str, Quality | None]] = []
        self.search_started = asyncio.Event()

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        self.search_calls.append((query, limit))
        self.search_started.set()
        if self._search_gate is not None:
            await self._search_gate.wait()
        if self._search_error is not None:
            raise self._search_error
        if self._search_map is not None:
            return list(self._search_map.get(query, []))
        return list(self._tracks)

    async def get_track(self, track_id: str) -> Track | None:
        self.get_track_calls.append(track_id)
        if self._get_track_error is not None:
            raise self._get_track_error
        if self._get_track_map is not None:
            return self._get_track_map.get(track_id)
        return self._get_track_result

    async def get_album(self, album_id: str) -> Album | None:
        return None

    async def get_artist(self, artist_id: str) -> Artist | None:
        return None

    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        self.open_calls.append((track_id, quality))

        async def gen() -> AsyncIterator[bytes]:
            for chunk in self._chunks:
                yield chunk

        return StreamHandle(gen(), self._content_type, self._declared)


class NoSearchProvider(FakeProvider):
    capabilities: ClassVar[frozenset[ProviderFeature]] = frozenset(
        {ProviderFeature.STREAM, ProviderFeature.GET_TRACK}
    )


class NoStreamProvider(FakeProvider):
    capabilities: ClassVar[frozenset[ProviderFeature]] = frozenset(
        {ProviderFeature.SEARCH, ProviderFeature.GET_TRACK}
    )


class FakeIndexStore:
    def __init__(self) -> None:
        self.initialized = 0
        self.closed = 0

    async def initialize(self) -> None:
        self.initialized += 1

    async def close(self) -> None:
        self.closed += 1


def _provider(
    provider_id: str,
    *,
    base: type[FakeProvider] = FakeProvider,
    **kwargs: Any,
) -> FakeProvider:
    cls = type(provider_id, (base,), {"id": provider_id, "name": provider_id})
    return cast(FakeProvider, cls(**kwargs))


def _track(
    provider: str,
    external_id: str,
    *,
    title: str = "Song",
    artist: str = "Artist",
    duration: int | None = 200,
    isrc: str | None = None,
    mbid: str | None = None,
    bitrate: int | None = None,
    codec: str | None = None,
    named_quality: str | None = None,
) -> Track:
    extra: dict[str, Any] = {}
    if named_quality is not None:
        extra["quality"] = named_quality
    return Track(
        id=f"{provider}:{external_id}",
        provider=provider,
        title=title,
        artist=artist,
        duration_seconds=duration,
        isrc=isrc,
        musicbrainz_trackid=mbid,
        bitrate=bitrate,
        codec=codec,
        extra=extra,
    )


def _base_config_data(
    tmp_path: Path,
    *,
    library: dict[str, Any] | None = None,
    tagging: dict[str, Any] | None = None,
) -> dict[str, Any]:
    downloads = tmp_path / "downloads"
    persisted = tmp_path / "persisted"
    downloads.mkdir(exist_ok=True)
    persisted.mkdir(exist_ok=True)
    data: dict[str, Any] = {
        "upstreams": [
            {"name": "test", "type": "local", "default": True, "priority": 10}
        ],
        "clients": [{"username": "u", "password": "p"}],
        "download": {
            "downloads_dir": str(downloads),
            "persisted_dir": str(persisted),
        },
        "storage": {"sqlite_path": str(tmp_path / "state.db")},
    }
    if library is not None:
        data["library"] = library
    if tagging is not None:
        data["tagging"] = tagging
    return data


def _write_config(
    tmp_path: Path,
    data: dict[str, Any],
    *,
    name: str = "config.yaml",
) -> Path:
    path = tmp_path / name
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def _configure(
    tmp_path: Path,
    *,
    library: dict[str, Any] | None = None,
    tagging: dict[str, Any] | None = None,
) -> Settings:
    path = _write_config(
        tmp_path, _base_config_data(tmp_path, library=library, tagging=tagging)
    )
    return load_config(path)


def _enabled_library(
    *,
    match_mode: str = "exact",
    on_playback: bool = True,
    min_quality: str | None = "MP3_320",
    upgrade_min_quality: str | None = None,
    ttl_days: int = 30,
) -> dict[str, Any]:
    upgrade: dict[str, Any] = {
        "enabled": True,
        "on_playback": on_playback,
        "match_mode": match_mode,
        "ttl_days": ttl_days,
    }
    if upgrade_min_quality is not None:
        upgrade["min_quality"] = upgrade_min_quality
    return {"min_quality": min_quality, "quality_upgrade": upgrade}


def _registry(
    *providers: FakeProvider,
    default: FakeProvider | None = None,
    search_targets: dict[str, bool] | None = None,
    timeouts: dict[str, float | None] | None = None,
) -> ProviderRegistry:
    registry = ProviderRegistry()
    default_provider = default if default is not None else providers[0]
    for provider in providers:
        registry.register(
            provider,
            default=provider is default_provider,
            search_target=(search_targets or {}).get(provider.id, True),
            timeout=(timeouts or {}).get(provider.id),
        )
    return registry


@pytest.fixture
async def storage(tmp_path: Path) -> AsyncGenerator[SQLiteTrackIndex, None]:
    index = SQLiteTrackIndex(str(tmp_path / "state.db"))
    await index.initialize()
    try:
        yield index
    finally:
        await index.close()


async def _seed(
    storage: SQLiteTrackIndex,
    tmp_path: Path,
    *,
    provider: str = "yandex",
    external_id: str = "1",
    local_path: str = "Artist/Track.mp3",
    root: str = "downloads",
    content: bytes = b"old-bytes",
    write_file: bool = True,
    **overrides: Any,
) -> TrackMapping:
    path = tmp_path / root / local_path
    if write_file:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    fields: dict[str, Any] = {
        "provider": provider,
        "external_id": external_id,
        "local_path": local_path,
        "title": "Stored Song",
        "artist": "Stored Artist",
        "duration_seconds": 200,
        "downloaded_quality": "unknown",
        "downloaded_at": "2026-01-01T00:00:00Z",
        "bitrate": 128000,
        "codec": "mp3",
    }
    fields.update(overrides)
    mapping = TrackMapping(**fields)
    await storage.upsert(mapping)
    return mapping


def _service(
    registry: ProviderRegistry,
    storage: SQLiteTrackIndex,
    settings: Settings,
    *,
    now: datetime = NOW,
    **kwargs: Any,
) -> QualityUpgradeService:
    return QualityUpgradeService(
        registry,
        storage,
        now_factory=lambda: now,
        settings_getter=lambda: settings,
        **kwargs,
    )


# --- Configuration -------------------------------------------------------


def test_quality_upgrade_config_defaults(tmp_path: Path) -> None:
    """Absent quality_upgrade keeps ADR-0038 defaults and adds no behavior."""
    settings = _configure(tmp_path)
    cfg = settings.library.quality_upgrade
    assert cfg.enabled is False
    assert cfg.on_playback is True
    assert cfg.match_mode == "exact"
    assert cfg.ttl_days == 30
    assert cfg.min_quality is None
    assert cfg.keep_original_days == 30
    assert settings.library.effective_trash_retention_days() == 30
    # The defaults object itself matches the documented schema defaults.
    assert QualityUpgradeConfig().model_fields.keys() == cfg.model_fields.keys()


def test_quality_upgrade_config_yaml_and_env_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _configure(
        tmp_path,
        library={
            "min_quality": "MP3_128",
            "trash_retention_days": 12,
            "quality_upgrade": {
                "enabled": True,
                "on_playback": False,
                "match_mode": "exact+fallback",
                "ttl_days": 7,
                "min_quality": "flac",
                "keep_original_days": 0,
                "unknown_extra": "ignored",
            },
        },
    )
    cfg = settings.library.quality_upgrade
    assert cfg.enabled is True
    assert cfg.on_playback is False
    assert cfg.match_mode == "exact+fallback"
    assert cfg.ttl_days == 7
    assert cfg.min_quality == "FLAC"
    assert cfg.keep_original_days == 0
    assert settings.library.effective_trash_retention_days() == 0

    monkeypatch.setenv("SUBSHIM_LIBRARY__QUALITY_UPGRADE__ENABLED", "false")
    monkeypatch.setenv("SUBSHIM_LIBRARY__QUALITY_UPGRADE__ON_PLAYBACK", "0")
    monkeypatch.setenv("SUBSHIM_LIBRARY__QUALITY_UPGRADE__MATCH_MODE", "exact")
    monkeypatch.setenv("SUBSHIM_LIBRARY__QUALITY_UPGRADE__TTL_DAYS", "1")
    monkeypatch.setenv("SUBSHIM_LIBRARY__QUALITY_UPGRADE__MIN_QUALITY", "mp3_256")
    monkeypatch.setenv("SUBSHIM_LIBRARY__QUALITY_UPGRADE__KEEP_ORIGINAL_DAYS", "3")
    settings = _configure(
        tmp_path,
        library={
            "min_quality": "MP3_128",
            "trash_retention_days": 12,
            "quality_upgrade": {"enabled": True},
        },
    )
    cfg = settings.library.quality_upgrade
    assert cfg.enabled is False
    assert cfg.on_playback is False
    assert cfg.match_mode == "exact"
    assert cfg.ttl_days == 1
    assert cfg.min_quality == "MP3_256"
    assert cfg.keep_original_days == 3
    assert settings.library.effective_trash_retention_days() == 3


@pytest.mark.parametrize(
    ("key", "value", "expected"),
    [
        ("enabled", "yes", "library.quality_upgrade.enabled"),
        ("enabled", 1, "library.quality_upgrade.enabled"),
        ("enabled", None, "library.quality_upgrade.enabled"),
        ("on_playback", "maybe", "library.quality_upgrade.on_playback"),
        ("on_playback", "yes", "library.quality_upgrade.on_playback"),
        ("match_mode", "fuzzy", "library.quality_upgrade.match_mode"),
        ("ttl_days", 0, "library.quality_upgrade.ttl_days"),
        ("ttl_days", -1, "library.quality_upgrade.ttl_days"),
        ("ttl_days", 1.5, "library.quality_upgrade.ttl_days"),
        ("ttl_days", True, "library.quality_upgrade.ttl_days"),
        ("ttl_days", "soon", "library.quality_upgrade.ttl_days"),
        ("min_quality", "MP3_999", "library.quality_upgrade.min_quality"),
        ("keep_original_days", -1, "library.quality_upgrade.keep_original_days"),
        ("keep_original_days", True, "library.quality_upgrade.keep_original_days"),
        ("keep_original_days", "never", "library.quality_upgrade.keep_original_days"),
    ],
)
def test_quality_upgrade_config_validation(
    tmp_path: Path, key: str, value: object, expected: str
) -> None:
    data = _base_config_data(tmp_path, library={"quality_upgrade": {key: value}})
    path = _write_config(tmp_path, data)
    with pytest.raises(ValidationError, match=expected):
        load_config(path)


@pytest.mark.parametrize(
    ("value", "expected"),
    [("true", True), ("TRUE", True), ("1", True), ("false", False), ("0", False)],
)
def test_quality_upgrade_bool_string_forms(
    tmp_path: Path, value: str, expected: bool
) -> None:
    data = _base_config_data(tmp_path, library={"quality_upgrade": {"enabled": value}})
    settings = load_config(_write_config(tmp_path, data))
    assert settings.library.quality_upgrade.enabled is expected


def test_effective_trash_retention_precedence(tmp_path: Path) -> None:
    """Explicit keep_original_days wins; absent falls back to trash_retention_days."""
    settings = _configure(
        tmp_path,
        library={"trash_retention_days": 11, "quality_upgrade": {}},
    )
    assert settings.library.effective_trash_retention_days() == 11
    assert LibraryConfig(trash_retention_days=11).effective_trash_retention_days() == 11
    assert (
        LibraryConfig(
            trash_retention_days=11,
            quality_upgrade=QualityUpgradeConfig(keep_original_days=0),
        ).effective_trash_retention_days()
        == 0
    )
    assert (
        LibraryConfig(
            trash_retention_days=11,
            quality_upgrade=QualityUpgradeConfig(enabled=True),
        ).effective_trash_retention_days()
        == 11
    )


def test_effective_threshold_inheritance_and_override(tmp_path: Path) -> None:
    settings = _configure(tmp_path, library={"min_quality": "MP3_256"})
    assert effective_threshold(settings) == "MP3_256"
    settings = _configure(
        tmp_path,
        library={
            "min_quality": "MP3_256",
            "quality_upgrade": {"min_quality": "flac"},
        },
    )
    assert effective_threshold(settings) == "FLAC"
    settings = _configure(tmp_path, library={})
    assert effective_threshold(settings) is None


# --- Helpers -------------------------------------------------------------


def test_normalizers() -> None:
    assert normalize_isrc("  us-abc123 ") == "US-ABC123"
    assert normalize_isrc("   ") is None
    assert normalize_isrc(None) is None
    assert normalize_isrc(123) is None
    assert normalize_mbid("  ABC-def ") == "abc-def"
    assert normalize_mbid("") is None
    assert normalize_mbid(42) is None
    assert normalize_match_text("  Stored   Song ") == "stored song"
    assert normalize_match_text("   ") is None
    assert normalize_text("A\tB") == "a b"
    assert normalize_text(None) is None


def test_quality_descriptor_encode_decode() -> None:
    lossy = TrackQuality(bitrate=320000, codec="MP3")
    assert encode_best_quality(lossy) == "mp3:320000"
    assert encode_best_quality(TrackQuality(codec="FLAC")) == "flac"
    assert encode_best_quality(TrackQuality(codec="flac", bitrate=1411000)) == (
        "flac:1411000"
    )
    assert encode_best_quality(TrackQuality(codec="mp3")) is None
    assert encode_best_quality(TrackQuality(codec="mp:3", bitrate=320000)) is None
    assert encode_best_quality(TrackQuality(bitrate=320000)) is None
    assert decode_best_quality("MP3:320000") == TrackQuality(
        bitrate=320000, codec="mp3"
    )
    assert decode_best_quality("flac") == TrackQuality(codec="flac")
    for invalid in (
        None,
        "",
        "   ",
        "mp3:",
        "mp3:0",
        "mp3:-1",
        "mp3:abc",
        "mp3:1:2",
        ":320000",
        "unknown",
    ):
        assert decode_best_quality(invalid) is None


def test_resolve_current_and_candidate_quality(tmp_path: Path) -> None:
    facts = TrackMapping(
        provider="p",
        external_id="1",
        local_path="a.mp3",
        bitrate=192000,
        codec="mp3",
        downloaded_quality="lossless",
    )
    current = resolve_current_quality(facts)
    assert current is not None
    assert current.rank() == (0, 192000)

    named = TrackMapping(
        provider="p",
        external_id="1",
        local_path="a.mp3",
        downloaded_quality="MP3_320",
    )
    current_named = resolve_current_quality(named)
    assert current_named is not None
    assert current_named.rank() == (0, 320000)

    generic = TrackMapping(
        provider="p",
        external_id="1",
        local_path="a.mp3",
        downloaded_quality="high",
    )
    assert resolve_current_quality(generic) is None
    assert (
        resolve_current_quality(
            TrackMapping(
                provider="p",
                external_id="1",
                local_path="a.mp3",
                bitrate=0,
                codec="mp3",
            )
        )
        is None
    )

    from_facts = _track("x", "1", bitrate=256000, codec="mp3", named_quality="FLAC")
    resolved = resolve_candidate_quality(from_facts)
    assert resolved is not None
    assert resolved.rank() == (0, 256000)

    from_extra = _track("x", "1", named_quality="MP3_320")
    resolved_extra = resolve_candidate_quality(from_extra)
    assert resolved_extra is not None
    assert resolved_extra.rank() == (0, 320000)

    generic_candidate = Track(
        id="x:1",
        provider="x",
        title="T",
        artist="A",
        downloaded_quality=Quality.HIGH,
    )
    assert resolve_candidate_quality(generic_candidate) is None
    assert resolve_candidate_quality(_track("x", "1", bitrate=320000)) is None


def test_match_builders_record_only_observed_values() -> None:
    isrc_match = build_isrc_quality_match("other", "c1", " us1 ")
    assert isrc_match == {
        "kind": "isrc",
        "provider": "other",
        "external_id": "c1",
        "isrc": "US1",
    }
    mbid_without_isrc = build_musicbrainz_quality_match("other", "c1", " MBID-1 ")
    assert mbid_without_isrc == {
        "kind": "musicbrainz",
        "provider": "other",
        "external_id": "c1",
        "musicbrainz_trackid": "mbid-1",
    }
    assert "isrc" not in mbid_without_isrc
    mbid_with_isrc = build_musicbrainz_quality_match(
        "other", "c1", "MBID-1", isrc=" us1 "
    )
    assert mbid_with_isrc["isrc"] == "US1"
    fallback = build_title_artist_duration_quality_match(
        "other", "c1", " Stored   Song ", " Stored Artist ", 200, 202
    )
    assert fallback == {
        "kind": "title_artist_duration",
        "provider": "other",
        "external_id": "c1",
        "title": "stored song",
        "artist": "stored artist",
        "duration_seconds": 200,
        "candidate_duration_seconds": 202,
    }


# --- Storage -------------------------------------------------------------


@pytest.mark.asyncio
async def test_migration_v7_to_v8_adds_nullable_quality_columns(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE schema_version (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
        );
        INSERT INTO schema_version (version) VALUES (1),(2),(3),(4),(5),(6),(7);
        CREATE TABLE tracks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            provider TEXT NOT NULL,
            external_id TEXT NOT NULL,
            local_path TEXT NOT NULL,
            content_hash TEXT,
            file_size INTEGER,
            title TEXT NOT NULL,
            artist TEXT NOT NULL,
            album TEXT,
            album_artist TEXT,
            album_id TEXT,
            artist_id TEXT,
            duration_seconds INTEGER,
            track_number INTEGER,
            disc_number INTEGER,
            year INTEGER,
            genre TEXT,
            artist_genres TEXT,
            isrc TEXT,
            explicit INTEGER,
            cover_url TEXT,
            downloaded_quality TEXT NOT NULL,
            bitrate INTEGER,
            codec TEXT,
            downloaded_at TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            state TEXT NOT NULL DEFAULT 'tmp',
            starred INTEGER NOT NULL DEFAULT 0,
            rating INTEGER NOT NULL DEFAULT 0,
            play_count INTEGER NOT NULL DEFAULT 0,
            last_played TEXT,
            extra TEXT,
            UNIQUE (provider, external_id)
        );
        INSERT INTO tracks (provider, external_id, local_path, title, artist,
                            downloaded_quality, downloaded_at)
        VALUES ('yandex', 'legacy-1', 'legacy.flac', 'Legacy', 'Artist',
                'lossless', '2025-01-01T00:00:00Z');
        """
    )
    conn.commit()
    conn.close()

    index = SQLiteTrackIndex(str(db_path))
    await index.initialize()
    try:
        legacy = await index.get("yandex", "legacy-1")
        assert legacy is not None
        assert legacy.quality_checked_at is None
        assert legacy.best_quality is None
        assert legacy.best_provider is None
        assert legacy.quality_match is None
        assert index._conn is not None
        columns = {
            row["name"]
            for row in index._conn.execute("PRAGMA table_info(tracks)").fetchall()
        }
        assert {
            "quality_checked_at",
            "best_quality",
            "best_provider",
            "quality_match",
        } <= columns
        version = index._conn.execute(
            "SELECT MAX(version) FROM schema_version"
        ).fetchone()
        assert version is not None
        assert version[0] == 8
    finally:
        await index.close()


@pytest.mark.asyncio
async def test_quality_state_storage_claim_updates_and_reset(
    storage: SQLiteTrackIndex,
) -> None:
    mapping = TrackMapping(
        provider="yandex",
        external_id="1",
        local_path="a.mp3",
        title="T",
        artist="A",
        downloaded_quality="mp3_320",
        downloaded_at="2026-01-01T00:00:00Z",
    )
    await storage.upsert(mapping)

    now = NOW.isoformat()
    cutoff = (NOW - timedelta(days=30)).isoformat()
    assert (
        await storage.claim_quality_check("yandex", "1", now=now, cutoff=cutoff) is True
    )
    # Exact equality with the cutoff is still fresh (only strictly older claims).
    assert (
        await storage.claim_quality_check(
            "yandex", "1", now="2027-01-02T12:00:00+00:00", cutoff=now
        )
        is False
    )
    later = (NOW + timedelta(days=1)).isoformat()
    assert (
        await storage.claim_quality_check(
            "yandex",
            "1",
            now=later,
            cutoff=(NOW + timedelta(seconds=1)).isoformat(),
        )
        is True
    )
    got = await storage.get("yandex", "1")
    assert got is not None
    assert got.quality_checked_at == later

    match = {
        "kind": "isrc",
        "provider": "other",
        "external_id": "c1",
        "isrc": "US1",
    }
    await storage.update_quality_result(
        "yandex",
        "1",
        best_quality="mp3:320000",
        best_provider="other",
        quality_match=match,
    )
    got = await storage.get("yandex", "1")
    assert got is not None
    assert got.quality_checked_at == later
    assert got.best_quality == "mp3:320000"
    assert got.best_provider == "other"
    assert got.quality_match == match

    replaced_at = (NOW + timedelta(days=2)).isoformat()
    await storage.update_quality_after_replace(
        "yandex",
        "1",
        content_hash="abc",
        file_size=123,
        bitrate=1411000,
        codec="flac",
        quality_checked_at=replaced_at,
        best_quality="flac:1411000",
        best_provider="other",
        quality_match=match,
    )
    got = await storage.get("yandex", "1")
    assert got is not None
    assert got.content_hash == "abc"
    assert got.file_size == 123
    assert got.bitrate == 1411000
    assert got.codec == "flac"
    assert got.quality_checked_at == replaced_at
    assert got.best_quality == "flac:1411000"
    assert got.quality_match == match

    # Malformed stored JSON is treated as no recorded match, not an error.
    assert storage._conn is not None
    storage._conn.execute(
        "UPDATE tracks SET quality_match = ? WHERE provider = ? AND external_id = ?",
        ("{not json", "yandex", "1"),
    )
    storage._conn.commit()
    got = await storage.get("yandex", "1")
    assert got is not None
    assert got.quality_match is None

    await storage.reset_quality_state("yandex", "1")
    got = await storage.get("yandex", "1")
    assert got is not None
    assert got.quality_checked_at is None
    assert got.best_quality is None
    assert got.best_provider is None
    assert got.quality_match is None

    await storage.update_quality_result(
        "yandex",
        "1",
        best_quality="mp3:320000",
        best_provider="other",
        quality_match=match,
    )
    # A fresh download writes a new mapping with defaults, clearing quality state.
    await storage.upsert(
        TrackMapping(
            provider="yandex",
            external_id="1",
            local_path="a.mp3",
            title="T",
            artist="A",
            downloaded_quality="mp3_320",
            downloaded_at="2026-01-02T00:00:00Z",
            quality_checked_at=now,
            best_quality="mp3:320000",
            best_provider="other",
            quality_match=match,
        )
    )
    await storage.upsert(
        TrackMapping(
            provider="yandex",
            external_id="1",
            local_path="a.mp3",
            title="T",
            artist="A",
            downloaded_quality="mp3_320",
            downloaded_at="2026-01-03T00:00:00Z",
        )
    )
    got = await storage.get("yandex", "1")
    assert got is not None
    assert got.quality_checked_at is None
    assert got.best_quality is None
    assert got.best_provider is None
    assert got.quality_match is None


# --- Matching and check flow ---------------------------------------------


@pytest.mark.asyncio
async def test_isrc_match_normalizes_query_and_ignores_unrelated_hits(
    tmp_path: Path, storage: SQLiteTrackIndex
) -> None:
    settings = _configure(tmp_path, library=_enabled_library())
    await _seed(
        storage,
        tmp_path,
        isrc=" us1 ",
        quality_checked_at=(NOW - timedelta(days=31)).isoformat(),
    )
    own = _provider("yandex")
    good = _track("other", "good", isrc="US1", bitrate=192000, codec="mp3")
    wrong_isrc = _track("other", "bad", isrc="OTHER", bitrate=320000, codec="mp3")
    no_isrc = _track("other", "none", bitrate=320000, codec="mp3")
    other = _provider("other", search_map={"US1": [good, wrong_isrc, no_isrc]})
    service = _service(_registry(own, other), storage, settings)

    assert await service.check_track("yandex", "1") is True

    assert other.search_calls == [("US1", 10)]
    assert own.get_track_calls == []
    got = await storage.get("yandex", "1")
    assert got is not None
    assert got.quality_checked_at == NOW.isoformat()
    assert got.best_quality == "mp3:192000"
    assert got.best_provider == "other"
    assert got.quality_match == {
        "kind": "isrc",
        "provider": "other",
        "external_id": "good",
        "isrc": "US1",
    }


@pytest.mark.asyncio
async def test_mbid_phase_runs_after_no_isrc_match_with_isrc_veto(
    tmp_path: Path, storage: SQLiteTrackIndex
) -> None:
    settings = _configure(tmp_path, library=_enabled_library())
    await _seed(storage, tmp_path, isrc=None)
    fetched = _track(
        "yandex",
        "1",
        title="Fetched Title",
        artist="Fetched Artist",
        isrc=" us1 ",
        mbid=" MBID-1 ",
    )
    own = _provider("yandex", get_track_map={"1": fetched})
    good = _track(
        "other", "good", isrc="US1", mbid="mbid-1", bitrate=192000, codec="mp3"
    )
    conflict = _track(
        "other", "conflict", isrc="OTHER", mbid="MBID-1", bitrate=320000, codec="mp3"
    )
    other = _provider(
        "other",
        search_map={"US1": [], "mbid-1": [good, conflict]},
    )
    service = _service(_registry(own, other), storage, settings)

    assert await service.check_track("yandex", "1") is True

    assert own.get_track_calls == ["1"]
    assert other.search_calls == [("US1", 10), ("mbid-1", 10)]
    got = await storage.get("yandex", "1")
    assert got is not None
    assert got.best_quality == "mp3:192000"
    assert got.best_provider == "other"
    assert got.quality_match == {
        "kind": "musicbrainz",
        "provider": "other",
        "external_id": "good",
        "musicbrainz_trackid": "mbid-1",
        "isrc": "US1",
    }


@pytest.mark.asyncio
async def test_snapshot_fetch_fills_missing_fields_once_without_overwriting(
    tmp_path: Path, storage: SQLiteTrackIndex
) -> None:
    settings = _configure(tmp_path, library=_enabled_library(match_mode="exact"))
    await _seed(
        storage,
        tmp_path,
        title="Stored Title",
        artist="Stored Artist",
        isrc="US-STORED",
    )
    fetched = _track(
        "yandex",
        "1",
        title="Fetched Title",
        artist="Fetched Artist",
        isrc="US-OTHER",
        mbid="MBID-1",
    )
    own = _provider("yandex", get_track_map={"1": fetched})
    hit = _track(
        "other", "good", isrc="US-STORED", mbid="mbid-1", bitrate=192000, codec="mp3"
    )
    other = _provider("other", search_map={"US-STORED": [], "mbid-1": [hit]})
    service = _service(_registry(own, other), storage, settings)

    assert await service.check_track("yandex", "1") is True

    # Stored ISRC wins over the fetched one and is used for both queries.
    assert own.get_track_calls == ["1"]
    assert other.search_calls == [("US-STORED", 10), ("mbid-1", 10)]
    got = await storage.get("yandex", "1")
    assert got is not None
    assert got.title == "Stored Title"
    assert got.artist == "Stored Artist"
    assert got.isrc == "US-STORED"
    assert got.quality_match == {
        "kind": "musicbrainz",
        "provider": "other",
        "external_id": "good",
        "musicbrainz_trackid": "mbid-1",
        "isrc": "US-STORED",
    }


@pytest.mark.asyncio
async def test_fallback_disabled_in_exact_mode(
    tmp_path: Path, storage: SQLiteTrackIndex
) -> None:
    settings = _configure(tmp_path, library=_enabled_library(match_mode="exact"))
    await _seed(storage, tmp_path, isrc=None)
    own = _provider("yandex")
    other = _provider("other")
    service = _service(_registry(own, other), storage, settings)

    assert await service.check_track("yandex", "1") is True
    assert other.search_calls == []


@pytest.mark.asyncio
async def test_fallback_requires_normalized_identity_duration_and_isrc_veto(
    tmp_path: Path, storage: SQLiteTrackIndex
) -> None:
    settings = _configure(
        tmp_path,
        library=_enabled_library(match_mode="exact+fallback", min_quality="MP3_320"),
    )
    await _seed(
        storage,
        tmp_path,
        title="Stored Song",
        artist="Stored Artist",
        isrc="CURRENT",
        duration_seconds=200,
    )
    own = _provider("yandex")
    good = _track(
        "other",
        "good",
        title="  STORED   SONG ",
        artist="stored ARTIST",
        duration=202,
        isrc=" current ",
        bitrate=192000,
        codec="mp3",
    )
    conflict = _track(
        "other",
        "conflict",
        title="Stored Song",
        artist="Stored Artist",
        duration=201,
        isrc="OTHER",
        bitrate=320000,
        codec="mp3",
    )
    bad_duration = _track(
        "other",
        "duration",
        title="Stored Song",
        artist="Stored Artist",
        duration=203,
        bitrate=320000,
        codec="mp3",
    )
    bad_title = _track(
        "other",
        "title",
        title="Other Song",
        artist="Stored Artist",
        duration=200,
        bitrate=320000,
        codec="mp3",
    )
    missing_duration = _track(
        "other",
        "noduration",
        title="Stored Song",
        artist="Stored Artist",
        duration=None,
        bitrate=320000,
        codec="mp3",
    )
    other = _provider(
        "other",
        search_map={
            "CURRENT": [],
            "Stored Artist Stored Song": [
                good,
                conflict,
                bad_duration,
                bad_title,
                missing_duration,
            ],
        },
    )
    service = _service(_registry(own, other), storage, settings)

    assert await service.check_track("yandex", "1") is True

    assert other.search_calls == [
        ("CURRENT", 10),
        ("Stored Artist Stored Song", 10),
    ]
    got = await storage.get("yandex", "1")
    assert got is not None
    assert got.best_quality == "mp3:192000"
    assert got.best_provider == "other"
    assert got.quality_match == {
        "kind": "title_artist_duration",
        "provider": "other",
        "external_id": "good",
        "title": "stored song",
        "artist": "stored artist",
        "duration_seconds": 200,
        "candidate_duration_seconds": 202,
    }


@pytest.mark.asyncio
async def test_fallback_skipped_when_identity_or_duration_missing(
    tmp_path: Path, storage: SQLiteTrackIndex
) -> None:
    settings = _configure(
        tmp_path, library=_enabled_library(match_mode="exact+fallback")
    )
    await _seed(storage, tmp_path, isrc=None, duration_seconds=None)
    own = _provider("yandex")
    other = _provider("other")
    service = _service(_registry(own, other), storage, settings)

    assert await service.check_track("yandex", "1") is True
    assert other.search_calls == []


@pytest.mark.asyncio
async def test_unusable_exact_match_suppresses_mbid_and_fallback(
    tmp_path: Path, storage: SQLiteTrackIndex
) -> None:
    settings = _configure(
        tmp_path,
        library=_enabled_library(match_mode="exact+fallback", min_quality="MP3_320"),
    )
    await _seed(storage, tmp_path, isrc="US1")
    own = _provider("yandex")
    unusable = _track("other", "unusable", isrc="US1", bitrate=None, codec=None)
    other = _provider("other", search_map={"US1": [unusable]})
    service = _service(_registry(own, other), storage, settings)

    assert await service.check_track("yandex", "1") is True
    assert other.search_calls == [("US1", 10)]
    got = await storage.get("yandex", "1")
    assert got is not None
    assert got.best_quality is None
    assert got.best_provider is None
    assert got.quality_match is None


def test_participants_follow_registry_filters_and_order(tmp_path: Path) -> None:
    own = _provider("own")
    default_non_target = _provider("defaultish")
    hidden = _provider("hidden")
    no_search = _provider("nosearch", base=NoSearchProvider)
    no_stream = _provider("nostream", base=NoStreamProvider)
    first = _provider("first")
    second = _provider("second")
    registry = _registry(
        own,
        default_non_target,
        hidden,
        no_search,
        no_stream,
        first,
        second,
        default=default_non_target,
        search_targets={"hidden": False},
    )
    service = QualityUpgradeService(
        registry,
        cast(TrackIndex, SimpleNamespace()),
        settings_getter=lambda: _configure(tmp_path),
    )
    assert [provider.id for provider in service._participants("own")] == [
        "defaultish",
        "first",
        "second",
    ]


@pytest.mark.asyncio
async def test_equal_candidate_quality_is_stored_not_applied(
    tmp_path: Path, storage: SQLiteTrackIndex
) -> None:
    settings = _configure(tmp_path, library=_enabled_library())
    await _seed(storage, tmp_path, isrc="US1", bitrate=320000, codec="mp3")
    own = _provider("yandex")
    other = _provider(
        "other",
        search_map={
            "US1": [_track("other", "same", isrc="US1", bitrate=320000, codec="mp3")]
        },
    )
    service = _service(_registry(own, other), storage, settings)

    assert await service.check_track("yandex", "1") is True
    assert other.open_calls == []
    got = await storage.get("yandex", "1")
    assert got is not None
    assert got.best_quality == "mp3:320000"
    assert got.best_provider == "other"
    assert got.quality_match is not None


@pytest.mark.asyncio
async def test_unknown_candidate_quality_is_not_stored(
    tmp_path: Path, storage: SQLiteTrackIndex
) -> None:
    settings = _configure(tmp_path, library=_enabled_library())
    await _seed(storage, tmp_path, isrc="US1")
    own = _provider("yandex")
    other = _provider(
        "other", search_map={"US1": [_track("other", "unknown", isrc="US1")]}
    )
    service = _service(_registry(own, other), storage, settings)

    assert await service.check_track("yandex", "1") is True
    got = await storage.get("yandex", "1")
    assert got is not None
    assert got.best_quality is None
    assert got.best_provider is None
    assert got.quality_match is None


@pytest.mark.asyncio
async def test_tie_between_providers_picks_first_in_registration_order(
    tmp_path: Path, storage: SQLiteTrackIndex
) -> None:
    settings = _configure(tmp_path, library=_enabled_library())
    await _seed(storage, tmp_path, isrc="US1")
    own = _provider("yandex")
    hit = _track("a", "c1", isrc="US1", bitrate=192000, codec="mp3")
    a = _provider("a", search_map={"US1": [hit]})
    b = _provider(
        "b",
        search_map={
            "US1": [
                _track("b", "c2", isrc="US1", bitrate=192000, codec="mp3"),
            ]
        },
    )
    service = _service(_registry(own, a, b), storage, settings)

    assert await service.check_track("yandex", "1") is True
    got = await storage.get("yandex", "1")
    assert got is not None
    assert got.best_provider == "a"
    assert got.quality_match is not None
    assert got.quality_match["provider"] == "a"
    assert got.quality_match["external_id"] == "c1"


@pytest.mark.asyncio
async def test_candidate_below_threshold_is_stored_but_not_applied(
    tmp_path: Path, storage: SQLiteTrackIndex
) -> None:
    settings = _configure(
        tmp_path,
        library=_enabled_library(min_quality="FLAC"),
    )
    await _seed(storage, tmp_path, isrc="US1")
    own = _provider("yandex")
    other = _provider(
        "other",
        search_map={
            "US1": [
                _track("other", "c1", isrc="US1", bitrate=320000, codec="mp3"),
            ]
        },
    )
    service = _service(_registry(own, other), storage, settings)

    assert await service.check_track("yandex", "1") is True
    assert other.open_calls == []
    got = await storage.get("yandex", "1")
    assert got is not None
    assert got.best_quality == "mp3:320000"
    assert got.best_provider == "other"


@pytest.mark.asyncio
async def test_apply_failure_keeps_old_file_and_stores_best_match(
    tmp_path: Path, storage: SQLiteTrackIndex, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _configure(tmp_path, library=_enabled_library())
    await _seed(storage, tmp_path, isrc="US1")
    own = _provider("yandex")
    other = _provider(
        "other",
        search_map={
            "US1": [
                _track("other", "c2", isrc="US1", bitrate=320000, codec="mp3"),
            ]
        },
    )
    applied: list[Any] = []

    async def failing_apply(candidate: Any, **kwargs: Any) -> None:
        applied.append(candidate)
        raise RuntimeError("boom")

    monkeypatch.setattr(quality_module, "apply_candidate", failing_apply)
    fake_index = FakeIndexStore()
    service = _service(
        _registry(own, other),
        storage,
        settings,
        index_store_factory=lambda: fake_index,
    )
    with capture_logs() as logs:
        assert await service.check_track("yandex", "1") is True
    assert len(applied) == 1
    assert applied[0].provider.id == "other"
    assert applied[0].provider_track_id == "c2"
    assert applied[0].library_root == "downloads"
    assert applied[0].library_local_path == "Artist/Track.mp3"
    assert fake_index.initialized == 1
    assert fake_index.closed == 1
    assert (tmp_path / "downloads" / "Artist" / "Track.mp3").read_bytes() == (
        b"old-bytes"
    )
    got = await storage.get("yandex", "1")
    assert got is not None
    assert got.best_quality == "mp3:320000"
    assert got.best_provider == "other"
    assert got.quality_match is not None
    assert any(entry.get("event") == "quality_upgrade_apply_failed" for entry in logs)


@pytest.mark.asyncio
async def test_unknown_current_quality_claims_clears_best_and_skips_search(
    tmp_path: Path, storage: SQLiteTrackIndex
) -> None:
    settings = _configure(tmp_path, library=_enabled_library())
    match = {"kind": "isrc", "provider": "old", "external_id": "x", "isrc": "US1"}
    await _seed(
        storage,
        tmp_path,
        downloaded_quality="high",
        bitrate=None,
        codec=None,
        isrc="US1",
        best_quality="mp3:320000",
        best_provider="old",
        quality_match=match,
    )
    own = _provider("yandex")
    other = _provider("other")
    service = _service(_registry(own, other), storage, settings)

    assert await service.check_track("yandex", "1") is True
    assert own.get_track_calls == []
    assert other.search_calls == []
    assert other.open_calls == []
    got = await storage.get("yandex", "1")
    assert got is not None
    assert got.quality_checked_at == NOW.isoformat()
    assert got.best_quality is None
    assert got.best_provider is None
    assert got.quality_match is None


@pytest.mark.asyncio
async def test_fresh_ttl_skips_without_provider_calls(
    tmp_path: Path, storage: SQLiteTrackIndex
) -> None:
    settings = _configure(tmp_path, library=_enabled_library())
    checked = NOW.isoformat()
    match = {"kind": "isrc", "provider": "old", "external_id": "x", "isrc": "US1"}
    await _seed(
        storage,
        tmp_path,
        isrc="US1",
        quality_checked_at=checked,
        best_quality="mp3:320000",
        best_provider="old",
        quality_match=match,
    )
    own = _provider("yandex")
    other = _provider("other")
    service = _service(_registry(own, other), storage, settings)

    assert await service.check_track("yandex", "1") is False
    assert own.get_track_calls == []
    assert other.search_calls == []
    got = await storage.get("yandex", "1")
    assert got is not None
    assert got.quality_checked_at == checked
    assert got.best_quality == "mp3:320000"


@pytest.mark.asyncio
async def test_exact_cutoff_is_still_fresh(
    tmp_path: Path, storage: SQLiteTrackIndex
) -> None:
    settings = _configure(tmp_path, library=_enabled_library())
    cutoff = (NOW - timedelta(days=30)).isoformat()
    await _seed(storage, tmp_path, isrc="US1", quality_checked_at=cutoff)
    own = _provider("yandex")
    other = _provider("other")
    service = _service(_registry(own, other), storage, settings)

    assert await service.check_track("yandex", "1") is False
    assert other.search_calls == []


@pytest.mark.asyncio
async def test_provider_search_failure_is_isolated(
    tmp_path: Path, storage: SQLiteTrackIndex
) -> None:
    settings = _configure(tmp_path, library=_enabled_library())
    await _seed(storage, tmp_path, isrc="US1")
    own = _provider("yandex")
    failing = _provider("other", search_error=RuntimeError("upstream down"))
    service = _service(_registry(own, failing), storage, settings)

    assert await service.check_track("yandex", "1") is True
    assert failing.search_calls == [("US1", 10)]
    got = await storage.get("yandex", "1")
    assert got is not None
    assert got.quality_checked_at == NOW.isoformat()
    assert got.best_quality is None


@pytest.mark.asyncio
async def test_provider_search_timeout_is_isolated(
    tmp_path: Path, storage: SQLiteTrackIndex
) -> None:
    settings = _configure(tmp_path, library=_enabled_library())
    await _seed(storage, tmp_path, isrc="US1")
    own = _provider("yandex")
    gate = asyncio.Event()
    slow = _provider("other", search_gate=gate)
    service = _service(
        _registry(own, slow, timeouts={"other": 0.05}), storage, settings
    )

    assert await service.check_track("yandex", "1") is True
    assert slow.search_started.is_set()
    got = await storage.get("yandex", "1")
    assert got is not None
    assert got.best_quality is None


@pytest.mark.asyncio
async def test_cancellation_propagates_from_check(
    tmp_path: Path, storage: SQLiteTrackIndex
) -> None:
    settings = _configure(tmp_path, library=_enabled_library())
    await _seed(storage, tmp_path, isrc="US1")
    own = _provider("yandex")
    gate = asyncio.Event()
    slow = _provider("other", search_gate=gate)
    service = _service(_registry(own, slow), storage, settings)
    task = asyncio.create_task(service.check_track("yandex", "1"))
    await slow.search_started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


# --- Scheduling and hooks ------------------------------------------------


@pytest.mark.asyncio
async def test_trigger_gates(
    tmp_path: Path, storage: SQLiteTrackIndex, monkeypatch: pytest.MonkeyPatch
) -> None:
    own = _provider("yandex")
    registry = _registry(own)
    await _seed(storage, tmp_path)

    disabled = _configure(tmp_path, library={"quality_upgrade": {"enabled": False}})
    service = _service(registry, storage, disabled)
    assert await service.trigger_after_playback("yandex:1") is None
    assert service._tasks == {}

    off = _configure(
        tmp_path,
        library=_enabled_library(on_playback=False),
    )
    service = _service(registry, storage, off)
    assert await service.trigger_after_playback("yandex:1") is None
    assert await service.notify_download_completed("yandex", "1") is None
    assert service._tasks == {}

    no_threshold = _configure(
        tmp_path,
        library=_enabled_library(min_quality=None),
    )
    service = _service(registry, storage, no_threshold)
    assert await service.trigger_after_playback("yandex:1") is None

    settings = _configure(tmp_path, library=_enabled_library())
    service = _service(registry, storage, settings)
    assert await service.trigger_after_playback("yandex:missing") is None
    missing_file = await _seed(
        storage, tmp_path, external_id="2", local_path="missing.mp3", write_file=False
    )
    assert missing_file.local_path == "missing.mp3"
    assert await service.trigger_after_playback("yandex:2") is None
    unknown = await service.trigger_after_playback("unknown:1")
    assert unknown is None
    assert service._tasks == {}
    assert monkeypatch is not None


@pytest.mark.asyncio
async def test_trigger_schedules_deduped_task_and_close_cancels(
    tmp_path: Path, storage: SQLiteTrackIndex, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _configure(tmp_path, library=_enabled_library())
    await _seed(storage, tmp_path, external_id="1")
    await _seed(storage, tmp_path, external_id="2", local_path="Artist/Two.mp3")
    own = _provider("yandex")
    service = _service(_registry(own), storage, settings)
    calls: list[tuple[str, str]] = []
    started = asyncio.Event()
    release = asyncio.Event()

    async def fake_check(provider_id: str, external_id: str) -> bool:
        calls.append((provider_id, external_id))
        started.set()
        await release.wait()
        return True

    monkeypatch.setattr(service, "check_track", fake_check)
    task1 = await service.trigger_after_playback("yandex:1")
    assert task1 is not None
    assert task1.get_name() == "quality-upgrade-yandex:1"
    await started.wait()
    task1_again = await service.trigger_after_playback("yandex:1")
    assert task1_again is task1
    assert calls == [("yandex", "1")]

    task2 = await service.trigger_after_playback("yandex:2")
    assert task2 is not None
    assert task2 is not task1
    assert task2.get_name() == "quality-upgrade-yandex:2"
    release.set()
    await service.wait_idle()
    assert task1.done()
    assert task2.done()
    assert set(calls) == {("yandex", "1"), ("yandex", "2")}
    assert service._tasks == {}

    # A pending task is cancelled and awaited by aclose().
    stuck_started = asyncio.Event()
    stuck_gate = asyncio.Event()

    async def stuck_check(provider_id: str, external_id: str) -> bool:
        stuck_started.set()
        await stuck_gate.wait()
        return True

    monkeypatch.setattr(service, "check_track", stuck_check)
    task3 = await service.trigger_after_playback("yandex:1")
    assert task3 is not None
    await stuck_started.wait()
    await service.aclose()
    assert task3.cancelled()
    assert service._tasks == {}


@pytest.mark.asyncio
async def test_background_check_failure_is_logged_not_propagated(
    tmp_path: Path, storage: SQLiteTrackIndex, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _configure(tmp_path, library=_enabled_library())
    await _seed(storage, tmp_path, external_id="1")
    service = _service(_registry(_provider("yandex")), storage, settings)

    async def boom(provider_id: str, external_id: str) -> bool:
        raise RuntimeError("unexpected")

    monkeypatch.setattr(service, "check_track", boom)
    with capture_logs() as logs:
        task = await service.trigger_after_playback("yandex:1")
        assert task is not None
        await service.wait_idle()
    assert task.done()
    assert any(entry.get("event") == "quality_upgrade_task_failed" for entry in logs)


@pytest.mark.asyncio
async def test_notify_download_completed_schedules_and_swallows_errors(
    tmp_path: Path, storage: SQLiteTrackIndex, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _configure(tmp_path, library=_enabled_library())
    await _seed(storage, tmp_path, external_id="1")
    own = _provider("yandex")
    service = _service(_registry(own), storage, settings)
    called: list[tuple[str, str]] = []

    async def fake_check(provider_id: str, external_id: str) -> bool:
        called.append((provider_id, external_id))
        return True

    monkeypatch.setattr(service, "check_track", fake_check)
    task = await service.notify_download_completed("yandex", "1")
    assert task is not None
    await service.wait_idle()
    assert called == [("yandex", "1")]

    def broken_settings() -> Settings:
        raise RuntimeError("settings unavailable")

    broken = QualityUpgradeService(
        _registry(own),
        storage,
        settings_getter=broken_settings,
    )
    with capture_logs() as logs:
        assert await broken.notify_download_completed("yandex", "1") is None
        assert await broken.trigger_after_playback("yandex:1") is None
    events = [entry.get("event") for entry in logs]
    assert "quality_upgrade_notify_failed" in events
    assert "quality_upgrade_trigger_failed" in events


@pytest.mark.asyncio
async def test_metadata_update_failure_is_logged_without_undoing_swap(
    tmp_path: Path,
    storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Metadata write failure logs but leaves the finished file swap in place."""
    settings = _configure(
        tmp_path,
        library=_enabled_library(),
        tagging={"enabled": False, "embed_cover": False},
    )
    await _seed(storage, tmp_path, isrc="US1", content=b"old-bytes")
    own = _provider("yandex")
    other = _provider(
        "other",
        search_map={
            "US1": [
                _track("other", "c1", isrc="US1", bitrate=320000, codec="mp3"),
            ]
        },
        chunks=[b"new-bytes"],
        content_type="audio/mpeg",
    )
    service = _service(_registry(own, other), storage, settings)

    async def fail_update(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("db locked")

    monkeypatch.setattr(
        quality_module,
        "read_audio_info",
        lambda path: SimpleNamespace(bitrate=320000, codec="mp3"),
    )
    monkeypatch.setattr(storage, "update_quality_after_replace", fail_update)
    with capture_logs() as logs:
        assert await service.check_track("yandex", "1") is True

    dest = tmp_path / "downloads" / "Artist" / "Track.mp3"
    assert dest.read_bytes() == b"new-bytes"
    assert any(
        entry.get("event") == "quality_upgrade_metadata_update_failed" for entry in logs
    )


# --- Defensive helper branches --------------------------------------------


def test_private_parsing_and_snapshot_helpers() -> None:
    assert quality_module._parse_artist_genres(None) is None
    assert quality_module._parse_artist_genres("   ") is None
    assert quality_module._parse_artist_genres('["Rock", " Pop ", "", "  "]') == [
        "Rock",
        "Pop",
    ]
    assert quality_module._parse_artist_genres("[]") is None
    assert quality_module._parse_artist_genres('"Jazz"') == ["Jazz"]
    assert quality_module._parse_artist_genres("Rock, Pop, ,") == ["Rock", "Pop"]
    assert quality_module._parse_artist_genres(", ,") is None

    assert quality_module._audio_content_type_allowed(None) is True
    assert quality_module._audio_content_type_allowed(123) is False
    assert quality_module._audio_content_type_allowed(" ; charset=utf-8") is True
    assert quality_module._audio_content_type_allowed("audio/mpeg") is True
    assert quality_module._audio_content_type_allowed("binary/octet-stream") is True
    assert quality_module._audio_content_type_allowed("text/html") is False

    snapshot = quality_module._snapshot_from_mapping(
        TrackMapping(provider="p", external_id="1", local_path="a.mp3")
    )
    fetched = _track(
        "p",
        "1",
        title="Fetched",
        artist="Fetched Artist",
        duration=123,
        isrc="us1",
        mbid="MBID-1",
    )
    quality_module._fill_snapshot(snapshot, fetched)
    assert snapshot.title == "Fetched"
    assert snapshot.artist == "Fetched Artist"
    assert snapshot.duration_seconds == 123
    assert snapshot.isrc == "US1"
    assert snapshot.musicbrainz_trackid == "mbid-1"
    quality_module._fill_snapshot(snapshot, None)


def test_blank_named_quality_and_enum_candidate_quality() -> None:
    blank = TrackMapping(
        provider="p",
        external_id="1",
        local_path="a.mp3",
        downloaded_quality="   ",
    )
    assert resolve_current_quality(blank) is None
    candidate = Track(
        id="x:1",
        provider="x",
        title="T",
        artist="A",
        downloaded_quality=Quality.LOSSLESS,
    )
    assert resolve_candidate_quality(candidate) == TrackQuality(codec="flac")


@pytest.mark.asyncio
async def test_track_index_default_quality_methods_are_noops() -> None:
    backend = cast(TrackIndex, SimpleNamespace())
    assert (
        await TrackIndex.claim_quality_check(
            backend, "p", "1", now="now", cutoff="cutoff"
        )
        is False
    )
    await TrackIndex.update_quality_result(
        backend,
        "p",
        "1",
        best_quality=None,
        best_provider=None,
        quality_match=None,
    )
    await TrackIndex.update_quality_after_replace(
        backend,
        "p",
        "1",
        content_hash=None,
        file_size=None,
        bitrate=None,
        codec=None,
        quality_checked_at="now",
        best_quality=None,
        best_provider=None,
        quality_match=None,
    )
    await TrackIndex.reset_quality_state(backend, "p", "1")


@pytest.mark.asyncio
async def test_check_track_early_returns_and_failure_isolation(
    tmp_path: Path,
    storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    own = _provider("yandex")
    registry = _registry(own)
    await _seed(storage, tmp_path, external_id="1")

    disabled = _configure(tmp_path, library={"quality_upgrade": {"enabled": False}})
    assert (
        await _service(registry, storage, disabled).check_track("yandex", "1") is False
    )

    no_threshold = _configure(tmp_path, library=_enabled_library(min_quality=None))
    assert (
        await _service(registry, storage, no_threshold).check_track("yandex", "1")
        is False
    )

    settings = _configure(tmp_path, library=_enabled_library())
    service = _service(registry, storage, settings)
    assert await service.check_track("yandex", "missing") is False
    await _seed(
        storage,
        tmp_path,
        external_id="2",
        local_path="missing.mp3",
        write_file=False,
    )
    assert await service.check_track("yandex", "2") is False

    async def broken_get(*args: Any, **kwargs: Any) -> TrackMapping | None:
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(storage, "get", broken_get)
    with capture_logs() as logs:
        assert await service.check_track("yandex", "1") is False
    assert any(
        entry.get("event") == "quality_upgrade_check_failed"
        and entry.get("provider") == "yandex"
        for entry in logs
    )
    monkeypatch.undo()

    monkeypatch.setattr(
        quality_module, "effective_threshold", lambda _settings: "BOGUS"
    )
    assert await service.check_track("yandex", "1") is False


@pytest.mark.asyncio
async def test_service_internal_helpers_defensive_paths(
    tmp_path: Path,
    storage: SQLiteTrackIndex,
) -> None:
    settings = _configure(tmp_path, library=_enabled_library())
    empty_registry = ProviderRegistry()
    naive_now = QualityUpgradeService(
        empty_registry,
        storage,
        now_factory=lambda: datetime(2027, 1, 1),
        settings_getter=lambda: settings,
    )
    assert naive_now._now() == datetime(2027, 1, 1, tzinfo=UTC)
    assert naive_now._participants("yandex") == []
    assert await naive_now._fetch_current_track("missing", "1") is None

    def broken_timeout(_provider_id: str) -> float:
        raise RuntimeError("timeout unavailable")

    broken_registry = cast(
        ProviderRegistry, SimpleNamespace(timeout_for=broken_timeout)
    )
    broken_service = QualityUpgradeService(
        broken_registry, storage, settings_getter=lambda: settings
    )
    assert broken_service._timeout_for("yandex") is None

    non_callable_registry = cast(
        ProviderRegistry, SimpleNamespace(timeout_for="not-callable")
    )
    assert (
        QualityUpgradeService(
            non_callable_registry, storage, settings_getter=lambda: settings
        )._timeout_for("yandex")
        is None
    )

    persisted_path = tmp_path / "persisted" / "Artist" / "Persisted.mp3"
    persisted_path.parent.mkdir(parents=True)
    persisted_path.write_bytes(b"persisted")
    mapping = TrackMapping(
        provider="p", external_id="1", local_path="Artist/Persisted.mp3"
    )
    assert naive_now._local_location(mapping, settings) == (
        "persisted",
        "Artist/Persisted.mp3",
        persisted_path,
    )
    assert (
        naive_now._local_location(
            TrackMapping(provider="p", external_id="1", local_path=""), settings
        )
        is None
    )
    provider_stub = cast(MusicProvider, SimpleNamespace(id="p"))
    assert (
        quality_module._extract_external_id(
            provider_stub, cast(Track, SimpleNamespace(id=123))
        )
        is None
    )


@pytest.mark.asyncio
async def test_fetch_failure_and_search_result_shapes(
    tmp_path: Path,
    storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _configure(tmp_path, library=_enabled_library())
    failing = _provider("yandex", get_track_error=RuntimeError("lookup down"))
    service = _service(_registry(failing), storage, settings)
    with capture_logs() as logs:
        assert await service._fetch_current_track("yandex", "1") is None
    assert any(
        entry.get("event") == "quality_upgrade_current_get_track_failed"
        for entry in logs
    )

    other = _provider("other")
    service = _service(_registry(_provider("yandex"), other), storage, settings)

    async def return_none(query: str, *, limit: int = 20) -> Any:
        return None

    monkeypatch.setattr(other, "search", return_none)
    assert (
        await service._search_participant(
            other,
            "query",
            provider_id="yandex",
            external_id="1",
            phase="isrc",
        )
        == []
    )

    async def return_tuple(query: str, *, limit: int = 20) -> Any:
        return (_track("other", "1"), "ignored")

    monkeypatch.setattr(other, "search", return_tuple)
    hits = await service._search_participant(
        other, "query", provider_id="yandex", external_id="1", phase="isrc"
    )
    assert [hit.id for hit in hits] == ["other:1"]

    async def return_scalar(query: str, *, limit: int = 20) -> Any:
        return "unexpected"

    monkeypatch.setattr(other, "search", return_scalar)
    assert (
        await service._search_participant(
            other,
            "query",
            provider_id="yandex",
            external_id="1",
            phase="isrc",
        )
        == []
    )


@pytest.mark.asyncio
async def test_matching_ignores_hits_without_external_id_or_quality(
    tmp_path: Path, storage: SQLiteTrackIndex
) -> None:
    settings = _configure(tmp_path, library=_enabled_library())
    own = _provider("yandex")

    await _seed(storage, tmp_path, external_id="isrc", isrc="US1")
    other_isrc = _provider(
        "other",
        search_map={
            "US1": [
                _track("other", "", isrc="US1", bitrate=320000, codec="mp3"),
            ]
        },
    )
    service = _service(_registry(own, other_isrc), storage, settings)
    assert await service.check_track("yandex", "isrc") is True
    assert other_isrc.search_calls == [("US1", 10)]

    await _seed(storage, tmp_path, external_id="mbid", isrc=None)
    own_mbid = _provider(
        "yandex",
        get_track_map={
            "mbid": _track("yandex", "mbid", isrc=None, mbid="MBID-1"),
        },
    )
    other_mbid = _provider(
        "other",
        search_map={
            "mbid-1": [
                _track("other", "", mbid="MBID-1"),
                _track("other", "no-quality", mbid="MBID-1"),
            ]
        },
    )
    service = _service(_registry(own_mbid, other_mbid), storage, settings)
    assert await service.check_track("yandex", "mbid") is True
    assert other_mbid.search_calls == [("mbid-1", 10)]

    settings = _configure(
        tmp_path, library=_enabled_library(match_mode="exact+fallback")
    )
    await _seed(storage, tmp_path, external_id="fallback", isrc=None)
    own_fallback = _provider("yandex")
    other_fallback = _provider(
        "other",
        search_map={
            "Stored Artist Stored Song": [
                _track(
                    "other",
                    "",
                    title="Stored Song",
                    artist="Stored Artist",
                    duration=200,
                ),
                _track(
                    "other",
                    "no-quality",
                    title="Stored Song",
                    artist="Stored Artist",
                    duration=200,
                ),
            ]
        },
    )
    service = _service(_registry(own_fallback, other_fallback), storage, settings)
    assert await service.check_track("yandex", "fallback") is True
    assert other_fallback.search_calls == [("Stored Artist Stored Song", 10)]
    got = await storage.get("yandex", "fallback")
    assert got is not None
    assert got.best_quality is None


@pytest.mark.asyncio
async def test_hooks_propagate_cancellation_and_schedule_guard(
    tmp_path: Path,
    storage: SQLiteTrackIndex,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    own = _provider("yandex")
    settings = _configure(tmp_path, library=_enabled_library())
    service = _service(_registry(own), storage, settings)

    async def cancelled(*args: Any, **kwargs: Any) -> Any:
        raise asyncio.CancelledError

    monkeypatch.setattr(service, "_schedule", cancelled)
    with pytest.raises(asyncio.CancelledError):
        await service.trigger_after_playback("yandex:1")
    with pytest.raises(asyncio.CancelledError):
        await service.notify_download_completed("yandex", "1")

    disabled = _configure(tmp_path, library={"quality_upgrade": {"enabled": False}})
    assert (
        await _service(_registry(own), storage, disabled)._schedule("yandex", "1")
        is None
    )
