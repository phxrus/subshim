"""Tests for `subshim library upgrade --dry-run` (task 3.2.2, ADR-0015).

``--dry-run`` is the default and only mode; it reports upgrade candidates
without writing anything. ``library.min_quality`` absent prints
``min_quality is not set`` and never lists the whole library.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from subshim.cli.main import _library_upgrade
from subshim.core.config import load_config
from subshim.core.models import Quality, StreamHandle, Track
from subshim.core.provider import MusicProvider, ProviderRegistry
from subshim.core.storage import TrackMapping
from subshim.storage.sqlite import SQLiteTrackIndex

_CONFIG = (
    "upstreams:\n"
    "  - name: test\n"
    "    type: local\n"
    "    default: true\n"
    "    priority: 10\n"
    "clients:\n"
    "  - username: testuser\n"
    "    password: testpass\n"
)


async def _seed_track(
    lib_db: Path,
    local_path: str,
    *,
    provider: str = "test",
    downloaded_quality: str = "MP3_128",
) -> None:
    track_index = SQLiteTrackIndex(str(lib_db))
    try:
        await track_index.initialize()
        await track_index.upsert(
            TrackMapping(
                provider=provider,
                external_id=f"ext-{provider}-{local_path.replace('/', '_')}",
                local_path=local_path,
                title="t",
                artist="a",
                downloaded_quality=downloaded_quality,
                downloaded_at="2026-01-01T00:00:00Z",
            )
        )
    finally:
        await track_index.close()


def _write_config(config_path: Path, extra: str = "") -> None:
    config_path.write_text(_CONFIG + extra + "\n", encoding="utf-8")


class FakeProvider(MusicProvider):
    """A provider whose search returns configured Track objects."""

    id = "fake"

    def __init__(self, tracks: list[Track]) -> None:
        self._tracks = tracks

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return list(self._tracks)

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> None:
        return None

    async def get_artist(self, artist_id: str) -> None:
        return None

    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        return None  # type: ignore[return-value]


class FakeRegistry(ProviderRegistry):
    """A registry returning one fake provider as a search target."""

    def __init__(self, provider: FakeProvider) -> None:
        self._provider = provider

    def search_targets(self) -> list[MusicProvider]:
        return [self._provider]

    def get_default(self) -> FakeProvider | None:
        return self._provider


@pytest.mark.asyncio
async def test_min_quality_absent_prints_and_no_candidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib_db = tmp_path / "library.db"
    await _seed_track(lib_db, "track.flac", downloaded_quality="FLAC")

    config_path = tmp_path / "config.yaml"
    _write_config(config_path)
    load_config(config_path)

    captured: dict[Any, Any] = {}

    def fake_print_json(data: object) -> None:
        if isinstance(data, dict):
            captured.update(data)

    import subshim.cli.main as main_module

    monkeypatch.setattr(main_module.console, "print_json", fake_print_json)

    await _library_upgrade(db_path=lib_db, json=True)

    assert captured.get("min_quality") is None
    assert captured.get("candidates") == []


@pytest.mark.asyncio
async def test_below_threshold_candidates_searched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib_db = tmp_path / "library.db"
    await _seed_track(lib_db, "low.mp3", downloaded_quality="MP3_128")
    await _seed_track(lib_db, "high.flac", downloaded_quality="LOSSLESS")

    config_path = tmp_path / "config.yaml"
    _write_config(config_path, "library:\n  min_quality: LOSSLESS")
    load_config(config_path)

    better = [
        Track(
            id="fake:1",
            provider="fake",
            title="t",
            artist="a",
            bitrate=0,
            codec="flac",
        )
    ]

    provider = FakeProvider(better)
    registry = FakeRegistry(provider)

    captured: dict[Any, Any] = {}

    def fake_print_json(data: object) -> None:
        if isinstance(data, dict):
            captured.update(data)

    import subshim.cli.main as main_module

    monkeypatch.setattr(main_module.console, "print_json", fake_print_json)

    await _library_upgrade(db_path=lib_db, json=True, registry=registry)

    candidates = captured.get("candidates")
    assert candidates is not None
    assert [c["local_path"] for c in candidates] == ["low.mp3"]
    assert candidates[0]["current_quality"] == "MP3_128"
    assert candidates[0]["upgrade_available"] is True


@pytest.mark.asyncio
async def test_at_or_above_threshold_not_candidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib_db = tmp_path / "library.db"
    await _seed_track(lib_db, "lossless.flac", downloaded_quality="LOSSLESS")

    provider = FakeProvider([])
    registry = FakeRegistry(provider)

    config_path = tmp_path / "config.yaml"
    _write_config(config_path, "library:\n  min_quality: LOSSLESS")
    load_config(config_path)

    captured: dict[Any, Any] = {}

    def fake_print_json(data: object) -> None:
        if isinstance(data, dict):
            captured.update(data)

    import subshim.cli.main as main_module

    monkeypatch.setattr(main_module.console, "print_json", fake_print_json)

    await _library_upgrade(db_path=lib_db, json=True, registry=registry)

    assert captured.get("candidates") == []


@pytest.mark.asyncio
async def test_unknown_quality_not_a_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib_db = tmp_path / "library.db"
    await _seed_track(lib_db, "mystery.flac", downloaded_quality="BOGUS")

    provider = FakeProvider([])
    registry = FakeRegistry(provider)

    config_path = tmp_path / "config.yaml"
    _write_config(config_path, "library:\n  min_quality: LOSSLESS")
    load_config(config_path)

    captured: dict[Any, Any] = {}

    def fake_print_json(data: object) -> None:
        if isinstance(data, dict):
            captured.update(data)

    import subshim.cli.main as main_module

    monkeypatch.setattr(main_module.console, "print_json", fake_print_json)

    await _library_upgrade(db_path=lib_db, json=True, registry=registry)

    assert captured.get("candidates") == []


@pytest.mark.asyncio
async def test_json_shape_schema_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib_db = tmp_path / "library.db"
    await _seed_track(lib_db, "track.flac", downloaded_quality="MP3_64")

    config_path = tmp_path / "config.yaml"
    _write_config(config_path, "library:\n  min_quality: LOSSLESS")
    load_config(config_path)

    better = [
        Track(
            id="fake:1",
            provider="fake",
            title="t",
            artist="a",
            bitrate=0,
            codec="flac",
        )
    ]

    provider = FakeProvider(better)
    registry = FakeRegistry(provider)

    captured: dict[Any, Any] = {}

    def fake_print_json(data: object) -> None:
        if isinstance(data, dict):
            captured.update(data)

    import subshim.cli.main as main_module

    monkeypatch.setattr(main_module.console, "print_json", fake_print_json)

    await _library_upgrade(db_path=lib_db, json=True, registry=registry)

    assert captured.get("schema_version") == 1
    assert captured.get("min_quality") == "LOSSLESS"
