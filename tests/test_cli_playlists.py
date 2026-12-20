"""Tests for the `subshim playlists sync` command."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any, ClassVar, cast

import pytest
import yaml
from typer.testing import CliRunner

from subshim.adapters.m3u8 import parse_m3u8
from subshim.cli.main import _playlists_sync, app
from subshim.core.config import load_config
from subshim.core.models import Album, Artist, Playlist, Quality, StreamHandle, Track
from subshim.core.provider import (
    MusicProvider,
    ProviderFeature,
    ProviderRegistry,
)
from subshim.core.storage import TrackIndex, TrackMapping
from subshim.storage.sqlite import SQLiteTrackIndex

runner = CliRunner()


class FakePlaylistProvider(MusicProvider):
    """Fake provider serving playlists by id and raising for selected ids."""

    id = "fake"
    name = "Fake Playlist Provider"
    capabilities: ClassVar[frozenset[ProviderFeature]] = frozenset(
        {ProviderFeature.PLAYLISTS}
    )

    def __init__(
        self,
        playlists: dict[str, Playlist],
        *,
        failing_ids: set[str] | None = None,
    ) -> None:
        self._playlists = playlists
        self._failing_ids = failing_ids or set()
        self.requested_ids: list[str] = []

    async def search(self, query: str, *, limit: int = 20) -> list[Track]:
        return []

    async def get_track(self, track_id: str) -> Track | None:
        return None

    async def get_album(self, album_id: str) -> Album | None:
        return None

    async def get_artist(self, artist_id: str) -> Artist | None:
        return None

    async def get_playlists(self) -> list[Playlist]:
        return list(self._playlists.values())

    async def get_playlist(self, playlist_id: str) -> Playlist | None:
        self.requested_ids.append(playlist_id)
        if playlist_id in self._failing_ids:
            raise RuntimeError(f"upstream down for {playlist_id}")
        return self._playlists.get(playlist_id)

    async def open_stream(
        self, track_id: str, *, quality: Quality | None = None
    ) -> StreamHandle:
        raise NotImplementedError


class _InMemoryTrackIndex:
    """Minimal in-memory TrackIndex used by the injected-dependency test."""

    def __init__(self, mappings: dict[tuple[str, str], TrackMapping]) -> None:
        self._mappings = mappings

    async def get(self, provider: str, external_id: str) -> TrackMapping | None:
        return self._mappings.get((provider, external_id))


@pytest.fixture(autouse=True)
def _restore_cli_state(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep session settings and console state from leaking between tests."""
    import subshim.core.config as cfg_mod
    from subshim.cli.main import console

    monkeypatch.setattr(cfg_mod, "settings", cfg_mod.settings)
    monkeypatch.setattr(console, "_file", None)


def _track(external_id: str) -> Track:
    return Track(
        id=f"fake:{external_id}",
        provider="fake",
        title=f"Track {external_id}",
        artist="Artist",
        duration_seconds=120,
    )


def _playlist(playlist_id: str, *tracks: Track) -> Playlist:
    return Playlist(
        id=f"fake:{playlist_id}",
        provider="fake",
        name=f"Playlist {playlist_id}",
        song_count=len(tracks),
        entries=list(tracks),
    )


def _mapping(external_id: str, local_path: str) -> TrackMapping:
    return TrackMapping(
        provider="fake",
        external_id=external_id,
        local_path=local_path,
        title=f"Track {external_id}",
        artist="Artist",
        downloaded_quality="lossless",
        downloaded_at="2026-01-01T00:00:00Z",
    )


def _entry(name: str, playlist_id: str, output: Path) -> dict[str, str]:
    return {
        "name": name,
        "provider": "fake",
        "playlist_id": playlist_id,
        "output": str(output),
    }


