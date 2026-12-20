"""Tests for the `subshim lyrics fetch` command."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
import yaml
from typer.testing import CliRunner

from subshim.cli.main import _lyrics_fetch, app
from subshim.core.config import load_config
from subshim.core.models import Track
from subshim.core.storage import TrackIndex, TrackMapping

runner = CliRunner()
Handler = Callable[[httpx.Request], httpx.Response]


class _InMemoryTrackIndex:
    """Minimal in-memory TrackIndex used by injected-dependency tests."""

    def __init__(self, mappings: dict[tuple[str, str], TrackMapping]) -> None:
        self._mappings = mappings

    async def initialize(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def get(self, provider: str, external_id: str) -> TrackMapping | None:
        return self._mappings.get((provider, external_id))


class _FakeFetcher:
    """LyricsFetcher stub returning a fixed payload or raising an error."""

    def __init__(
        self,
        payload: dict[str, Any] | None,
        error: Exception | None = None,
    ) -> None:
        self._payload = payload
        self._error = error
        self.track: Track | None = None
        self.closed = False

    async def fetch(self, track: Track) -> dict[str, Any] | None:
        self.track = track
        if self._error is not None:
            raise self._error
        return self._payload

    async def aclose(self) -> None:
        self.closed = True


@pytest.fixture(autouse=True)
def _restore_cli_state(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep session settings and console state from leaking between tests."""
    import subshim.core.config as cfg_mod
    from subshim.cli.main import console

    monkeypatch.setattr(cfg_mod, "settings", cfg_mod.settings)
    monkeypatch.setattr(console, "_file", None)


def _mapping(external_id: str = "a", *, provider: str = "fake") -> TrackMapping:
    return TrackMapping(
        provider=provider,
        external_id=external_id,
        local_path=f"Test Artist/Test Album/{external_id}.flac",
        title="Test Song",
        artist="Test Artist",
        album="Test Album",
        duration_seconds=180,
        downloaded_quality="lossless",
        downloaded_at="2026-01-01T00:00:00Z",
    )


def _write_config(
    tmp_path: Path,
    *,
    lyrics: dict[str, Any] | None = None,
) -> Path:
    config_data: dict[str, Any] = {
        "upstreams": [
            {"name": "test", "type": "local", "default": True, "priority": 10}
        ],
        "clients": [{"username": "testuser", "password": "testpass"}],
        "storage": {"sqlite_path": str(tmp_path / "library.db")},
        "download": {
            "downloads_dir": str(tmp_path / "downloads"),
            "persisted_dir": str(tmp_path / "persisted"),
        },
    }
    if lyrics is not None:
        config_data["lyrics"] = lyrics
    config = tmp_path / "config.yaml"
    config.write_text(yaml.safe_dump(config_data), encoding="utf-8")
    return config


def _patch_track_index(
    monkeypatch: pytest.MonkeyPatch,
    mappings: dict[tuple[str, str], TrackMapping],
) -> None:
    import subshim.storage.sqlite as sqlite_mod

    index = _InMemoryTrackIndex(mappings)

    class _FakeSQLiteTrackIndex:
        def __init__(self, path: str) -> None:
            self.path = path

        async def initialize(self) -> None:
            return None

        async def close(self) -> None:
            return None

        async def get(self, provider: str, external_id: str) -> TrackMapping | None:
            return await index.get(provider, external_id)

    monkeypatch.setattr(sqlite_mod, "SQLiteTrackIndex", _FakeSQLiteTrackIndex)


def _patch_lrclib_transport(
    monkeypatch: pytest.MonkeyPatch,
    handler: Handler,
) -> dict[str, Any]:
    """Let the real create_default build an AsyncClient over MockTransport."""
    captured: dict[str, Any] = {"clients": []}
    real_async_client = httpx.AsyncClient

    def fake_async_client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        captured["args"] = args
        captured["base_url"] = kwargs.get("base_url")
        captured["timeout"] = kwargs.get("timeout")
        captured["headers"] = kwargs.get("headers")
        kwargs["transport"] = httpx.MockTransport(handler)
        client = real_async_client(*args, **kwargs)
        captured["clients"].append(client)
        return client

    monkeypatch.setattr(httpx, "AsyncClient", fake_async_client)
    return captured


def _recording_handler(
    requests: list[httpx.Request],
    payload: object,
    *,
    status: int = 200,
) -> Handler:
    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(status, json=payload)

    return handle


def test_help_lists_lyrics_fetch() -> None:
    """lyrics fetch: command and flags are visible in --help."""
    result = runner.invoke(app, ["lyrics", "fetch", "--help"])
    assert result.exit_code == 0
    text = re.sub(r"\x1b\[[0-9;]*m", "", result.output)
    assert "--output" in text
    assert "--json" in text


