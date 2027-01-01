"""CLI tests for shared batch ``subshim library upgrade`` (ADR-0038 section 7)."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, ClassVar

import pytest
import yaml
from rich.console import Console
from typer.testing import CliRunner

import subshim.cli.main as main_module
import subshim.services.quality_upgrade as quality_module
from subshim.cli.main import _library_upgrade, app
from subshim.core.config import load_config
from subshim.core.models import Quality, StreamHandle, Track
from subshim.core.provider import MusicProvider, ProviderFeature, ProviderRegistry
from subshim.core.storage import TrackMapping
from subshim.storage.sqlite import SQLiteTrackIndex

runner = CliRunner()


class FakeProvider(MusicProvider):
    id = "other"
    name = "Other"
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
        search_map: dict[str, list[Track]] | None = None,
        chunks: list[bytes] | None = None,
        fail_ids: set[str] | None = None,
    ) -> None:
        self.search_map = search_map or {}
        self.chunks = chunks or [b"new-flac"]
        self.fail_ids = fail_ids or set()
        self.search_queries: list[str] = []
        self.open_ids: list[str] = []

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        self.search_queries.append(query)
        return list(self.search_map.get(query, []))

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Any:
        return None

    async def get_artist(self, artist_id: str) -> Any:
        return None

    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        self.open_ids.append(track_id)
        if track_id in self.fail_ids:
            raise RuntimeError("upstream down")

        async def gen() -> AsyncIterator[bytes]:
            for chunk in self.chunks:
                yield chunk

        return StreamHandle(
            gen(), "audio/flac", sum(len(chunk) for chunk in self.chunks)
        )


def _track(
    external_id: str,
    *,
    isrc: str | None = "US1",
    bitrate: int = 1411000,
    codec: str = "flac",
) -> Track:
    return Track(
        id=f"other:{external_id}",
        provider="other",
        title="Song",
        artist="Artist",
        duration_seconds=200,
        isrc=isrc,
        bitrate=bitrate,
        codec=codec,
    )


def _registry(provider: FakeProvider) -> ProviderRegistry:
    registry = ProviderRegistry()
    registry.register(provider, default=True, search_target=True)
    return registry


def _write_config(
    tmp_path: Path,
    *,
    library_min: str | None = "FLAC",
    upgrade_min: str | None = None,
    enabled: bool = True,
    match_mode: str = "exact",
    ttl_days: int = 30,
) -> Path:
    downloads = tmp_path / "downloads"
    persisted = tmp_path / "persisted"
    downloads.mkdir(exist_ok=True)
    persisted.mkdir(exist_ok=True)
    library: dict[str, Any] = {
        "quality_upgrade": {
            "enabled": enabled,
            "on_playback": True,
            "match_mode": match_mode,
            "ttl_days": ttl_days,
        }
    }
    if library_min is not None:
        library["min_quality"] = library_min
    if upgrade_min is not None:
        library["quality_upgrade"]["min_quality"] = upgrade_min
    data = {
        "upstreams": [
            {
                "name": "test",
                "type": "local",
                "default": True,
                "priority": 10,
            }
        ],
        "clients": [{"username": "testuser", "password": "testpass"}],
        "storage": {"sqlite_path": str(tmp_path / "state.db")},
        "download": {
            "downloads_dir": str(downloads),
            "persisted_dir": str(persisted),
        },
        "library": library,
        "tagging": {"enabled": False, "embed_cover": False},
    }
    config_path = tmp_path / "config.yaml"
    config_path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return config_path


async def _seed_state(
    db_path: Path,
    tmp_path: Path,
    *,
    provider: str = "yandex",
    external_id: str = "1",
    local_path: str = "Artist/Track.mp3",
    content: bytes = b"old-mp3",
    **overrides: Any,
) -> None:
    index = SQLiteTrackIndex(str(db_path))
    await index.initialize()
    try:
        fields: dict[str, Any] = {
            "provider": provider,
            "external_id": external_id,
            "local_path": local_path,
            "title": "Song",
            "artist": "Artist",
            "duration_seconds": 200,
            "downloaded_quality": "unknown",
            "downloaded_at": "2026-01-01T00:00:00Z",
            "bitrate": 128000,
            "codec": "mp3",
            "isrc": "US1",
        }
        fields.update(overrides)
        path = tmp_path / "downloads" / local_path.replace("\\", "/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        await index.upsert(TrackMapping(**fields))
    finally:
        await index.close()


async def _seed_index_file(
    index_db: Path,
    *,
    local_path: str,
    content: bytes,
    external_id: str = "1",
) -> None:
    from subshim.storage.sqlite_index import LibraryIndexStore

    store = LibraryIndexStore(index_db)
    await store.initialize()
    try:
        await store.upsert_file(
            root="downloads",
            local_path=local_path,
            provider="yandex",
            external_id=external_id,
            file_size=len(content),
            mtime_ns=1_700_000_000_000_000_000,
            content_hash=hashlib.sha256(content).hexdigest(),
            first_seen_at="2026-01-01T00:00:00Z",
            last_seen_at="2026-01-01T00:00:00Z",
            last_scan_id=1,
        )
    finally:
        await store.close()


def _capture_console(
    monkeypatch: pytest.MonkeyPatch,
    buf: io.StringIO,
) -> None:
    monkeypatch.setattr(
        main_module,
        "console",
        Console(
            file=buf,
            width=240,
            force_terminal=False,
            color_system=None,
        ),
    )


@pytest.mark.asyncio
async def test_min_quality_absent_json_and_table_no_db_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _write_config(tmp_path, library_min=None)
    db_path = tmp_path / "does-not-exist.db"
    captured: dict[str, Any] = {}

    def fake_print_json(data: object) -> None:
        assert isinstance(data, dict)
        captured.update(data)

    monkeypatch.setattr(main_module.console, "print_json", fake_print_json)
    await _library_upgrade(config_path, db_path=db_path, json=True)
    assert captured == {"schema_version": 1, "min_quality": None, "candidates": []}
    assert not db_path.exists()

    buf = io.StringIO()
    _capture_console(monkeypatch, buf)
    await _library_upgrade(config_path, db_path=db_path, json=False)
    assert "min_quality is not set" in buf.getvalue()
    assert not db_path.exists()


@pytest.mark.asyncio
async def test_disabled_upgrade_prints_message_and_never_touches_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _write_config(tmp_path, enabled=False, library_min="FLAC")
    db_path = tmp_path / "does-not-exist.db"
    captured: dict[str, Any] = {}

    def fake_print_json(data: object) -> None:
        assert isinstance(data, dict)
        captured.update(data)

    monkeypatch.setattr(main_module.console, "print_json", fake_print_json)
    await _library_upgrade(config_path, db_path=db_path, json=True)
    assert captured == {"schema_version": 1, "min_quality": "FLAC", "candidates": []}
    assert not db_path.exists()

    buf = io.StringIO()
    _capture_console(monkeypatch, buf)
    await _library_upgrade(config_path, db_path=db_path, json=False)
    assert "quality upgrade is disabled" in buf.getvalue()
    assert not db_path.exists()


@pytest.mark.asyncio
async def test_dry_run_cli_serializes_state_db_candidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _write_config(tmp_path, library_min="MP3_320")
    load_config(config_path)
    state_db = tmp_path / "state.db"
    await _seed_state(state_db, tmp_path)
    provider = FakeProvider(
        search_map={"US1": [_track("c1", isrc="US1", bitrate=320000, codec="mp3")]}
    )
    captured: dict[str, Any] = {}

    def fake_print_json(data: object) -> None:
        assert isinstance(data, dict)
        captured.update(data)

    monkeypatch.setattr(main_module.console, "print_json", fake_print_json)
    await _library_upgrade(
        config_path,
        db_path=state_db,
        json=True,
        registry=_registry(provider),
    )

    assert captured["schema_version"] == 1
    assert captured["min_quality"] == "MP3_320"
    assert "summary" not in captured
    assert len(captured["candidates"]) == 1
    entry = captured["candidates"][0]
    assert entry["provider"] == "yandex"
    assert entry["external_id"] == "1"
    assert entry["local_path"] == "Artist/Track.mp3"
    assert entry["current_quality"] == "mp3:128000"
    assert entry["threshold"] == "MP3_320"
    assert entry["upgrade_available"] is True
    assert entry["status"] == "available"
    assert entry["best_quality"] == "mp3:320000"
    assert entry["best_provider"] == "other"
    assert entry["quality_checked_at"] is None
    assert entry["error"] is None
    assert provider.search_queries == ["US1"]
    assert provider.open_ids == []


@pytest.mark.asyncio
async def test_apply_cli_reports_failure_and_continues_with_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _write_config(tmp_path, library_min="FLAC")
    load_config(config_path)
    state_db = tmp_path / "state.db"
    old1, old2 = b"old-one", b"old-two"
    new2 = b"new-two-flac"
    await _seed_state(
        state_db,
        tmp_path,
        external_id="1",
        local_path="Artist/One.mp3",
        isrc="US1",
        content=old1,
    )
    await _seed_state(
        state_db,
        tmp_path,
        external_id="2",
        local_path="Artist/Two.mp3",
        isrc="US2",
        content=old2,
    )
    await _seed_index_file(
        state_db.parent / "library-index.db",
        local_path="Artist/Two.mp3",
        content=old2,
        external_id="2",
    )
    provider = FakeProvider(
        search_map={
            "US1": [_track("bad", isrc="US1")],
            "US2": [_track("good", isrc="US2")],
        },
        chunks=[new2],
        fail_ids={"bad"},
    )
    monkeypatch.setattr(
        quality_module,
        "read_audio_info",
        lambda path: __import__("types").SimpleNamespace(bitrate=1411000, codec="flac"),
    )
    captured: dict[str, Any] = {}

    def fake_print_json(data: object) -> None:
        assert isinstance(data, dict)
        captured.update(data)

    monkeypatch.setattr(main_module.console, "print_json", fake_print_json)
    await _library_upgrade(
        config_path,
        db_path=state_db,
        json=True,
        apply=True,
        registry=_registry(provider),
    )

    assert captured["summary"] == {"applied": 1, "failed": 1, "skipped": 0}
    failed, applied = captured["candidates"]
    assert failed["status"] == "failed"
    assert failed["upgrade_available"] is True
    assert failed["error"] is not None
    assert "provider=other/FakeProvider" in failed["candidate"]
    assert "track=bad" in failed["candidate"]
    assert failed["candidate"] in failed["error"]
    assert applied["status"] == "applied"
    assert applied["error"] is None
    assert applied["quality_checked_at"] is not None
    assert (tmp_path / "downloads" / "Artist" / "One.mp3").read_bytes() == old1
    assert (tmp_path / "downloads" / "Artist" / "Two.mp3").read_bytes() == new2


@pytest.mark.asyncio
async def test_apply_cli_skipped_summary_and_table_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _write_config(tmp_path, library_min="FLAC")
    load_config(config_path)
    state_db = tmp_path / "state.db"
    await _seed_state(state_db, tmp_path)
    provider = FakeProvider(search_map={})
    captured: dict[str, Any] = {}

    def fake_print_json(data: object) -> None:
        assert isinstance(data, dict)
        captured.update(data)

    monkeypatch.setattr(main_module.console, "print_json", fake_print_json)
    await _library_upgrade(
        config_path,
        db_path=state_db,
        json=True,
        apply=True,
        registry=_registry(provider),
    )
    assert captured["summary"] == {"applied": 0, "failed": 0, "skipped": 1}
    assert captured["candidates"][0]["status"] == "skipped"
    assert captured["candidates"][0]["candidate"] is None

    buf = io.StringIO()
    _capture_console(monkeypatch, buf)
    await _library_upgrade(
        config_path,
        db_path=state_db,
        json=False,
        apply=True,
        registry=_registry(provider),
    )
    # The fresh row is no longer eligible, so the table has no rows but still
    # prints the summary line.
    assert "Applied: 0, Failed: 0, Skipped: 0" in buf.getvalue()


@pytest.mark.asyncio
async def test_apply_cli_appends_identity_to_error_without_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from subshim.storage.sqlite_index import LibraryIndexStore

    config_path = _write_config(tmp_path, library_min="FLAC")
    load_config(config_path)
    state_db = tmp_path / "state.db"
    old = b"old-one"
    await _seed_state(state_db, tmp_path, external_id="1", content=old)
    provider = FakeProvider(search_map={"US1": [_track("good", isrc="US1")]})

    async def broken_initialize(self: LibraryIndexStore) -> None:
        raise RuntimeError("index boom")

    monkeypatch.setattr(LibraryIndexStore, "initialize", broken_initialize)
    captured: dict[str, Any] = {}

    def fake_print_json(data: object) -> None:
        assert isinstance(data, dict)
        captured.update(data)

    monkeypatch.setattr(main_module.console, "print_json", fake_print_json)
    await _library_upgrade(
        config_path,
        db_path=state_db,
        json=True,
        apply=True,
        registry=_registry(provider),
    )
    failed = captured["candidates"][0]
    assert captured["summary"] == {"applied": 0, "failed": 1, "skipped": 0}
    assert failed["status"] == "failed"
    assert failed["error"] == ("index boom (provider=other/FakeProvider, track=good)")
    assert (tmp_path / "downloads" / "Artist" / "Track.mp3").read_bytes() == old


@pytest.mark.asyncio
async def test_dry_run_table_renders_candidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _write_config(tmp_path, library_min="MP3_320")
    load_config(config_path)
    state_db = tmp_path / "state.db"
    await _seed_state(state_db, tmp_path)
    provider = FakeProvider(
        search_map={"US1": [_track("c1", bitrate=320000, codec="mp3")]}
    )
    buf = io.StringIO()
    _capture_console(monkeypatch, buf)
    await _library_upgrade(
        config_path,
        db_path=state_db,
        json=False,
        registry=_registry(provider),
    )
    output = buf.getvalue()
    assert "Artist/Track.mp3" in output
    assert "MP3_320" in output
    assert "yes" in output


def test_upgrade_cli_loads_config_before_settings_and_defaults_to_state_db(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from subshim.core import config as cfg
    from subshim.core.provider_registry import ProviderCandidateRegistry

    monkeypatch.setattr(cfg, "settings", None)

    async def no_discovered(
        self: ProviderCandidateRegistry,
        registry: ProviderRegistry,
        settings: Any,
    ) -> None:
        assert settings.storage.sqlite_path == str(tmp_path / "state.db")

    monkeypatch.setattr(ProviderCandidateRegistry, "load_discovered", no_discovered)
    config = _write_config(tmp_path, library_min="LOSSLESS")
    state_db = tmp_path / "state.db"
    asyncio.run(
        _seed_state(
            state_db,
            tmp_path,
            downloaded_quality="MP3_128",
        )
    )

    buf = io.StringIO()
    _capture_console(monkeypatch, buf)
    result = runner.invoke(
        app,
        [
            "library",
            "upgrade",
            "--config",
            str(config),
            "--json",
            "--max-candidates",
            "1",
        ],
    )
    assert result.exit_code == 0, result.output
    data = json.loads(buf.getvalue())
    assert data["schema_version"] == 1
    assert data["min_quality"] == "LOSSLESS"
    assert [c["local_path"] for c in data["candidates"]] == ["Artist/Track.mp3"]
    assert not (tmp_path / "library-index.db").exists()


def test_upgrade_cli_rejects_max_candidates_below_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _write_config(tmp_path)
    buf = io.StringIO()
    _capture_console(monkeypatch, buf)
    result = runner.invoke(
        app,
        [
            "library",
            "upgrade",
            "--config",
            str(config),
            "--max-candidates",
            "0",
        ],
    )
    assert result.exit_code == 1
    assert "must be at least 1" in buf.getvalue()


@pytest.mark.asyncio
async def test_cli_threshold_override_and_db_flag_is_state_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _write_config(tmp_path, library_min="MP3_320", upgrade_min="FLAC")
    load_config(config_path)
    explicit_db = tmp_path / "custom-state.db"
    await _seed_state(
        explicit_db,
        tmp_path,
        downloaded_quality="MP3_320",
        bitrate=320000,
    )
    provider = FakeProvider(search_map={})
    captured: dict[str, Any] = {}

    def fake_print_json(data: object) -> None:
        assert isinstance(data, dict)
        captured.update(data)

    monkeypatch.setattr(main_module.console, "print_json", fake_print_json)
    await _library_upgrade(
        config_path,
        db_path=explicit_db,
        json=True,
        registry=_registry(provider),
    )
    assert captured["min_quality"] == "FLAC"
    assert [c["external_id"] for c in captured["candidates"]] == ["1"]
    assert captured["candidates"][0]["threshold"] == "FLAC"
    assert not (tmp_path / "state.db").exists()
    assert provider.search_queries == ["US1"]


@pytest.mark.asyncio
async def test_dry_run_missing_state_db_is_not_created(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _write_config(tmp_path, library_min="FLAC")
    load_config(config_path)
    missing_db = tmp_path / "missing-state.db"
    provider = FakeProvider(search_map={})
    captured: dict[str, Any] = {}

    def fake_print_json(data: object) -> None:
        assert isinstance(data, dict)
        captured.update(data)

    monkeypatch.setattr(main_module.console, "print_json", fake_print_json)
    await _library_upgrade(
        config_path,
        db_path=missing_db,
        json=True,
        registry=_registry(provider),
    )
    assert captured["candidates"] == []
    assert not missing_db.exists()
    assert provider.search_queries == []