def _write_config(tmp_path: Path, playlists: list[dict[str, str]]) -> Path:
    config_data = {
        "upstreams": [
            {"name": "test", "type": "local", "default": True, "priority": 10}
        ],
        "clients": [{"username": "testuser", "password": "testpass"}],
        "storage": {"sqlite_path": str(tmp_path / "library.db")},
        "download": {
            "downloads_dir": str(tmp_path / "downloads"),
            "persisted_dir": str(tmp_path / "persisted"),
        },
        "playlist_sync": {
            "auto_update": False,
            "interval_seconds": 3600,
            "playlists": playlists,
        },
    }
    config = tmp_path / "config.yaml"
    config.write_text(yaml.safe_dump(config_data), encoding="utf-8")
    return config


def _seed_library(tmp_path: Path, mappings: list[TrackMapping]) -> None:
    for mapping in mappings:
        target = tmp_path / "downloads" / mapping.local_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"audio")

    async def _seed() -> None:
        index = SQLiteTrackIndex(str(tmp_path / "library.db"))
        await index.initialize()
        try:
            for mapping in mappings:
                await index.upsert(mapping)
        finally:
            await index.close()

    asyncio.run(_seed())


def _patch_provider(monkeypatch: pytest.MonkeyPatch, provider: MusicProvider) -> None:
    from subshim.core.provider_registry import ProviderCandidateRegistry

    async def load_discovered(
        self: ProviderCandidateRegistry,
        core_registry: ProviderRegistry,
        settings: Any,
    ) -> None:
        core_registry.register(provider)

    monkeypatch.setattr(ProviderCandidateRegistry, "load_discovered", load_discovered)


def test_help_lists_playlists_sync() -> None:
    """playlists sync: command and flags are visible in --help."""
    result = runner.invoke(app, ["playlists", "sync", "--help"])
    assert result.exit_code == 0
    text = re.sub(r"\x1b\[[0-9;]*m", "", result.output)
    assert "--name" in text
    assert "--apply" in text
    assert "--json" in text


def test_dry_run_default_reports_and_writes_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Plain `playlists sync` is a dry run: counts printed, no file written."""
    provider = FakePlaylistProvider(
        {"good": _playlist("good", _track("a"), _track("b"), _track("missing"))}
    )
    _patch_provider(monkeypatch, provider)
    output = tmp_path / "playlists" / "mix.m3u8"
    _write_config(tmp_path, [_entry("mix", "good", output)])
    _seed_library(
        tmp_path,
        [
            _mapping("a", "Artist/a.flac"),
            _mapping("b", "Artist/b.flac"),
        ],
    )
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["playlists", "sync"])

    assert result.exit_code == 0, result.output
    assert "Playlist sync: mix" in result.output
    assert "fake" in result.output
    assert str(output) in result.output
    for label in ("Added", "Removed", "Moved", "Unchanged", "Missing local"):
        assert label in result.output
    assert "would write" in result.output
    assert "Dry run" in result.output
    assert not output.exists()
    assert not output.parent.exists()


def test_apply_writes_m3u8(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """`--apply` writes the extended M3U8 file with relative path lines."""
    provider = FakePlaylistProvider(
        {"good": _playlist("good", _track("a"), _track("b"))}
    )
    _patch_provider(monkeypatch, provider)
    output = tmp_path / "playlists" / "mix.m3u8"
    _write_config(tmp_path, [_entry("mix", "good", output)])
    _seed_library(
        tmp_path,
        [
            _mapping("a", "Artist/a.flac"),
            _mapping("b", "Artist/b.flac"),
        ],
    )
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["playlists", "sync", "--apply"])

    assert result.exit_code == 0, result.output
    assert output.exists()
    assert "written" in result.output
    assert "Dry run" not in result.output
    text = output.read_text(encoding="utf-8")
    assert text.startswith("#EXTM3U\n#EXTINF:120,Artist - Track a\n")
    assert parse_m3u8(text) == [
        "../downloads/Artist/a.flac",
        "../downloads/Artist/b.flac",
    ]


def test_second_apply_reports_unchanged(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A second `--apply` run reports changed=False and leaves the file alone."""
    provider = FakePlaylistProvider(
        {"good": _playlist("good", _track("a"), _track("b"))}
    )
    _patch_provider(monkeypatch, provider)
    output = tmp_path / "playlists" / "mix.m3u8"
    _write_config(tmp_path, [_entry("mix", "good", output)])
    _seed_library(
        tmp_path,
        [
            _mapping("a", "Artist/a.flac"),
            _mapping("b", "Artist/b.flac"),
        ],
    )
    monkeypatch.chdir(tmp_path)

    first = runner.invoke(app, ["playlists", "sync", "--apply"])
    assert first.exit_code == 0, first.output

    second = runner.invoke(app, ["playlists", "sync", "--apply", "--json"])
    assert second.exit_code == 0, second.output
    data = json.loads(second.stdout)
    assert len(data) == 1
    item = data[0]
    assert item["changed"] is False
    assert item["applied"] is False
    assert item["added"] == 0
    assert item["removed"] == 0
    assert item["moved"] == 0
    assert item["unchanged_count"] == 2
    assert item["missing_local"] == 0
    assert item["error"] is None

    third = runner.invoke(app, ["playlists", "sync", "--apply"])
    assert third.exit_code == 0, third.output
    assert "unchanged" in third.output