def test_dry_run_prints_lrc_and_writes_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Plain `lyrics fetch` prints the LRC to stdout and writes no file."""
    _write_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    _patch_track_index(monkeypatch, {("fake", "a"): _mapping("a")})
    requests: list[httpx.Request] = []
    captured = _patch_lrclib_transport(
        monkeypatch,
        _recording_handler(
            requests,
            {
                "syncedLyrics": "[00:12.50]Chorus\n[00:20.00]End",
                "plainLyrics": "ignored plain",
                "artistName": "Test Artist",
            },
        ),
    )

    result = runner.invoke(app, ["lyrics", "fetch", "fake", "a"])

    assert result.exit_code == 0, result.output
    assert result.stdout == ("[au:Test Artist]\n[00:12.50] Chorus\n[00:20.00] End\n")
    assert result.stderr == ""
    assert len(requests) == 1
    assert list(tmp_path.rglob("*.lrc")) == []
    assert all(client.is_closed for client in captured["clients"])


def test_output_writes_file_atomically_and_creates_parents(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`--output` writes the exact rendered LRC, creating parent directories."""
    _write_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    _patch_track_index(monkeypatch, {("fake", "a"): _mapping("a")})
    payload = {"syncedLyrics": "[00:12.50]Chorus\n[00:20.00]End"}
    requests: list[httpx.Request] = []
    captured = _patch_lrclib_transport(
        monkeypatch, _recording_handler(requests, payload)
    )
    output = tmp_path / "nested" / "lyrics" / "song.lrc"
    expected = "[00:12.50] Chorus\n[00:20.00] End\n"

    result = runner.invoke(
        app,
        ["lyrics", "fetch", "fake", "a", "--output", str(output)],
    )

    assert result.exit_code == 0, result.output
    assert output.exists()
    raw = output.read_bytes()
    assert raw == expected.encode("utf-8")
    assert b"\r\n" not in raw
    assert result.stdout.strip() == str(output)
    assert list(output.parent.glob("*.tmp")) == []
    assert all(client.is_closed for client in captured["clients"])


def test_json_output_shape_and_clean_stdout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`--json` prints one JSON object on stdout and nothing else."""
    _write_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    _patch_track_index(monkeypatch, {("fake", "a"): _mapping("a")})
    requests: list[httpx.Request] = []
    captured = _patch_lrclib_transport(
        monkeypatch,
        _recording_handler(
            requests,
            {
                "syncedLyrics": "[00:12.50]Chorus\n[00:20.00]End",
                "artistName": "Test Artist",
            },
        ),
    )

    result = runner.invoke(app, ["lyrics", "fetch", "fake", "a", "--json"])

    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert set(data) == {
        "found",
        "synced",
        "lines",
        "lrc",
        "output",
        "written",
    }
    assert data == {
        "found": True,
        "synced": True,
        "lines": 2,
        "lrc": "[au:Test Artist]\n[00:12.50] Chorus\n[00:20.00] End\n",
        "output": None,
        "written": False,
    }
    assert result.stdout.strip().startswith("{")
    assert result.stdout.strip().endswith("}")
    assert "Lyrics" not in result.stdout
    assert all(client.is_closed for client in captured["clients"])


def test_json_with_output_reports_written_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`--json --output` writes the file and reports output/written."""
    _write_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    _patch_track_index(monkeypatch, {("fake", "a"): _mapping("a")})
    requests: list[httpx.Request] = []
    _patch_lrclib_transport(
        monkeypatch,
        _recording_handler(requests, {"syncedLyrics": "[00:01.00]Hi"}),
    )
    output = tmp_path / "out" / "a.lrc"

    result = runner.invoke(
        app,
        ["lyrics", "fetch", "fake", "a", "--output", str(output), "--json"],
    )

    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["found"] is True
    assert data["synced"] is True
    assert data["lines"] == 1
    assert data["lrc"] == "[00:01.00] Hi\n"
    assert data["output"] == str(output)
    assert data["written"] is True
    assert output.read_text(encoding="utf-8") == "[00:01.00] Hi\n"


