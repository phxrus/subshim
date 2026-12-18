"""Tests for `subshim library upgrade --dry-run` (task 3.2.2, ADR-0015).

``--dry-run`` is the default and only mode; it reports upgrade candidates
without writing anything. ``library.min_quality`` absent prints
``min_quality is not set`` and never lists the whole library.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

import subshim.cli.main as main_module
from subshim.cli.main import _library_upgrade, app
from subshim.core.config import load_config
from subshim.core.models import Quality, StreamHandle, Track
from subshim.core.provider import MusicProvider, ProviderFeature, ProviderRegistry
from subshim.core.storage import TrackMapping
from subshim.storage.sqlite import SQLiteTrackIndex

runner = CliRunner()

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
        # Records every write/delete call so dry-run tests can assert
        # none were made (rather than inferring read-only from the source).
        self.write_calls: list[str] = []

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return list(self._tracks)

    async def write_track(self, track_id: str, data: bytes) -> None:
        self.write_calls.append(f"write_track({track_id})")

    async def delete_track(self, track_id: str) -> None:
        self.write_calls.append(f"delete_track({track_id})")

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

    await _library_upgrade(config_path, db_path=lib_db, json=True)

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

    await _library_upgrade(config_path, db_path=lib_db, json=True, registry=registry)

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

    await _library_upgrade(config_path, db_path=lib_db, json=True, registry=registry)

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

    await _library_upgrade(config_path, db_path=lib_db, json=True, registry=registry)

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

    await _library_upgrade(config_path, db_path=lib_db, json=True, registry=registry)

    assert captured.get("schema_version") == 1
    assert captured.get("min_quality") == "LOSSLESS"


def test_upgrade_cli_loads_config_before_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``library upgrade`` loads config itself; the session fixture is not relied on.

    Reproduces the real CLI path: load_config() has not been called, so
    subshim.core.config.settings is None and get_settings() would raise
    RuntimeError("Config not loaded...") unless the command loads it first.

    Fails if the load_config() call is removed from library_upgrade: then the
    command exits non-zero.

    Does not rely on the session-autouse fixture in tests/conftest.py: the
    module-level settings are reset before invoking the app.
    """
    from subshim.core import config as cfg

    # Reset module-level settings so no prior load_config() (e.g. from another
    # test or the session fixture) leaks into this run.
    monkeypatch.setattr(cfg, "settings", None)

    # Write a minimal valid config so load_config() succeeds.
    config = tmp_path / "config.yaml"
    _write_config(config, "library:\n  min_quality: LOSSLESS")

    lib_db = tmp_path / "library.db"
    asyncio.run(_seed_track(lib_db, "low.mp3", downloaded_quality="MP3_128"))

    result = runner.invoke(
        app,
        [
            "library",
            "upgrade",
            "--config",
            str(config),
            "--db",
            str(lib_db),
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["schema_version"] == 1
    assert data["min_quality"] == "LOSSLESS"
    assert [c["local_path"] for c in data["candidates"]] == ["low.mp3"]


@pytest.mark.asyncio
async def test_min_quality_absent_non_json_prints_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``library upgrade`` without min_quality prints a message in table mode.

    Covers the non-JSON branch: min_quality is None, so it returns before
    touching the database; db_path is intentionally not passed.
    """
    config_path = tmp_path / "config.yaml"
    _write_config(config_path)  # no library.min_quality -> None
    load_config(config_path)

    buf = io.StringIO()
    import subshim.cli.main as main_module

    monkeypatch.setattr(main_module.console, "file", buf)

    await _library_upgrade(config_path, json=False)

    assert "min_quality is not set" in buf.getvalue()


@pytest.mark.asyncio
async def test_non_json_renders_candidate_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``library upgrade`` renders the candidate table in table mode.

    Passes db_path=None so the default data_dir path is used (SUBSHIM_DATA_DIR
    points at tmp_path), covering the default-db branch and the table render.
    """
    lib_db = tmp_path / "library-index.db"
    await _seed_track(lib_db, "low.mp3", downloaded_quality="MP3_128")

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

    monkeypatch.setenv("SUBSHIM_DATA_DIR", str(tmp_path))

    buf = io.StringIO()
    import subshim.cli.main as main_module

    main_module.console.file = buf

    await _library_upgrade(config_path, db_path=None, json=False, registry=registry)

    output = buf.getvalue()
    assert "low.mp3" in output
    assert "yes" in output


@pytest.mark.asyncio
async def test_dry_run_does_not_modify_index_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dry run leaves the index row count unchanged (read-only proven on the DB).

    Counts tracks before and after the run; any future write call would change
    the count and fail this test.
    """
    lib_db = tmp_path / "library.db"
    await _seed_track(lib_db, "low.mp3", downloaded_quality="MP3_128")

    config_path = tmp_path / "config.yaml"
    _write_config(config_path, "library:\n  min_quality: LOSSLESS")
    load_config(config_path)

    provider = FakeProvider([])
    registry = FakeRegistry(provider)

    monkeypatch.setenv("SUBSHIM_DATA_DIR", str(tmp_path))

    index_before = SQLiteTrackIndex(str(lib_db))
    await index_before.initialize()
    before = await index_before.count()
    await index_before.close()

    await _library_upgrade(config_path, db_path=lib_db, json=False, registry=registry)

    index_after = SQLiteTrackIndex(str(lib_db))
    await index_after.initialize()
    after = await index_after.count()
    await index_after.close()

    assert before == after == 1


@pytest.mark.asyncio
async def test_dry_run_invoke_no_provider_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dry run never calls provider write/delete methods.

    Asserts on the fake's recorded calls rather than on the absence of a line
    in the source, so a future write call would fail this test.
    """
    lib_db = tmp_path / "library.db"
    await _seed_track(lib_db, "low.mp3", downloaded_quality="MP3_128")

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

    monkeypatch.setenv("SUBSHIM_DATA_DIR", str(tmp_path))

    buf = io.StringIO()
    import subshim.cli.main as main_module

    main_module.console.file = buf

    await _library_upgrade(config_path, db_path=lib_db, json=False, registry=registry)

    assert provider.write_calls == []
    # Still produces normal output: the dry run reports candidates, nothing more.
    assert "low.mp3" in buf.getvalue()


class ApplyProvider(FakeProvider):
    capabilities = frozenset({ProviderFeature.STREAM})

    def __init__(
        self, hits: list[Track], data: bytes, *, fail: set[str] | None = None
    ) -> None:
        super().__init__(hits)
        self.data, self.fail = data, fail or set()
        self.search_calls = 0

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        self.search_calls += 1
        if not self._tracks:
            return []
        return [self._tracks[(self.search_calls - 1) % len(self._tracks)]]

    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        if track_id in self.fail:
            raise RuntimeError("upstream down")

        async def gen() -> AsyncIterator[bytes]:
            yield self.data

        return StreamHandle(gen(), "audio/mpeg", len(self.data))


def _apply_config(tmp_path: Path) -> tuple[Path, Path]:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    cfg = tmp_path / "config.yaml"
    _write_config(
        cfg,
        "library:\n  min_quality: LOSSLESS\n"
        f"download:\n  downloads_dir: '{downloads.as_posix()}'\n"
        f"  persisted_dir: '{(tmp_path / 'persisted').as_posix()}'",
    )
    return cfg, downloads


def _flac_hit(track_id: str) -> Track:
    return Track(
        id=f"fake:{track_id}", provider="fake", title="", artist="", codec="flac"
    )


@pytest.mark.asyncio
async def test_apply_replaces_and_continues_after_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, downloads = _apply_config(tmp_path)
    monkeypatch.setenv("SUBSHIM_DATA_DIR", str(tmp_path))
    lib_db = tmp_path / "library.db"
    for name in ("a.mp3", "b.mp3"):
        await _seed_track(lib_db, f"artist/{name}")
        path = downloads / "artist" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"old")
    provider = ApplyProvider(
        [_flac_hit("bad-1"), _flac_hit("good-2")], b"new", fail={"bad-1"}
    )
    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        main_module.console, "print_json", lambda data: captured.update(data)
    )
    await _library_upgrade(
        cfg, db_path=lib_db, json=True, apply=True, registry=FakeRegistry(provider)
    )

    assert captured["summary"] == {"applied": 1, "failed": 1, "skipped": 0}
    applied, failed = sorted(captured["candidates"], key=lambda r: r["status"])
    assert failed["candidate"] == "provider=fake/ApplyProvider, track=bad-1"
    assert failed["candidate"] in failed["error"]
    assert (downloads / applied["local_path"]).read_bytes() == b"new"
    assert (downloads / failed["local_path"]).read_bytes() == b"old"
    conn = sqlite3.connect(tmp_path / "library-index.db")
    assert conn.execute(
        "SELECT content_hash FROM library_files WHERE local_path = ?",
        (applied["local_path"],),
    ).fetchone() == (hashlib.sha256(b"new").hexdigest(),)