def test_name_selects_one_playlist(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`--name` restricts the run to the configured entry with that name."""
    provider = FakePlaylistProvider(
        {
            "one": _playlist("one", _track("a")),
            "two": _playlist("two", _track("b")),
        }
    )
    _patch_provider(monkeypatch, provider)
    out_one = tmp_path / "playlists" / "one.m3u8"
    out_two = tmp_path / "playlists" / "two.m3u8"
    _write_config(
        tmp_path,
        [
            _entry("one", "one", out_one),
            _entry("two", "two", out_two),
        ],
    )
    _seed_library(
        tmp_path,
        [
            _mapping("a", "Artist/a.flac"),
            _mapping("b", "Artist/b.flac"),
        ],
    )
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(
        app, ["playlists", "sync", "--name", "two", "--apply", "--json"]
    )

    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert [item["name"] for item in data] == ["two"]
    assert provider.requested_ids == ["two"]
    assert out_two.exists()
    assert not out_one.exists()


def test_unknown_name_is_usage_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An unknown `--name` writes to stderr, exits 2 and syncs nothing."""
    provider = FakePlaylistProvider({"one": _playlist("one", _track("a"))})
    _patch_provider(monkeypatch, provider)
    output = tmp_path / "playlists" / "one.m3u8"
    _write_config(tmp_path, [_entry("one", "one", output)])
    _seed_library(tmp_path, [_mapping("a", "Artist/a.flac")])
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["playlists", "sync", "--name", "nope", "--apply"])

    assert result.exit_code == 2
    assert "nope" in result.stderr
    assert result.stdout == ""
    assert provider.requested_ids == []
    assert not output.exists()