def test_plain_lyrics_rendering_selection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Unsynced LRCLIB lyrics render as plain lines with lines=0 in JSON."""
    _write_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    _patch_track_index(monkeypatch, {("fake", "a"): _mapping("a")})
    requests: list[httpx.Request] = []
    _patch_lrclib_transport(
        monkeypatch,
        _recording_handler(
            requests,
            {
                "syncedLyrics": None,
                "plainLyrics": "First line\nSecond line\n",
            },
        ),
    )

    dry = runner.invoke(app, ["lyrics", "fetch", "fake", "a"])
    assert dry.exit_code == 0, dry.output
    assert dry.stdout == "First line\nSecond line\n"
    assert "[00:" not in dry.stdout

    result = runner.invoke(app, ["lyrics", "fetch", "fake", "a", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["found"] is True
    assert data["synced"] is False
    assert data["lines"] == 0
    assert data["lrc"] == "First line\nSecond line"
    assert data["output"] is None
    assert data["written"] is False


def test_unknown_track_exits_1_without_network(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Unknown (provider, external_id) errors on stderr and never calls LRCLIB."""
    _write_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    _patch_track_index(monkeypatch, {})
    requests: list[httpx.Request] = []
    captured = _patch_lrclib_transport(
        monkeypatch, _recording_handler(requests, {"syncedLyrics": "[00:01.00]Hi"})
    )

    result = runner.invoke(app, ["lyrics", "fetch", "fake", "missing"])

    assert result.exit_code == 1
    assert "unknown track" in result.stderr.lower()
    assert "fake:missing" in result.stderr
    assert result.stdout == ""
    assert requests == []
    assert captured["clients"] == []