@pytest.mark.asyncio
async def test_apply_search_is_bounded_by_max_candidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, _ = _apply_config(tmp_path)
    monkeypatch.setenv("SUBSHIM_DATA_DIR", str(tmp_path))
    lib_db = tmp_path / "library.db"
    for index in range(5):
        await _seed_track(lib_db, f"artist/t{index}.mp3")
    provider = ApplyProvider([], b"unused")
    await _library_upgrade(
        cfg,
        db_path=lib_db,
        apply=True,
        max_candidates=3,
        registry=FakeRegistry(provider),
    )
    assert provider.search_calls == 3


class WrongSizeProvider(ApplyProvider):
    """Provider whose declared ``content_length`` exceeds the yielded bytes."""

    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        if track_id in self.fail:
            raise RuntimeError("upstream down")

        async def gen() -> AsyncIterator[bytes]:
            yield self.data

        return StreamHandle(gen(), "audio/mpeg", len(self.data) + 999)


@pytest.mark.asyncio
async def test_apply_download_failure_keeps_old_file_and_no_part_leftover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """open_stream failure: old file intact, no .part-* leftover."""
    cfg, downloads = _apply_config(tmp_path)
    monkeypatch.setenv("SUBSHIM_DATA_DIR", str(tmp_path))
    lib_db = tmp_path / "library.db"
    await _seed_track(lib_db, "artist/bad.mp3")
    track_file = downloads / "artist" / "bad.mp3"
    track_file.parent.mkdir(parents=True, exist_ok=True)
    track_file.write_bytes(b"old")

    provider = ApplyProvider([_flac_hit("bad-1")], b"new", fail={"bad-1"})
    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        main_module.console, "print_json", lambda data: captured.update(data)
    )

    await _library_upgrade(
        cfg, db_path=lib_db, json=True, apply=True, registry=FakeRegistry(provider)
    )

    assert captured["summary"] == {"applied": 0, "failed": 1, "skipped": 0}
    failed = captured["candidates"][0]
    assert failed["status"] == "failed"
    assert "open_stream failed" in failed["error"]
    assert track_file.read_bytes() == b"old"
    assert list(downloads.glob("**/*.part-*")) == []