def test_json_output_has_expected_keys_and_clean_stdout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`--json` prints only one JSON array on stdout with the documented keys."""
    provider = FakePlaylistProvider(
        {"good": _playlist("good", _track("a"), _track("b"), _track("missing"))}
    )
    _patch_provider(monkeypatch, provider)
    output = tmp_path / "playlists" / "mix.m3u8"
    _write_config(tmp_path, [_entry("mix", "good", output)])
    _seed_library(
        tmp_path,
        [
            _mapping("a", "Artist/a.flac"),
            _mapping("b", "Artist/b.flac"),
        ],
    )
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["playlists", "sync", "--json"])

    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert isinstance(data, list)
    assert len(data) == 1
    item = data[0]
    assert set(item) == {
        "name",
        "provider",
        "playlist_id",
        "output",
        "applied",
        "changed",
        "added",
        "removed",
        "moved",
        "unchanged_count",
        "missing_local",
        "error",
    }
    assert item["name"] == "mix"
    assert item["provider"] == "fake"
    assert item["playlist_id"] == "good"
    assert item["output"] == str(output)
    assert item["applied"] is False
    assert item["changed"] is True
    assert item["added"] == 2
    assert item["removed"] == 0
    assert item["moved"] == 0
    assert item["unchanged_count"] == 0
    assert item["missing_local"] == 1
    assert item["error"] is None
    assert result.stdout.strip().startswith("[")
    assert "Playlist sync" not in result.stdout


def test_failing_playlist_does_not_stop_next(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A failing playlist is reported, the next one still syncs, exit is 1."""
    provider = FakePlaylistProvider(
        {"good": _playlist("good", _track("a"))},
        failing_ids={"bad"},
    )
    _patch_provider(monkeypatch, provider)
    bad_output = tmp_path / "playlists" / "bad.m3u8"
    good_output = tmp_path / "playlists" / "good.m3u8"
    _write_config(
        tmp_path,
        [
            _entry("bad", "bad", bad_output),
            _entry("good", "good", good_output),
        ],
    )
    _seed_library(tmp_path, [_mapping("a", "Artist/a.flac")])
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["playlists", "sync", "--apply", "--json"])

    assert result.exit_code == 1, result.output
    data = json.loads(result.stdout)
    assert [item["name"] for item in data] == ["bad", "good"]
    assert data[0]["error"] is not None
    assert "upstream down" in data[0]["error"]
    assert data[0]["applied"] is False
    assert data[0]["changed"] is False
    assert data[1]["error"] is None
    assert data[1]["applied"] is True
    assert good_output.exists()
    assert not bad_output.exists()


def test_empty_playlist_config_exits_zero(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Empty playlist_sync.playlists prints a short message and exits 0."""
    _write_config(tmp_path, [])
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["playlists", "sync"])
    assert result.exit_code == 0, result.output
    assert "no playlists configured" in result.output.lower()

    json_result = runner.invoke(app, ["playlists", "sync", "--json"])
    assert json_result.exit_code == 0, json_result.output
    assert json.loads(json_result.stdout) == []


def test_library_open_failure_is_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An unopenable library index is reported per playlist with exit 1."""
    provider = FakePlaylistProvider({"good": _playlist("good", _track("a"))})
    _patch_provider(monkeypatch, provider)
    output = tmp_path / "playlists" / "mix.m3u8"
    _write_config(tmp_path, [_entry("mix", "good", output)])
    monkeypatch.chdir(tmp_path)

    async def boom(self: SQLiteTrackIndex) -> None:
        raise RuntimeError("library db gone")

    monkeypatch.setattr(SQLiteTrackIndex, "initialize", boom)
    result = runner.invoke(app, ["playlists", "sync"])

    assert result.exit_code == 1, result.output
    assert "library db gone" in result.output
    assert "failed" in result.output
    assert "Traceback" not in result.output
    assert not output.exists()


@pytest.mark.asyncio
async def test_injected_dependencies_and_emit_json(tmp_path: Path) -> None:
    """`_playlists_sync` accepts injected settings, registry, index and roots."""
    provider = FakePlaylistProvider({"good": _playlist("good", _track("a"))})
    registry = ProviderRegistry()
    registry.register(provider)
    track = tmp_path / "downloads" / "Artist" / "a.flac"
    track.parent.mkdir(parents=True, exist_ok=True)
    track.write_bytes(b"audio")
    index = cast(
        "TrackIndex",
        _InMemoryTrackIndex({("fake", "a"): _mapping("a", "Artist/a.flac")}),
    )
    output = tmp_path / "playlists" / "mix.m3u8"
    config = _write_config(tmp_path, [_entry("mix", "good", output)])
    settings = load_config(config)
    captured: list[object] = []

    code = await _playlists_sync(
        name="mix",
        apply=False,
        json_output=True,
        settings=settings,
        registry=registry,
        track_index=index,
        roots={
            "downloads": tmp_path / "downloads",
            "persisted": tmp_path / "persisted",
        },
        emit_json=captured.append,
    )

    assert code == 0
    assert len(captured) == 1
    payload = captured[0]
    assert isinstance(payload, list)
    assert payload[0]["name"] == "mix"
    assert payload[0]["changed"] is True
    assert payload[0]["applied"] is False
    assert not output.exists()
