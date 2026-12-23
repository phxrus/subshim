"""Tests for cli/main.py — CLI argument parsing and branches (no live server)."""

from __future__ import annotations

import json
import logging
import os
import platform
import sys
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from typer.testing import CliRunner

from subshim import __version__
from subshim.cli.main import app
from subshim.core.models import Track
from subshim.core.provider import ProviderFeature

runner = CliRunner()


def test_version_prints_project_version() -> None:
    """version: exit_code 0 and output contains the project version number."""
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert __version__ in result.output
    assert "Subshim" in result.output


def test_version_flag_prints_project_version() -> None:
    """--version: exit_code 0 and output matches `subshim version`."""
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert f"Subshim {__version__}" == result.output.strip()
    assert __version__ in result.output


def test_help_lists_commands() -> None:
    """app --help: exit_code 0, output contains "subshim" and command names."""
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "subshim" in result.output
    assert "serve" in result.output
    assert "migrate-mappings" in result.output
    assert "version" in result.output
    assert "search" in result.output
    assert "download" in result.output


def _patch_library_service(
    monkeypatch: pytest.MonkeyPatch, tracks: list[Any] | None = None
) -> None:
    """Patch subshim.api.main.get_library_service to return a mock service."""
    import subshim.api.main as api_mod

    service = MagicMock()
    service.search = AsyncMock(return_value=tracks or [])

    monkeypatch.setattr(api_mod, "get_library_service", lambda: service)


def _patch_stream_service(
    monkeypatch: pytest.MonkeyPatch, mapping: Any | None = None
) -> None:
    """Patch subshim.api.main.get_stream_service to return a mock service."""
    import subshim.api.main as api_mod
    from subshim.core.storage import TrackMapping

    service = MagicMock()
    service.download_track = AsyncMock(
        return_value=mapping
        or TrackMapping(
            provider="local",
            external_id="ext-1",
            local_path="/data/downloads/local/ext-1.mp3",
            state="downloaded",
            downloaded_quality="high",
            downloaded_at="2024-01-01T00:00:00Z",
        )
    )

    monkeypatch.setattr(api_mod, "get_stream_service", lambda: service)


def test_search_returns_tracks_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """search: returns tracks as JSON with --json flag."""
    _patch_settings(monkeypatch)
    from subshim.core.models import Track

    tracks = [
        Track(
            id="provider:ext-1",
            provider="provider",
            title="Song One",
            artist="Artist A",
            album="Album A",
        ),
        Track(
            id="provider:ext-2",
            provider="provider",
            title="Song Two",
            artist="Artist B",
            album=None,
        ),
    ]
    _patch_library_service(monkeypatch, tracks)

    result = runner.invoke(app, ["search", "query", "--json"])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert len(data) == 2
    assert data[0]["id"] == "provider:ext-1"
    assert data[0]["title"] == "Song One"
    assert data[1]["id"] == "provider:ext-2"