def test_unknown_track_json_reports_found_false(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`--json` on an unknown track still prints one object with found=false."""
    _write_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    _patch_track_index(monkeypatch, {})
    requests: list[httpx.Request] = []
    captured = _patch_lrclib_transport(
        monkeypatch, _recording_handler(requests, {"syncedLyrics": "[00:01.00]Hi"})
    )

    result = runner.invoke(app, ["lyrics", "fetch", "fake", "missing", "--json"])

    assert result.exit_code == 1
    assert "unknown track" in result.stderr.lower()
    assert json.loads(result.stdout) == {
        "found": False,
        "synced": False,
        "lines": 0,
        "lrc": "",
        "output": None,
        "written": False,
    }
    assert requests == []
    assert captured["clients"] == []


@pytest.mark.parametrize(
    ("status", "payload"),
    [
        (404, {"message": "not found"}),
        (200, {"syncedLyrics": None, "plainLyrics": None}),
    ],
)
def test_no_lyrics_exits_1(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    status: int,
    payload: dict[str, Any],
) -> None:
    """LRCLIB 404 or an empty payload reports no lyrics and exits 1."""
    _write_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    _patch_track_index(monkeypatch, {("fake", "a"): _mapping("a")})
    requests: list[httpx.Request] = []
    captured = _patch_lrclib_transport(
        monkeypatch, _recording_handler(requests, payload, status=status)
    )

    result = runner.invoke(app, ["lyrics", "fetch", "fake", "a"])

    assert result.exit_code == 1
    assert "no lyrics found for fake:a" in result.stderr.lower()
    assert result.stdout == ""
    assert len(requests) == 1
    assert all(client.is_closed for client in captured["clients"])


def test_no_lyrics_json_keeps_stdout_machine_readable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`--json` on no lyrics prints one object and keeps logs off stdout."""
    _write_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    _patch_track_index(monkeypatch, {("fake", "a"): _mapping("a")})
    requests: list[httpx.Request] = []
    _patch_lrclib_transport(
        monkeypatch,
        _recording_handler(requests, {"message": "boom"}, status=500),
    )

    result = runner.invoke(app, ["lyrics", "fetch", "fake", "a", "--json"])

    assert result.exit_code == 1
    data = json.loads(result.stdout)
    assert data["found"] is False
    assert data["lrc"] == ""
    assert result.stdout.strip().startswith("{")
    assert result.stdout.strip().endswith("}")
    assert "no lyrics found for fake:a" in result.stderr.lower()
    assert "lyrics" not in result.stdout.lower()


def test_config_lyrics_base_url_timeout_user_agent_are_respected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The lyrics config section configures the LRCLIB client used by the CLI."""
    _write_config(
        tmp_path,
        lyrics={
            "base_url": "https://lyrics.example.com/api",
            "timeout_seconds": 1.5,
            "user_agent": "CustomAgent/1.0",
        },
    )
    monkeypatch.chdir(tmp_path)
    _patch_track_index(monkeypatch, {("fake", "a"): _mapping("a")})
    requests: list[httpx.Request] = []
    captured = _patch_lrclib_transport(
        monkeypatch,
        _recording_handler(requests, {"syncedLyrics": "[00:01.00]Hi"}),
    )

    result = runner.invoke(app, ["lyrics", "fetch", "fake", "a", "--json"])

    assert result.exit_code == 0, result.output
    assert len(requests) == 1
    request = requests[0]
    assert request.url.scheme == "https"
    assert request.url.host == "lyrics.example.com"
    assert request.url.path == "/api/get"
    assert request.url.params["artist_name"] == "Test Artist"
    assert request.url.params["track_name"] == "Test Song"
    assert request.url.params["album_name"] == "Test Album"
    assert request.url.params["duration"] == "180"
    assert request.headers["User-Agent"] == "CustomAgent/1.0"
    assert captured["base_url"] == "https://lyrics.example.com/api"
    assert captured["timeout"] == 1.5
    assert captured["headers"]["User-Agent"] == "CustomAgent/1.0"
    assert all(client.is_closed for client in captured["clients"])


def test_output_failure_parent_is_file_exits_1(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An unwritable --output path fails cleanly without touching other files."""
    _write_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    _patch_track_index(monkeypatch, {("fake", "a"): _mapping("a")})
    requests: list[httpx.Request] = []
    _patch_lrclib_transport(
        monkeypatch,
        _recording_handler(requests, {"syncedLyrics": "[00:01.00]Hi"}),
    )
    blocker = tmp_path / "blocker"
    blocker.write_text("keep", encoding="utf-8")
    output = blocker / "lyrics.lrc"

    result = runner.invoke(
        app,
        ["lyrics", "fetch", "fake", "a", "--output", str(output)],
    )

    assert result.exit_code == 1
    assert "cannot write lyrics" in result.stderr.lower()
    assert result.stdout == ""
    assert blocker.read_text(encoding="utf-8") == "keep"


def test_output_failure_directory_cleans_temp_and_json_reports_written_false(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A failed atomic replace removes the temp file and reports written=false."""
    _write_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    _patch_track_index(monkeypatch, {("fake", "a"): _mapping("a")})
    requests: list[httpx.Request] = []
    _patch_lrclib_transport(
        monkeypatch,
        _recording_handler(requests, {"syncedLyrics": "[00:01.00]Hi"}),
    )
    output = tmp_path / "existing-dir"
    output.mkdir()

    result = runner.invoke(
        app,
        ["lyrics", "fetch", "fake", "a", "--output", str(output), "--json"],
    )

    assert result.exit_code == 1
    assert "cannot write lyrics" in result.stderr.lower()
    data = json.loads(result.stdout)
    assert data["found"] is True
    assert data["synced"] is True
    assert data["lines"] == 1
    assert data["lrc"] == "[00:01.00] Hi\n"
    assert data["output"] == str(output)
    assert data["written"] is False
    temp_files = [
        path.name for path in tmp_path.iterdir() if path.name.endswith(".tmp")
    ]
    assert temp_files == []


def test_library_open_failure_exits_1(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An unopenable TrackIndex is reported on stderr with exit 1."""
    import subshim.storage.sqlite as sqlite_mod

    _write_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    requests: list[httpx.Request] = []
    captured = _patch_lrclib_transport(
        monkeypatch, _recording_handler(requests, {"syncedLyrics": "[00:01.00]Hi"})
    )

    class _BrokenIndex:
        def __init__(self, path: str) -> None:
            self.path = path

        async def initialize(self) -> None:
            raise RuntimeError("library db gone")

        async def close(self) -> None:
            return None

        async def get(self, provider: str, external_id: str) -> TrackMapping | None:
            return None

    monkeypatch.setattr(sqlite_mod, "SQLiteTrackIndex", _BrokenIndex)

    result = runner.invoke(app, ["lyrics", "fetch", "fake", "a", "--json"])

    assert result.exit_code == 1
    assert "cannot open library index" in result.stderr.lower()
    assert "library db gone" in result.stderr
    assert json.loads(result.stdout)["found"] is False
    assert requests == []
    assert captured["clients"] == []


def test_library_read_failure_exits_1(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A TrackIndex read error is reported on stderr with exit 1."""
    import subshim.storage.sqlite as sqlite_mod

    _write_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    requests: list[httpx.Request] = []
    _patch_lrclib_transport(
        monkeypatch, _recording_handler(requests, {"syncedLyrics": "[00:01.00]Hi"})
    )

    class _BrokenReadIndex:
        def __init__(self, path: str) -> None:
            self.path = path

        async def initialize(self) -> None:
            return None

        async def close(self) -> None:
            return None

        async def get(self, provider: str, external_id: str) -> TrackMapping | None:
            raise RuntimeError("index read failed")

    monkeypatch.setattr(sqlite_mod, "SQLiteTrackIndex", _BrokenReadIndex)

    result = runner.invoke(app, ["lyrics", "fetch", "fake", "a"])

    assert result.exit_code == 1
    assert "cannot read library index" in result.stderr.lower()
    assert "index read failed" in result.stderr
    assert result.stdout == ""
    assert requests == []


def test_invalid_config_exits_1(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An invalid lyrics config is reported cleanly with exit 1."""
    _write_config(tmp_path, lyrics={"timeout_seconds": 0})
    monkeypatch.chdir(tmp_path)
    requests: list[httpx.Request] = []
    captured = _patch_lrclib_transport(
        monkeypatch, _recording_handler(requests, {"syncedLyrics": "[00:01.00]Hi"})
    )

    result = runner.invoke(app, ["lyrics", "fetch", "fake", "a", "--json"])

    assert result.exit_code == 1
    assert "cannot load configuration" in result.stderr.lower()
    assert "lyrics.timeout_seconds" in result.stderr
    assert json.loads(result.stdout)["found"] is False
    assert requests == []
    assert captured["clients"] == []


@pytest.mark.asyncio
async def test_injected_dependencies_emit_json_and_close_fetcher(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`_lyrics_fetch` accepts injected settings, index, fetcher and emit_json."""
    config = _write_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    settings = load_config(config)
    fetcher = _FakeFetcher({"syncedLyrics": "[00:12.50]Chorus"})
    index = cast("TrackIndex", _InMemoryTrackIndex({("fake", "a"): _mapping("a")}))
    captured: list[object] = []

    code = await _lyrics_fetch(
        "fake",
        "a",
        json_output=True,
        settings=settings,
        track_index=index,
        fetcher=fetcher,
        emit_json=captured.append,
    )

    assert code == 0
    assert len(captured) == 1
    payload = captured[0]
    assert isinstance(payload, dict)
    assert payload["found"] is True
    assert payload["synced"] is True
    assert payload["lines"] == 1
    assert payload["lrc"] == "[00:12.50] Chorus\n"
    assert payload["output"] is None
    assert payload["written"] is False
    assert fetcher.closed is True
    assert fetcher.track is not None
    assert fetcher.track.id == "fake:a"
    assert fetcher.track.artist == "Test Artist"
    assert fetcher.track.title == "Test Song"


@pytest.mark.asyncio
async def test_injected_fetcher_error_exits_1_and_closes_fetcher(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A fetch error is reported, emits found=false in JSON and closes the client."""
    config = _write_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    settings = load_config(config)
    fetcher = _FakeFetcher(None, RuntimeError("upstream exploded"))
    index = cast("TrackIndex", _InMemoryTrackIndex({("fake", "a"): _mapping("a")}))
    captured: list[object] = []

    code = await _lyrics_fetch(
        "fake",
        "a",
        json_output=True,
        settings=settings,
        track_index=index,
        fetcher=fetcher,
        emit_json=captured.append,
    )

    assert code == 1
    assert fetcher.closed is True
    assert captured == [
        {
            "found": False,
            "synced": False,
            "lines": 0,
            "lrc": "",
            "output": None,
            "written": False,
        }
    ]
    assert "failed to fetch lyrics for fake:a" in capsys.readouterr().err.lower()


def test_without_config_file_uses_loaded_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """With no config.yaml present, already-loaded session settings are used."""
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    _patch_track_index(monkeypatch, {("fake", "a"): _mapping("a")})
    requests: list[httpx.Request] = []
    _patch_lrclib_transport(
        monkeypatch,
        _recording_handler(requests, {"syncedLyrics": "[00:01.00]Hi"}),
    )

    result = runner.invoke(app, ["lyrics", "fetch", "fake", "a"])

    assert result.exit_code == 0, result.output
    assert result.stdout == "[00:01.00] Hi\n"


def test_flat_env_config_is_loaded_when_settings_are_empty(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Without a config file or loaded settings, load_config builds from env."""
    import subshim.core.config as cfg_mod

    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setattr(cfg_mod, "settings", None)
    monkeypatch.setenv("SUBSHIM_UPSTREAM_TYPE", "local")
    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "/music")
    monkeypatch.setenv("SUBSHIM_UPSTREAM_USER", "u")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "u")
    monkeypatch.setenv("SUBSHIM_CLIENT_PASS", "p")
    _patch_track_index(monkeypatch, {("fake", "a"): _mapping("a")})
    requests: list[httpx.Request] = []
    _patch_lrclib_transport(
        monkeypatch,
        _recording_handler(requests, {"syncedLyrics": "[00:01.00]Hi"}),
    )

    result = runner.invoke(app, ["lyrics", "fetch", "fake", "a"])

    assert result.exit_code == 0, result.output
    assert result.stdout == "[00:01.00] Hi\n"