@pytest.mark.asyncio
async def test_apply_size_mismatch_keeps_old_file_and_cleans_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """size mismatch: old file intact, temp cleaned."""
    cfg, downloads = _apply_config(tmp_path)
    monkeypatch.setenv("SUBSHIM_DATA_DIR", str(tmp_path))
    lib_db = tmp_path / "library.db"
    await _seed_track(lib_db, "artist/bad.mp3")
    track_file = downloads / "artist" / "bad.mp3"
    track_file.parent.mkdir(parents=True, exist_ok=True)
    track_file.write_bytes(b"old")

    provider = WrongSizeProvider([_flac_hit("bad-1")], b"new")
    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        main_module.console, "print_json", lambda data: captured.update(data)
    )

    await _library_upgrade(
        cfg, db_path=lib_db, json=True, apply=True, registry=FakeRegistry(provider)
    )

    assert captured["summary"] == {"applied": 0, "failed": 1, "skipped": 0}
    failed = captured["candidates"][0]
    assert failed["status"] == "failed"
    assert "size mismatch" in failed["error"]
    assert track_file.read_bytes() == b"old"
    assert list(downloads.glob("**/*.part-*")) == []


@pytest.mark.asyncio
async def test_apply_move_failure_keeps_old_file_and_surfaces_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """move failure: old file intact, error surfaced."""
    cfg, downloads = _apply_config(tmp_path)
    monkeypatch.setenv("SUBSHIM_DATA_DIR", str(tmp_path))
    lib_db = tmp_path / "library.db"
    await _seed_track(lib_db, "artist/bad.mp3")
    track_file = downloads / "artist" / "bad.mp3"
    track_file.parent.mkdir(parents=True, exist_ok=True)
    track_file.write_bytes(b"old")

    provider = ApplyProvider([_flac_hit("bad-1")], b"new")

    def boom(*args: object, **kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("subshim.services.replace.shutil.move", boom)

    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        main_module.console, "print_json", lambda data: captured.update(data)
    )

    await _library_upgrade(
        cfg, db_path=lib_db, json=True, apply=True, registry=FakeRegistry(provider)
    )

    assert captured["summary"] == {"applied": 0, "failed": 1, "skipped": 0}
    failed = captured["candidates"][0]
    assert failed["status"] == "failed"
    assert "Failed to move old file to trash" in failed["error"]
    assert track_file.read_bytes() == b"old"