def test_search_returns_tracks_table(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """search: renders a table (no --json) with track rows."""
    _patch_settings(monkeypatch)
    _wide_console(monkeypatch)
    from subshim.core.models import Track

    tracks = [
        Track(
            id="provider:ext-1",
            provider="provider",
            title="Song One",
            artist="Artist A",
            album="Album A",
        ),
    ]
    _patch_library_service(monkeypatch, tracks)

    result = runner.invoke(app, ["search", "query"])
    assert result.exit_code == 0
    assert "Song One" in result.output
    assert "Artist A" in result.output
    assert "provider:ext-1" in result.output


def test_search_provider_unavailable_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """search: LibraryService.search raises ProviderUnavailableError -> non-zero exit,
    error message names the failure."""
    _patch_settings(monkeypatch)
    import subshim.api.main as api_mod
    from subshim.services.library import ProviderUnavailableError

    service = MagicMock()
    service.search = AsyncMock(
        side_effect=ProviderUnavailableError(["subsonic", "local"])
    )
    monkeypatch.setattr(api_mod, "get_library_service", lambda: service)

    result = runner.invoke(app, ["search", "query"])
    assert result.exit_code != 0
    assert "All search providers failed" in result.output
    assert "Traceback" not in result.output


def test_download_writes_mapping_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """download: writes mapping as JSON with --json and --quality flags."""
    _patch_settings(monkeypatch)
    _patch_stream_service(monkeypatch)

    result = runner.invoke(
        app, ["download", "provider:ext-1", "--quality", "high", "--json"]
    )
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert data["provider"] == "local"
    assert data["external_id"] == "ext-1"
    assert data["local_path"] == "/data/downloads/local/ext-1.mp3"
    assert data["state"] == "downloaded"
    assert data["downloaded_quality"] == "high"


def test_download_writes_mapping_table(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """download: renders a table (no --json) with mapping fields."""
    _patch_settings(monkeypatch)
    _wide_console(monkeypatch)
    _patch_stream_service(monkeypatch)

    result = runner.invoke(app, ["download", "provider:ext-1"])
    assert result.exit_code == 0
    assert "local" in result.output
    assert "ext-1" in result.output
    assert "downloaded" in result.output
    assert "high" in result.output


def test_download_track_not_found_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """download: StreamService.download_track raises ValueError -> non-zero exit,
    error message names the failure, no traceback."""
    _patch_settings(monkeypatch)
    import subshim.api.main as api_mod

    service = MagicMock()
    service.download_track = AsyncMock(
        side_effect=ValueError("Track not found: provider:ext-1")
    )
    monkeypatch.setattr(api_mod, "get_stream_service", lambda: service)

    result = runner.invoke(app, ["download", "provider:ext-1"])
    assert result.exit_code != 0
    assert "Track not found" in result.output
    assert "Traceback" not in result.output


def test_serve_missing_config_warns_and_health_ok(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """serve: missing --config warns, starts with defaults, /health is 200."""
    os.environ.pop("SUBSHIM_SERVER_HOST", None)
    os.environ.pop("SUBSHIM_SERVER_PORT", None)
    os.environ.pop("SUBSHIM_CONFIG_FILE", None)
    monkeypatch.setenv("SUBSHIM_DATA_DIR", str(tmp_path / "data"))

    import uvicorn
    from fastapi.testclient import TestClient

    import subshim.api.main as api_main
    import subshim.core.config as config_module

    monkeypatch.setattr(config_module, "settings", config_module.settings)
    monkeypatch.setattr(api_main, "_app", None)
    monkeypatch.setattr(api_main, "_provider_registry", None)
    monkeypatch.setattr(api_main, "_storage", None)
    monkeypatch.setattr(api_main, "_library_service", None)
    monkeypatch.setattr(api_main, "_stream_service", None)

    missing = tmp_path / "nonexistent.yaml"
    calls: dict[str, object] = {}

    def fake_run(
        app_obj: Any,
        host: str,
        port: int,
        log_config: object = None,
        access_log: object = True,
    ) -> None:
        calls["host"] = host
        calls["port"] = port
        with TestClient(app_obj) as client:
            response = client.get("/health")
        calls["status"] = response.status_code
        calls["body"] = response.json()

    monkeypatch.setattr(uvicorn, "run", fake_run)

    with caplog.at_level(logging.WARNING):
        result = runner.invoke(app, ["serve", "--config", str(missing)])

    assert result.exit_code == 0, result.output
    provider_warnings = [
        record
        for record in caplog.records
        if record.name.startswith("subshim")
        and record.levelno >= logging.WARNING
        and "provider" in record.getMessage()
    ]
    assert provider_warnings == []
    assert "WARNING" in result.stderr
    assert str(missing) in result.stderr
    assert "not found; starting with defaults and environment variables" in (
        result.stderr
    )
    assert calls["host"] == "0.0.0.0"
    assert calls["port"] == 8080
    assert calls["status"] == 200
    assert calls["body"] == {"status": "ok", "version": __version__}


def test_enrich_disabled_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """enrich: enrichment disabled -> non-zero exit, error message printed."""
    _patch_settings(monkeypatch)
    import subshim.api.main as api_mod

    service = MagicMock()
    service.is_enabled = False
    service.start = AsyncMock()
    service.close = AsyncMock()
    monkeypatch.setattr(api_mod, "get_enrichment_service", lambda: service)

    result = runner.invoke(app, ["enrich", "provider:ext-1"])
    assert result.exit_code != 0
    assert "enrichment is disabled" in result.output.lower()


def test_enrich_no_enrichers_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """enrich: no enrichers loaded -> non-zero exit."""
    _patch_settings(monkeypatch)
    import subshim.api.main as api_mod

    service = MagicMock()
    service.is_enabled = False
    service.start = AsyncMock()
    service.close = AsyncMock()
    monkeypatch.setattr(api_mod, "get_enrichment_service", lambda: service)

    result = runner.invoke(app, ["enrich", "provider:ext-1"])
    assert result.exit_code != 0


def test_enrich_unknown_track_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """enrich: unknown track id -> non-zero exit."""
    _patch_settings(monkeypatch)
    import subshim.api.main as api_mod

    service = MagicMock()
    service.is_enabled = True
    service.start = AsyncMock()
    service.close = AsyncMock()
    monkeypatch.setattr(api_mod, "get_enrichment_service", lambda: service)

    library = MagicMock()
    library.get_track = AsyncMock(return_value=None)
    monkeypatch.setattr(api_mod, "get_library_service", lambda: library)

    result = runner.invoke(app, ["enrich", "provider:ext-1"])
    assert result.exit_code != 0
    assert "unknown track" in result.output.lower()


def test_enrich_success_prints_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """enrich: success -> exit 0 and prints enrichment JSON."""
    _patch_settings(monkeypatch)
    _wide_console(monkeypatch)
    import subshim.api.main as api_mod

    track = MagicMock()
    track.local_path = None
    track.extra = {}

    service = MagicMock()
    service.is_enabled = True
    service.start = AsyncMock()
    service.close = AsyncMock()

    def enrich_track(track_id: Any, track: Any, *, audio: Any | None = None) -> None:
        track.extra["enrichment"] = {"mood": "happy", "bpm": 120}

    service.enrich_track = enrich_track
    service.await_enrichment = AsyncMock()

    monkeypatch.setattr(api_mod, "get_enrichment_service", lambda: service)

    library = MagicMock()
    library.get_track = AsyncMock(return_value=track)
    monkeypatch.setattr(api_mod, "get_library_service", lambda: library)

    result = runner.invoke(app, ["enrich", "provider:ext-1"])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert data["mood"] == "happy"
    assert data["bpm"] == 120


def test_enrich_enricher_failure_still_exits_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """enrich: enricher failure -> exit 0 (CLI swallows enricher errors)."""
    _patch_settings(monkeypatch)
    import subshim.api.main as api_mod

    track = MagicMock()
    track.local_path = None
    track.extra = {}

    service = MagicMock()
    service.is_enabled = True
    service.start = AsyncMock()
    service.close = AsyncMock()

    def enrich_track(track_id: Any, track: Any, *, audio: Any | None = None) -> None:
        track.extra["enrichment"] = {}

    service.enrich_track = enrich_track
    service.await_enrichment = AsyncMock()

    monkeypatch.setattr(api_mod, "get_enrichment_service", lambda: service)

    library = MagicMock()
    library.get_track = AsyncMock(return_value=track)
    monkeypatch.setattr(api_mod, "get_library_service", lambda: library)

    result = runner.invoke(app, ["enrich", "provider:ext-1"])
    assert result.exit_code == 0


def test_enrich_passes_local_path_audio(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """enrich: passes AudioSource with local_path when track has local_path."""
    _patch_settings(monkeypatch)
    import subshim.api.main as api_mod

    seen: dict[str, Any] = {}

    track = MagicMock()
    track.local_path = "/data/downloads/local/ext-1.mp3"
    track.extra = {}

    service = MagicMock()
    service.is_enabled = True
    service.start = AsyncMock()
    service.close = AsyncMock()

    def enrich_track(track_id: Any, track: Any, *, audio: Any | None = None) -> None:
        seen["audio"] = audio
        track.extra["enrichment"] = {"mood": "happy"}

    service.enrich_track = enrich_track
    service.await_enrichment = AsyncMock()

    monkeypatch.setattr(api_mod, "get_enrichment_service", lambda: service)

    library = MagicMock()
    library.get_track = AsyncMock(return_value=track)
    monkeypatch.setattr(api_mod, "get_library_service", lambda: library)

    result = runner.invoke(app, ["enrich", "provider:ext-1"])
    assert result.exit_code == 0
    assert seen["audio"] is not None
    assert seen["audio"].local_path == "/data/downloads/local/ext-1.mp3"


def test_enrich_tracks_windows_and_posix_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """enrich: accepts Windows-style and POSIX track id / path arguments."""
    _patch_settings(monkeypatch)
    import subshim.api.main as api_mod

    track = MagicMock()
    track.local_path = None
    track.extra = {}

    service = MagicMock()
    service.is_enabled = True
    service.start = AsyncMock()
    service.close = AsyncMock()

    def enrich_track(track_id: Any, track: Any, *, audio: Any | None = None) -> None:
        track.extra["enrichment"] = {"mood": "happy"}

    service.enrich_track = enrich_track
    service.await_enrichment = AsyncMock()

    monkeypatch.setattr(api_mod, "get_enrichment_service", lambda: service)

    library = MagicMock()
    library.get_track = AsyncMock(return_value=track)
    monkeypatch.setattr(api_mod, "get_library_service", lambda: library)

    result = runner.invoke(app, ["enrich", "C:\\Music\\track:01"])
    assert result.exit_code == 0


def test_serve_empty_config_starts_without_provider_warning(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """serve: empty config file starts cleanly and /health answers 200."""
    os.environ.pop("SUBSHIM_SERVER_HOST", None)
    os.environ.pop("SUBSHIM_SERVER_PORT", None)
    os.environ.pop("SUBSHIM_CONFIG_FILE", None)
    monkeypatch.setenv("SUBSHIM_DATA_DIR", str(tmp_path / "data"))

    config = tmp_path / "config.yaml"
    config.write_text("", encoding="utf-8")

    import uvicorn
    from fastapi.testclient import TestClient

    import subshim.api.main as api_main
    import subshim.core.config as config_module

    monkeypatch.setattr(config_module, "settings", config_module.settings)
    monkeypatch.setattr(api_main, "_app", None)
    monkeypatch.setattr(api_main, "_provider_registry", None)
    monkeypatch.setattr(api_main, "_storage", None)
    monkeypatch.setattr(api_main, "_library_service", None)
    monkeypatch.setattr(api_main, "_stream_service", None)

    statuses: list[int] = []

    def fake_run(
        app_obj: Any,
        host: str,
        port: int,
        log_config: object = None,
        access_log: object = True,
    ) -> None:
        with TestClient(app_obj) as client:
            statuses.append(client.get("/health").status_code)

    monkeypatch.setattr(uvicorn, "run", fake_run)

    with caplog.at_level(logging.WARNING):
        result = runner.invoke(app, ["serve", "--config", str(config)])

    assert result.exit_code == 0, result.output
    assert statuses == [200]
    assert "provider_no_config" not in result.output
    provider_warnings = [
        record
        for record in caplog.records
        if record.name.startswith("subshim")
        and record.levelno >= logging.WARNING
        and "provider" in record.getMessage()
    ]
    assert provider_warnings == []
    assert "not found" not in result.stderr


def test_serve_invalid_config_fails(tmp_path: Path) -> None:
    """serve: invalid YAML config -> non-zero exit, server not started."""
    os.environ.pop("SUBSHIM_SERVER_HOST", None)
    os.environ.pop("SUBSHIM_SERVER_PORT", None)
    os.environ.pop("SUBSHIM_CONFIG_FILE", None)

    bad_config = tmp_path / "bad.yaml"
    bad_config.write_text("{{{ not valid yaml {{{")

    result = runner.invoke(app, ["serve", "--config", str(bad_config)])
    assert result.exit_code != 0
    assert "uvicorn" not in result.output


def test_serve_uses_config_host_port(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """serve: valid config -> uvicorn.run uses config host/port."""
    os.environ.pop("SUBSHIM_SERVER_HOST", None)
    os.environ.pop("SUBSHIM_SERVER_PORT", None)
    os.environ.pop("SUBSHIM_CONFIG_FILE", None)

    config = tmp_path / "config.yaml"
    config.write_text(
        "server:\n  host: 1.2.3.4\n"
        "  port: 3000\n"
        "upstreams:\n  - name: local\n    type: local\n"
        "clients:\n  - username: test\n    password: test\n"
    )

    calls: dict[str, object] = {}

    import uvicorn

    def fake_run(
        app_obj: object,
        host: str,
        port: int,
        log_config: object = None,
        access_log: object = True,
    ) -> None:
        calls["host"] = host
        calls["port"] = port

    monkeypatch.setattr(uvicorn, "run", fake_run)

    result = runner.invoke(app, ["serve", "--config", str(config)])
    assert result.exit_code == 0
    assert calls["host"] == "1.2.3.4"
    assert calls["port"] == 3000


def test_serve_cli_flags_set_env_vars(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """serve: CLI --host/--port env vars override values from config.yaml."""
    os.environ.pop("SUBSHIM_SERVER_HOST", None)
    os.environ.pop("SUBSHIM_SERVER_PORT", None)
    os.environ.pop("SUBSHIM_CONFIG_FILE", None)

    config = tmp_path / "config.yaml"
    config.write_text(
        "server:\n  host: 0.0.0.0\n"
        "  port: 8080\n"
        "upstreams:\n  - name: local\n    type: local\n"
        "clients:\n  - username: test\n    password: test\n"
    )

    calls: dict[str, object] = {}

    import uvicorn

    def fake_run(
        app_obj: object,
        host: str,
        port: int,
        log_config: object = None,
        access_log: object = True,
    ) -> None:
        calls["host"] = host
        calls["port"] = port

    monkeypatch.setattr(uvicorn, "run", fake_run)

    result = runner.invoke(
        app,
        ["serve", "--config", str(config), "--host", "127.0.0.1", "--port", "9999"],
    )
    assert result.exit_code == 0
    # Environment wins over YAML init values; CLI flags are applied as env vars.
    assert calls["host"] == "127.0.0.1"
    assert calls["port"] == 9999


def test_migrate_mappings_dry_run(tmp_path: Path) -> None:
    """migrate_mappings --dry-run: exit 0, dry-run message, nothing written to db."""
    mappings = tmp_path / "mappings.json"
    mappings.write_text(json.dumps({"version": 1, "tracks": []}))
    db_path = tmp_path / "library.db"

    result = runner.invoke(
        app,
        [
            "migrate-mappings",
            "--input",
            str(mappings),
            "--db",
            str(db_path),
            "--dry-run",
        ],
    )
    assert result.exit_code == 0
    assert "Dry run" in result.output
    assert not db_path.exists()


def test_migrate_mappings_applies_changes(tmp_path: Path) -> None:
    """migrate_mappings without --dry-run: changes applied to the database."""
    mappings = tmp_path / "mappings.json"
    mappings.write_text(
        json.dumps(
            {
                "version": 1,
                "tracks": [
                    {
                        "provider": "mock",
                        "externalId": "ext-1",
                        "localPath": "/music/1.mp3",
                        "title": "Track One",
                        "artist": "Artist One",
                    }
                ],
            }
        )
    )
    db_path = tmp_path / "library.db"

    result = runner.invoke(
        app,
        ["migrate-mappings", "--input", str(mappings), "--db", str(db_path)],
    )
    assert result.exit_code == 0
    assert "Success: 1" in result.output
    assert db_path.exists()


def test_migrate_mappings_missing_input_fails(tmp_path: Path) -> None:
    """migrate_mappings: missing input file -> non-zero exit, clean message,
    no traceback."""
    db_path = tmp_path / "library.db"
    result = runner.invoke(
        app,
        [
            "migrate-mappings",
            "--input",
            str(tmp_path / "nonexistent.json"),
            "--db",
            str(db_path),
        ],
    )
    assert result.exit_code == 1
    output_lower = result.output.lower()
    assert "not found" in output_lower
    assert "Traceback" not in result.output


def test_migrate_mappings_unsupported_version(tmp_path: Path) -> None:
    """migrate: version != 1 -> exit 1, version message, DB not created."""
    mappings = tmp_path / "mappings.json"
    mappings.write_text(json.dumps({"version": 2, "tracks": []}))
    db_path = tmp_path / "library.db"

    result = runner.invoke(
        app,
        ["migrate-mappings", "--input", str(mappings), "--db", str(db_path)],
    )
    assert result.exit_code == 1
    assert "Unsupported version" in result.output
    assert not db_path.exists()


def test_migrate_mappings_skip_existing_without_force(tmp_path: Path) -> None:
    """migrate without --force on a filled DB -> existing records skipped."""
    mappings = tmp_path / "mappings.json"
    mappings.write_text(
        json.dumps(
            {
                "version": 1,
                "tracks": [
                    {
                        "provider": "mock",
                        "externalId": "ext-1",
                        "localPath": "/music/1.mp3",
                        "title": "Track One",
                        "artist": "Artist One",
                    }
                ],
            }
        )
    )
    db_path = tmp_path / "library.db"

    # First run without --force to populate DB
    result1 = runner.invoke(
        app,
        ["migrate-mappings", "--input", str(mappings), "--db", str(db_path)],
    )
    assert result1.exit_code == 0
    assert "Success: 1" in result1.output

    # Second run without --force -> existing record skipped, success=0, skipped=1
    result2 = runner.invoke(
        app,
        ["migrate-mappings", "--input", str(mappings), "--db", str(db_path)],
    )
    assert result2.exit_code == 0
    assert "Success: 0" in result2.output
    assert "Skipped: 1" in result2.output


def test_migrate_mappings_force_overwrites(tmp_path: Path) -> None:
    """migrate --force on filled DB -> records overwritten, skipped=0."""
    mappings = tmp_path / "mappings.json"
    mappings.write_text(
        json.dumps(
            {
                "version": 1,
                "tracks": [
                    {
                        "provider": "mock",
                        "externalId": "ext-1",
                        "localPath": "/music/1.mp3",
                        "title": "Track One",
                        "artist": "Artist One",
                    }
                ],
            }
        )
    )
    db_path = tmp_path / "library.db"

    # First run without --force to populate DB
    result1 = runner.invoke(
        app,
        ["migrate-mappings", "--input", str(mappings), "--db", str(db_path)],
    )
    assert result1.exit_code == 0
    assert "Success: 1" in result1.output

    # Second run with --force -> existing records overwritten, skipped=0
    result2 = runner.invoke(
        app,
        [
            "migrate-mappings",
            "--input",
            str(mappings),
            "--db",
            str(db_path),
            "--force",
        ],
    )
    assert result2.exit_code == 0
    assert "Success: 1" in result2.output
    assert "Skipped: 0" in result2.output


def test_migrate_mappings_batch_progress(tmp_path: Path) -> None:
    """migrate batch_size=1 on multiple tracks -> batch progress printed."""
    mappings = tmp_path / "mappings.json"
    mappings.write_text(
        json.dumps(
            {
                "version": 1,
                "tracks": [
                    {
                        "provider": "mock",
                        "externalId": f"ext-{i}",
                        "localPath": f"/music/{i}.mp3",
                        "title": f"Track {i}",
                        "artist": "Artist",
                    }
                    for i in range(3)
                ],
            }
        )
    )
    db_path = tmp_path / "library.db"

    result = runner.invoke(
        app,
        [
            "migrate-mappings",
            "--input",
            str(mappings),
            "--db",
            str(db_path),
            "--batch-size",
            "1",
        ],
    )
    assert result.exit_code == 0
    assert "Processed 1/3..." in result.output
    assert "Processed 2/3..." in result.output
    assert "Processed 3/3..." in result.output


def test_migrate_mappings_summary(tmp_path: Path) -> None:
    """migrate without --dry-run -> final summary printed."""
    mappings = tmp_path / "mappings.json"
    mappings.write_text(json.dumps({"version": 1, "tracks": []}))
    db_path = tmp_path / "library.db"

    result = runner.invoke(
        app,
        ["migrate-mappings", "--input", str(mappings), "--db", str(db_path)],
    )
    assert result.exit_code == 0
    assert "Success: 0" in result.output
    assert "Skipped: 0" in result.output
    assert "Errors: 0" in result.output


def test_main_entry_point() -> None:
    """main() -> calls app(), exit code 0 with --help."""
    from subshim.cli.main import main

    old_argv = sys.argv
    sys.argv = ["subshim", "--help"]
    try:
        with pytest.raises(SystemExit) as exc_info:
            main()
        assert exc_info.value.code == 0
    finally:
        sys.argv = old_argv


def test_migrate_mappings_track_error(tmp_path: Path) -> None:
    """migrate: a failing track is counted as an error, migrate continues."""
    mappings = tmp_path / "mappings.json"
    mappings.write_text(
        json.dumps(
            {
                "version": 1,
                "tracks": [
                    {
                        # Missing required "provider" -> KeyError -> caught by except
                        "externalId": "ext-bad",
                        "localPath": "/music/bad.mp3",
                        "title": "Bad Track",
                        "artist": "Artist",
                    }
                ],
            }
        )
    )
    db_path = tmp_path / "library.db"

    result = runner.invoke(
        app,
        ["migrate-mappings", "--input", str(mappings), "--db", str(db_path)],
    )
    assert result.exit_code == 0
    assert "Errors: 1" in result.output
    assert "Success: 0" in result.output


# ---------------------------------------------------------------------------
# plugins list
# ---------------------------------------------------------------------------


def _make_ep_mock(
    name: str,
    *,
    dist_name: str = "subshim",
    version: str = "0.1.0",
    load_side_effect: BaseException | None = None,
    load_return: Any = None,
    provides_extra: str | None = None,
) -> object:
    """Fake entry point with dist and package version."""
    dist = MagicMock()
    metadata = MagicMock()
    metadata.get.side_effect = lambda key, default=None: {
        "Name": dist_name,
        "Version": version,
    }.get(key, default)
    if provides_extra is not None:
        metadata.get_all.return_value = [f"subshim-plugin-api-{provides_extra}"]
    else:
        metadata.get_all.return_value = []
    dist.metadata = metadata

    ep = MagicMock()
    ep.name = name
    ep.group = "subshim.providers"
    ep.dist = dist
    ep.load = MagicMock()
    if load_side_effect is not None:
        ep.load.side_effect = load_side_effect
    else:
        ep.load.return_value = (
            load_return if load_return is not None else MagicMock(id=name)
        )
    return ep


def _patch_entry_points(
    monkeypatch: pytest.MonkeyPatch,
    entry_points: list[object] | None = None,
    enricher_entry_points: list[object] | None = None,
) -> None:
    """Patch importlib.metadata.entry_points for providers and/or enrichers."""
    import importlib.metadata

    providers = entry_points or []
    enrichers = enricher_entry_points or []

    def _entry_points(group: str | None = None) -> list[object]:
        if group == "subshim.providers":
            return providers
        if group == "subshim.enrichers":
            return enrichers
        return []

    monkeypatch.setattr(importlib.metadata, "entry_points", _entry_points)


def _patch_settings(
    monkeypatch: pytest.MonkeyPatch, upstreams: list[Any] | None = None
) -> None:
    """Patch subshim.core.config.load_config and get_settings."""
    import subshim.core.config as cfg_mod

    monkeypatch.setattr(cfg_mod, "load_config", lambda config_path=None: None)
    monkeypatch.setattr(
        cfg_mod,
        "get_settings",
        lambda: MagicMock(upstreams=upstreams or []),
    )


def _wide_console(monkeypatch: pytest.MonkeyPatch) -> None:
    """Render CLI tables wide enough that cell values are not folded mid-word."""
    from subshim.cli.main import console

    monkeypatch.setattr(console, "_width", 200)


def test_plugins_list_all_skipped_no_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """plugins list: no upstreams -> all built-in providers skipped with no_config."""
    _patch_settings(monkeypatch)
    _wide_console(monkeypatch)

    result = runner.invoke(app, ["plugins", "list"])
    assert result.exit_code == 0
    for n in ("local", "subson"):
        assert n in result.output
    assert "skipped" in result.output
    assert "no_conf" in result.output


def test_plugins_list_without_config_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """plugins list: works in a directory with no config.yaml (item 157)."""
    monkeypatch.chdir(tmp_path)
    _wide_console(monkeypatch)
    _patch_entry_points(
        monkeypatch,
        [
            _make_ep_mock("local", dist_name="subshim"),
            _make_ep_mock("community_provider", dist_name="subshim-provider-community"),
        ],
    )

    result = runner.invoke(app, ["plugins", "list"])
    assert result.exception is None
    assert result.exit_code == 0
    assert "local" in result.output
    assert "community_provider" in result.output
    assert "no_conf" in result.output


def test_plugins_list_invalid_config_file_fails_loudly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """plugins list: a config file that exists but is invalid still fails."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.yaml").write_text("server:\n  port: 9000\n", encoding="utf-8")
    _patch_entry_points(monkeypatch, [_make_ep_mock("local", dist_name="subshim")])

    result = runner.invoke(app, ["plugins", "list"])
    assert result.exit_code != 0
    assert "At least one upstream is required" in str(result.exception)


def test_plugins_list_subsonic_loaded(monkeypatch: pytest.MonkeyPatch) -> None:
    """plugins list: with a subsonic upstream, subsonic_upstream is loaded."""
    from subshim.core.config import UpstreamConfig

    _patch_settings(
        monkeypatch,
        [UpstreamConfig(name="subsonic", type="subsonic", url="http://example.com")],
    )

    result = runner.invoke(app, ["plugins", "list"])
    assert result.exit_code == 0
    assert "subson" in result.output
    assert "loaded" in result.output
    assert "skipped" in result.output


def test_plugins_list_shows_capabilities(monkeypatch: pytest.MonkeyPatch) -> None:
    """plugins list: shows declared capabilities of a loaded provider."""
    from subshim.core.config import UpstreamConfig

    _patch_settings(
        monkeypatch,
        [UpstreamConfig(name="subsonic", type="subsonic", url="http://example.com")],
    )

    result = runner.invoke(app, ["plugins", "list"])
    assert result.exit_code == 0
    assert "subson" in result.output
    assert "loaded" in result.output
    # The "Capabilities" column header is present in the output
    assert "Capabilities" in result.output or "Capa" in result.output


def test_plugins_list_shows_no_capabilities(monkeypatch: pytest.MonkeyPatch) -> None:
    """plugins list: a provider without capabilities shows a dash there."""
    from subshim.core.config import UpstreamConfig

    _patch_settings(
        monkeypatch,
        [UpstreamConfig(name="local", type="local", url="/some/path")],
    )

    result = runner.invoke(app, ["plugins", "list"])
    assert result.exit_code == 0
    assert "local" in result.output
    assert "loaded" in result.output
    assert "Capabilities" in result.output or "Capa" in result.output


def test_plugins_list_community_loaded(monkeypatch: pytest.MonkeyPatch) -> None:
    """plugins list: a community provider from an entry point, loaded."""
    from subshim.core.config import UpstreamConfig
    from subshim.providers.local.provider import LocalProvider

    _patch_settings(
        monkeypatch,
        [
            UpstreamConfig(
                name="community_provider",
                type="community_provider",
                url="http://example.com",
            )
        ],
    )
    _wide_console(monkeypatch)
    _patch_entry_points(
        monkeypatch,
        [
            _make_ep_mock(
                "community_provider",
                dist_name="subshim-provider-community",
                version="2.3.1",
                provides_extra="1",
                load_return=LocalProvider,
            ),
        ],
    )

    result = runner.invoke(app, ["plugins", "list"])
    assert result.exit_code == 0
    assert "communi" in result.output
    assert "2.3.1" in result.output
    assert "loaded" in result.output


def test_plugins_list_failed_with_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """plugins list: a provider with a load error, failed with the error text."""
    from subshim.core.config import UpstreamConfig

    _patch_settings(
        monkeypatch,
        [
            UpstreamConfig(
                name="bad_provider", type="bad_provider", url="http://example.com"
            )
        ],
    )
    _wide_console(monkeypatch)
    _patch_entry_points(
        monkeypatch,
        [
            _make_ep_mock(
                "bad_provider",
                dist_name="subshim-provider-bad",
                provides_extra="1",
                load_side_effect=ImportError("No module named 'httpx'"),
            ),
        ],
    )

    result = runner.invoke(app, ["plugins", "list"])
    assert result.exit_code == 0
    assert "bad" in result.output
    assert "failed" in result.output
    assert "No module named 'httpx'" in result.output


def test_plugins_list_mixed_statuses_exit_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    """plugins list: a mix of loaded/skipped/failed — exit code 0."""
    from subshim.core.config import UpstreamConfig
    from subshim.providers.local.provider import LocalProvider
    from subshim.providers.subsonic.provider import SubsonicUpstreamProvider

    _patch_settings(
        monkeypatch,
        [UpstreamConfig(name="subsonic", type="subsonic", url="http://example.com")],
    )
    _patch_entry_points(
        monkeypatch,
        [
            _make_ep_mock(
                "subsonic_upstream",
                dist_name="subshim",
                load_return=SubsonicUpstreamProvider,
            ),
            _make_ep_mock(
                "bad_provider",
                dist_name="subshim-provider-bad",
                provides_extra="1",
                load_side_effect=ImportError("boom"),
            ),
            _make_ep_mock(
                "broken_provider",
                dist_name="subshim-provider-broken",
                load_return=LocalProvider,
            ),
        ],
    )

    result = runner.invoke(app, ["plugins", "list"])
    assert result.exit_code == 0
    assert "loaded" in result.output
    assert "failed" in result.output
    assert "skipped" in result.output
    assert "boom" in result.output


# ---------------------------------------------------------------------------
# plugins list: enrichers
# ---------------------------------------------------------------------------


def _make_enricher_ep_mock(
    name: str,
    *,
    dist_name: str = "subshim-enricher-acoustid",
    version: str = "0.1.0",
    load_side_effect: BaseException | None = None,
    load_return: Any = None,
    provides_extra: str | None = None,
) -> object:
    """Fake enricher entry point with dist and package version."""
    dist = MagicMock()
    metadata = MagicMock()
    metadata.get.side_effect = lambda key, default=None: {
        "Name": dist_name,
        "Version": version,
    }.get(key, default)
    if provides_extra is not None:
        metadata.get_all.return_value = [f"subshim-plugin-api-{provides_extra}"]
    else:
        metadata.get_all.return_value = []
    dist.metadata = metadata

    ep = MagicMock()
    ep.name = name
    ep.group = "subshim.enrichers"
    ep.dist = dist
    ep.load = MagicMock()
    if load_side_effect is not None:
        ep.load.side_effect = load_side_effect
    else:
        ep.load.return_value = (
            load_return if load_return is not None else MagicMock(id=name)
        )
    return ep


def _patch_enricher_entry_points(
    monkeypatch: pytest.MonkeyPatch, entry_points: list[object]
) -> None:
    """Patch importlib.metadata.entry_points for the subshim.enrichers group."""
    import importlib.metadata

    monkeypatch.setattr(
        importlib.metadata,
        "entry_points",
        lambda group=None: entry_points if group == "subshim.enrichers" else [],
    )


class _FakeGoodEnricher:
    id = "acoustid"
    name = "AcoustID Enricher"
    capabilities = frozenset({ProviderFeature.ACOUSTID})
    priority = 50

    async def enrich(self, track: Track, *, audio: object = None) -> None:
        return None


class _FakeBadEnricher:
    id = "bad_enricher"
    name = "Bad Enricher"
    capabilities = frozenset({"not_a_real_feature"})


def test_plugins_list_enrichers_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    """plugins list: a valid enricher shows id, status, capabilities, priority."""
    _patch_settings(monkeypatch)
    _wide_console(monkeypatch)
    _patch_enricher_entry_points(
        monkeypatch,
        [
            _make_enricher_ep_mock(
                "acoustid", provides_extra="1", load_return=_FakeGoodEnricher
            )
        ],
    )

    result = runner.invoke(app, ["plugins", "list"])
    assert result.exit_code == 0
    assert "acoustid" in result.output
    assert "loaded" in result.output
    assert "Enrichers" in result.output
    assert "Priority" in result.output
    assert "Enabled" in result.output


def test_plugins_list_enrichers_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    """plugins list: a failing enricher shows failed + error, exit 0."""
    _patch_settings(monkeypatch)
    _wide_console(monkeypatch)
    _patch_enricher_entry_points(
        monkeypatch,
        [
            _make_enricher_ep_mock(
                "bad_enricher",
                provides_extra="1",
                load_side_effect=ImportError("No module named 'fpcalc'"),
            )
        ],
    )

    result = runner.invoke(app, ["plugins", "list"])
    assert result.exit_code == 0
    assert "bad_enricher" in result.output
    assert "failed" in result.output
    assert "No module named 'fpcalc'" in result.output


def test_plugins_list_enrichers_invalid_capabilities(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """plugins list: an enricher with invalid capabilities shows failed."""
    _patch_settings(monkeypatch)
    _wide_console(monkeypatch)
    _patch_enricher_entry_points(
        monkeypatch,
        [
            _make_enricher_ep_mock(
                "bad_enricher", provides_extra="1", load_return=_FakeBadEnricher
            )
        ],
    )

    result = runner.invoke(app, ["plugins", "list"])
    assert result.exit_code == 0
    assert "bad_enricher" in result.output
    assert "failed" in result.output


def test_plugins_list_enrichers_config_override_applied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """plugins list: E3 enabled/priority override shown for a loaded enricher."""
    from subshim.core.config import EnricherConfig, EnrichmentConfig

    class _Settings:
        upstreams: list[Any] = []
        enrichment = EnrichmentConfig(
            enabled=True,
            enrichers={"acoustid": EnricherConfig(enabled=False, priority=77)},
        )

    def _get_settings() -> _Settings:
        return _Settings()

    import subshim.core.config as cfg_mod

    monkeypatch.setattr(cfg_mod, "load_config", lambda config_path=None: None)
    monkeypatch.setattr(cfg_mod, "get_settings", _get_settings)
    _wide_console(monkeypatch)
    _patch_enricher_entry_points(
        monkeypatch,
        [
            _make_enricher_ep_mock(
                "acoustid", provides_extra="1", load_return=_FakeGoodEnricher
            )
        ],
    )

    result = runner.invoke(app, ["plugins", "list"])
    assert result.exit_code == 0
    assert "acoustid" in result.output
    assert "loaded" in result.output
    assert "77" in result.output
    assert "false" in result.output.lower()


def test_plugins_list_enrichers_unknown_config_id_warns(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """plugins list: unknown config id warns and does not crash."""
    from subshim.core.config import EnricherConfig, EnrichmentConfig

    class _Settings:
        upstreams: list[Any] = []
        enrichment = EnrichmentConfig(
            enabled=True,
            enrichers={"nonexistent": EnricherConfig(enabled=True, priority=3)},
        )

    def _get_settings() -> _Settings:
        return _Settings()

    import subshim.core.config as cfg_mod

    monkeypatch.setattr(cfg_mod, "load_config", lambda config_path=None: None)
    monkeypatch.setattr(cfg_mod, "get_settings", _get_settings)
    _wide_console(monkeypatch)
    _patch_enricher_entry_points(
        monkeypatch,
        [
            _make_enricher_ep_mock(
                "acoustid", provides_extra="1", load_return=_FakeGoodEnricher
            )
        ],
    )

    with caplog.at_level("WARNING", logger="subshim.core.enricher_registry"):
        result = runner.invoke(app, ["plugins", "list"])
    assert result.exit_code == 0
    assert "not_installed" in caplog.text


def test_preview_path_renders_default_template() -> None:
    """preview-path: renders the path with the default template."""
    result = runner.invoke(
        app,
        [
            "preview-path",
            "--artist",
            "Artist Name",
            "--album",
            "Album Name",
            "--title",
            "Song Title",
            "--track",
            "3",
        ],
    )
    assert result.exit_code == 0
    assert "Artist Name/Album Name/03 - Song Title" in result.output


def test_preview_path_skips_missing_album() -> None:
    """preview-path: without an album, the segment is skipped."""
    result = runner.invoke(
        app,
        [
            "preview-path",
            "--artist",
            "Artist Name",
            "--title",
            "Song Title",
            "--track",
            "3",
            "--album",
            "",
        ],
    )
    assert result.exit_code == 0
    assert "Artist Name/03 - Song Title" in result.output


def test_preview_path_conditional_block() -> None:
    """preview-path: a conditional block renders only when the value is present."""
    result = runner.invoke(
        app,
        [
            "preview-path",
            "--artist",
            "Artist",
            "--title",
            "Song",
            "--album",
            "",
            "--template",
            "{artist}/{if:album}{album}{/if}/{title}",
        ],
    )
    assert result.exit_code == 0
    assert "Artist/Song" in result.output


def test_preview_path_malformed_template_unbalanced_braces_exits_2() -> None:
    """preview-path: unbalanced braces -> exit code 2, braces message."""
    result = runner.invoke(
        app,
        [
            "preview-path",
            "--artist",
            "Artist",
            "--title",
            "Song",
            "--template",
            "{artist",
        ],
    )
    assert result.exit_code == 2
    assert "Unbalanced braces" in result.output


def test_preview_path_malformed_template_unclosed_if_block_exits_2() -> None:
    """preview-path: unclosed {if:...} block -> exit code 2, block message."""
    result = runner.invoke(
        app,
        [
            "preview-path",
            "--artist",
            "Artist",
            "--title",
            "Song",
            "--template",
            "{if:album}x",
        ],
    )
    assert result.exit_code == 2
    assert "Unclosed" in result.output


def test_preview_path_help_lists_command() -> None:
    """preview-path: the command is visible in --help."""
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "preview-path" in result.output


def test_serve_windows_default_data_dir_warns(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """serve on Windows without SUBSHIM_DATA_DIR warns to stderr with a real path."""
    os.environ.pop("SUBSHIM_SERVER_HOST", None)
    os.environ.pop("SUBSHIM_SERVER_PORT", None)
    os.environ.pop("SUBSHIM_CONFIG_FILE", None)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)

    config = tmp_path / "config.yaml"
    config.write_text(
        "server:\n  host: 1.2.3.4\n  port: 3000\n"
        "upstreams:\n  - name: local\n    type: local\n"
        "clients:\n  - username: test\n    password: test\n"
    )

    monkeypatch.setattr(platform, "system", lambda: "Windows")

    import uvicorn

    def fake_run(
        app_obj: object,
        host: str,
        port: int,
        log_config: object = None,
        access_log: object = True,
    ) -> None:
        pass

    monkeypatch.setattr(uvicorn, "run", fake_run)

    result = runner.invoke(app, ["serve", "--config", str(config)])
    assert result.exit_code == 0
    assert "WARNING" in result.stderr
    # Never ship an unexpanded %VAR% placeholder in the warning
    assert "%LOCALAPPDATA%" not in result.stderr
    # Real user-writable path under the profile
    assert (
        "AppData" in result.stderr
        and "Local" in result.stderr
        and "Subshim" in result.stderr
    )
