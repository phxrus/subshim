"""Tests for the optional persistent JSONL access log (ADR-0037)."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import platform
import threading
from collections.abc import AsyncIterator, MutableMapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response, StreamingResponse
from starlette.routing import Route
from structlog.testing import capture_logs

import subshim.access_log as access_log_module
import subshim.api.main as main_module
from subshim.access_log import (
    AccessLogSink,
    build_access_record,
    format_timestamp,
    is_secret_key,
    sanitize_params,
)
from subshim.api.main import _RequestLoggingMiddleware
from subshim.core import config as config_module
from subshim.core.config import (
    LoggingConfig,
    Settings,
    load_config,
    resolve_access_log_dir,
)


def _minimal_config(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "upstreams": [
            {
                "name": "local",
                "type": "local",
                "url": "/music",
                "default": True,
            }
        ],
        "clients": [{"username": "testuser", "password": "testpass"}],
        "logging": {
            "level": "info",
            "format": "json",
            "suppress": ["httpx", "httpcore", "httpx2", "httpcore2"],
        },
    }
    data.update(overrides)
    return data


def _settings(**overrides: Any) -> Settings:
    return Settings.model_validate(_minimal_config(**overrides))


def _write_config_file(tmp_path: Path, data: dict[str, Any]) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def _restore_global_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config_module, "settings", config_module.settings)


def _scope(
    *,
    method: str = "GET",
    path: str = "/rest/search3",
    query: bytes = b"",
    client: tuple[str, int] | None = ("192.0.2.10", 54321),
    headers: list[tuple[bytes, bytes]] | None = None,
) -> dict[str, Any]:
    scope: dict[str, Any] = {
        "type": "http",
        "method": method,
        "path": path,
        "query_string": query,
        "headers": headers or [],
    }
    if client is not None:
        scope["client"] = client
    return scope


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def test_access_log_defaults_and_data_dir_resolution(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    settings = _settings()
    access_log = settings.logging.access_log
    assert access_log.enabled is False
    assert access_log.retention_days == 14
    assert access_log.dir == "/data/logs/access"
    assert settings.logging.access is True
    assert settings.logging.level == "info"

    data_dir = tmp_path / "data"
    settings = _settings(data_dir=str(data_dir))
    assert Path(settings.logging.access_log.dir) == data_dir / "logs" / "access"


def test_access_log_subshim_data_dir_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config = _write_config_file(tmp_path, _minimal_config())
    data_dir = tmp_path / "env-data"
    monkeypatch.setenv("SUBSHIM_DATA_DIR", str(data_dir))
    settings = load_config(config)
    assert Path(settings.logging.access_log.dir) == data_dir / "logs" / "access"
    assert not (data_dir / "logs" / "access").exists()


def test_access_log_windows_data_dir_resolution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setenv("LOCALAPPDATA", "C:/Users/test/AppData/Local")
    settings = _settings()
    assert (
        settings.logging.access_log.dir
        == "C:/Users/test/AppData/Local/Subshim/logs/access"
    )


def test_access_log_env_overrides_all_keys(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data = _minimal_config(
        logging={
            "level": "info",
            "format": "console",
            "access_log": {
                "enabled": False,
                "dir": "/yaml/path",
                "retention_days": 14,
            },
        }
    )
    config = _write_config_file(tmp_path, data)
    env_dir = tmp_path / "env-logs"
    monkeypatch.setenv("SUBSHIM_LOGGING__ACCESS_LOG__ENABLED", "true")
    monkeypatch.setenv("SUBSHIM_LOGGING__ACCESS_LOG__DIR", str(env_dir))
    monkeypatch.setenv("SUBSHIM_LOGGING__ACCESS_LOG__RETENTION_DAYS", "5")

    settings = load_config(config)
    assert settings.logging.access_log.enabled is True
    assert Path(settings.logging.access_log.dir) == env_dir
    assert settings.logging.access_log.retention_days == 5
    assert settings.logging.format == "console"


@pytest.mark.parametrize("value", [0, -1, -30, 1.5, True, "abc", ""])
def test_access_log_invalid_retention_days_rejected(value: Any) -> None:
    with pytest.raises(ValidationError) as exc_info:
        _settings(logging={"access_log": {"retention_days": value}})
    assert "logging.access_log.retention_days" in str(exc_info.value)


@pytest.mark.parametrize("value, expected", [(1, 1), (14, 14), ("3", 3)])
def test_access_log_valid_retention_days(value: Any, expected: int) -> None:
    settings = _settings(logging={"access_log": {"retention_days": value}})
    assert settings.logging.access_log.retention_days == expected


def test_access_log_relative_and_absolute_dir_resolution(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    data = _minimal_config(data_dir=str(tmp_path / "data"))
    data["logging"]["access_log"] = {"enabled": True, "dir": "relative/logs"}
    settings = Settings.model_validate(data)
    assert Path(settings.logging.access_log.dir) == tmp_path / "relative" / "logs"
    assert not (tmp_path / "relative").exists()

    absolute = tmp_path / "absolute" / "logs"
    data["logging"]["access_log"] = {"enabled": True, "dir": str(absolute)}
    settings = Settings.model_validate(data)
    assert Path(settings.logging.access_log.dir) == absolute


def test_resolve_access_log_dir_posix_and_windows_paths() -> None:
    assert resolve_access_log_dir("/data", "", cwd="/work") == "/data/logs/access"
    assert (
        resolve_access_log_dir("C:/Users/test/AppData/Local/Subshim", "", cwd="C:/work")
        == "C:/Users/test/AppData/Local/Subshim/logs/access"
    )
    assert resolve_access_log_dir("/data", "logs/a", cwd="/work") == "/work/logs/a"
    assert (
        resolve_access_log_dir("C:/data", "logs/a", cwd="C:/work") == "C:/work/logs/a"
    )
    assert (
        resolve_access_log_dir("/data", "/var/log/subshim", cwd="/work")
        == "/var/log/subshim"
    )
    assert (
        resolve_access_log_dir("/data", "D:/logs/access", cwd="/work")
        == "D:/logs/access"
    )
    assert (
        resolve_access_log_dir("/data", r"\\server\share\logs", cwd="/work")
        == r"\\server\share\logs"
    )


def test_config_cli_dump_includes_resolved_access_log_dir(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from subshim.cli.main import app as cli_app

    data_dir = tmp_path / "data"
    data = _minimal_config(
        data_dir=str(data_dir),
        logging={
            "level": "info",
            "format": "json",
            "access_log": {"enabled": True, "retention_days": 7},
        },
    )
    config = _write_config_file(tmp_path, data)
    result = CliRunner().invoke(cli_app, ["config", "dump", "--config", str(config)])
    assert result.exit_code == 0, result.output
    parsed = yaml.safe_load(result.output)
    assert parsed["logging"]["access_log"]["enabled"] is True
    assert parsed["logging"]["access_log"]["retention_days"] == 7
    assert Path(parsed["logging"]["access_log"]["dir"]) == (
        data_dir / "logs" / "access"
    )
    assert not (data_dir / "logs" / "access").exists()


# ---------------------------------------------------------------------------
# Record building and sanitization
# ---------------------------------------------------------------------------


def test_format_timestamp_utc_milliseconds() -> None:
    aware = dt.datetime(2026, 12, 31, 14, 34, 56, 789123, tzinfo=dt.UTC)
    assert format_timestamp(aware) == "2026-12-31T14:34:56.789Z"
    offset = dt.datetime(
        2026, 12, 31, 19, 34, 56, 789999, tzinfo=dt.timezone(dt.timedelta(hours=5))
    )
    assert format_timestamp(offset) == "2026-12-31T14:34:56.789Z"
    naive = dt.datetime(2026, 1, 2, 3, 4, 5, 6000)
    assert format_timestamp(naive) == "2026-01-02T03:04:05.006Z"


def test_build_access_record_schema_sanitization_and_fields() -> None:
    scope = _scope(
        query=(
            b"u=alice&p=secret&t=token123&s=salt12&c=my-client&v=1.16.1&f=json"
            b"&query=radiohead&id=a&id=b&blank=&password=hunter2&Token=abc"
            b"&url=https%3A%2F%2Fuser%3Apass%40host%2Frest"
        ),
        headers=[
            (b"user-agent", b"MyClient/1.0"),
            (b"authorization", b"Bearer header-secret"),
            (b"cookie", b"session=cookie-secret"),
            (b"x-forwarded-for", b"203.0.113.99"),
        ],
    )
    record = build_access_record(
        scope,
        status=200,
        duration_ms=42.3004,
        response_size=18432,
        timestamp=dt.datetime(2026, 12, 31, 12, 34, 56, 789123, tzinfo=dt.UTC),
    )
    assert list(record) == [
        "timestamp",
        "client",
        "method",
        "path",
        "params",
        "status",
        "duration_ms",
        "response_size",
        "user_agent",
    ]
    assert record == {
        "timestamp": "2026-12-31T12:34:56.789Z",
        "client": "192.0.2.10",
        "method": "GET",
        "path": "/rest/search3",
        "params": {
            "u": "***",
            "p": "***",
            "t": "***",
            "s": "***",
            "c": "my-client",
            "v": "1.16.1",
            "f": "json",
            "query": "radiohead",
            "id": ["a", "b"],
            "blank": "",
            "password": "***",
            "Token": "***",
            "url": "https://***@host/rest",
        },
        "status": 200,
        "duration_ms": 42.3,
        "response_size": 18432,
        "user_agent": "MyClient/1.0",
    }
    serialized = json.dumps(record)
    for forbidden in (
        "secret",
        "token123",
        "salt12",
        "hunter2",
        "header-secret",
        "cookie-secret",
        "203.0.113.99",
    ):
        assert forbidden not in serialized
    assert isinstance(record["status"], int)
    assert isinstance(record["duration_ms"], float)
    assert isinstance(record["response_size"], int)


def test_build_access_record_optional_client_and_user_agent() -> None:
    record = build_access_record(
        _scope(client=None, headers=[(b"x-forwarded-for", b"203.0.113.9")]),
        status=204,
        duration_ms=-1.5,
        response_size=-2,
    )
    assert record["client"] == ""
    assert record["user_agent"] == ""
    assert record["params"] == {}
    assert record["duration_ms"] == 0.0
    assert record["response_size"] == 0
    assert record["status"] == 204


@pytest.mark.parametrize(
    "name",
    [
        "p",
        "P",
        "t",
        "s",
        "password",
        "PassWord",
        "token",
        "u",
        "user",
        "username",
        "pass",
        "passwd",
        "salt",
        "secret",
        "authorization",
        "proxy_authorization",
        "proxy-authorization",
        "cookie",
        "set_cookie",
        "set-cookie",
        "api_key",
        "api-key",
        "apikey",
        "access_token",
        "access-token",
        "credential",
        "credentials",
        "x-api-key",
        "my_token",
        "some-password-field",
    ],
)
def test_secret_parameter_names_are_masked_case_insensitively(name: str) -> None:
    assert is_secret_key(name)
    assert sanitize_params(f"{name}=secretvalue") == {name: "***"}


@pytest.mark.parametrize(
    "name",
    ["c", "v", "f", "id", "query", "albumId", "artistId", "limit", "offset"],
)
def test_non_secret_parameter_names_remain_visible(name: str) -> None:
    assert not is_secret_key(name)
    assert sanitize_params(f"{name}=visible+value") == {name: "visible value"}


def test_sanitize_params_repeats_blank_values_and_empty_query() -> None:
    assert sanitize_params(b"") == {}
    assert sanitize_params("a=1&a=2&b=&p=x&p=y") == {
        "a": ["1", "2"],
        "b": "",
        "p": ["***", "***"],
    }


def test_configured_secrets_and_url_userinfo_are_scrubbed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _settings(
        upstreams=[
            {
                "name": "local",
                "type": "local",
                "url": "/music",
                "username": "upstream-user",
                "password": "upstream-pass",
                "default": True,
            }
        ],
        clients=[{"username": "client-user", "password": "client-pass"}],
    )
    monkeypatch.setattr(config_module, "settings", settings)
    scope = _scope(
        path="/rest/stream/client-user/upstream-pass",
        query=(
            b"query=hello+client-pass+upstream-user"
            b"&url=https%3A%2F%2Fclient-user%3Aclient-pass%40example.com%2Fx"
        ),
        headers=[(b"user-agent", b"Agent client-user upstream-pass")],
    )
    record = build_access_record(
        scope,
        status=200,
        duration_ms=1.0,
        response_size=0,
        timestamp=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
    )
    assert record["path"] == "/rest/stream/***/***"
    assert record["params"]["query"] == "hello *** ***"
    assert record["params"]["url"] == "https://***@example.com/x"
    assert record["user_agent"] == "Agent *** ***"
    serialized = json.dumps(record)
    for secret in ("client-user", "client-pass", "upstream-user", "upstream-pass"):
        assert secret not in serialized


def test_configured_secrets_preserve_access_log_field_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _settings(clients=[{"username": "user", "password": "pass"}])
    monkeypatch.setattr(config_module, "settings", settings)
    scope = _scope(
        path="/rest/search3",
        query=(
            b"available_for_premium_users=true&user_info=ok&user-id=1"
            b"&u=user&p=pass&t=token123&s=salt12&password=pass&token=token123"
            b"&fields=%7B%22available_for_premium_users%22%3Atrue%2C"
            b"%22user_info%22%3A%22ok%22%7D"
        ),
    )
    record = build_access_record(
        scope,
        status=200,
        duration_ms=1.0,
        response_size=0,
        timestamp=dt.datetime(2026, 12, 31, tzinfo=dt.UTC),
    )
    assert list(record) == [
        "timestamp",
        "client",
        "method",
        "path",
        "params",
        "status",
        "duration_ms",
        "response_size",
        "user_agent",
    ]
    assert record["path"] == "/rest/search3"
    assert record["params"] == {
        "available_for_premium_users": "true",
        "user_info": "ok",
        "user-id": "1",
        "u": "***",
        "p": "***",
        "t": "***",
        "s": "***",
        "password": "***",
        "token": "***",
        "fields": '{"available_for_premium_users":true,"user_info":"ok"}',
    }
    serialized = json.dumps(record)
    for secret in ("token123", "salt12"):
        assert secret not in serialized


def test_middleware_access_path_preserves_field_names_with_configured_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _settings(clients=[{"username": "user", "password": "pass"}])
    app = _middleware_app(None, settings=settings, monkeypatch=monkeypatch)
    with TestClient(app) as client, capture_logs() as logs:
        response = client.get(
            "/ok?available_for_premium_users=true&user_info=ok&user-id=1"
            "&u=user&p=pass&t=token123&s=salt12&password=pass&token=token123"
        )
        assert response.status_code == 200
    access_events = [event for event in logs if event["event"] == "access"]
    assert len(access_events) == 1
    assert access_events[0]["path"] == (
        "/ok?available_for_premium_users=true&user_info=ok&user-id=1"
        "&u=***&p=***&t=***&s=***&password=***&token=***"
    )


def test_request_and_response_bodies_and_auth_headers_are_not_in_record() -> None:
    scope = _scope(
        method="POST",
        path="/rest/stream",
        query=b"id=123&c=client&p=topsecret",
        headers=[
            (b"user-agent", b"UA"),
            (b"authorization", b"Basic dXNlcjpwYXNz"),
            (b"cookie", b"session=abc"),
            (b"set-cookie", b"session=def"),
        ],
    )
    scope["body"] = b"request-body-secret"
    record = build_access_record(
        scope,
        status=200,
        duration_ms=5.0,
        response_size=19,
        timestamp=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
    )
    serialized = json.dumps(record)
    assert "request-body-secret" not in serialized
    assert "dXNlcjpwYXNz" not in serialized
    assert "session=abc" not in serialized
    assert "response-body" not in serialized
    assert "Authorization" not in serialized
    assert "cookie" not in serialized.lower()
    assert "set-cookie" not in serialized.lower()


# ---------------------------------------------------------------------------
# Sink behavior, rotation and retention
# ---------------------------------------------------------------------------


def _record(
    timestamp: str = "2026-12-31T12:34:56.789Z",
    *,
    path: str = "/health",
    status: int = 200,
    response_size: int = 2,
) -> dict[str, Any]:
    return {
        "timestamp": timestamp,
        "client": "192.0.2.10",
        "method": "GET",
        "path": path,
        "params": {},
        "status": status,
        "duration_ms": 1.25,
        "response_size": response_size,
        "user_agent": "",
    }


@pytest.mark.asyncio
async def test_sink_writes_exact_jsonl_and_flushes(tmp_path: Path) -> None:
    log_dir = tmp_path / "new" / "access"
    today = dt.datetime(2026, 12, 31, 12, 0, tzinfo=dt.UTC)
    sink = AccessLogSink(log_dir, clock=lambda: today)
    assert not log_dir.exists()
    await sink.start()
    scope = _scope(query=b"u=alice&p=secret&c=my-client&query=hello")
    sink.log_request(scope, status=200, duration_ms=3.456, response_size=5)
    await sink.stop()

    files = sorted(log_dir.iterdir())
    assert len(files) == 1
    assert files[0].name == "requests-2026-12-31.jsonl"
    raw = files[0].read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert raw.endswith(b"\n")
    lines = raw.decode("utf-8").splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert list(record) == [
        "timestamp",
        "client",
        "method",
        "path",
        "params",
        "status",
        "duration_ms",
        "response_size",
        "user_agent",
    ]
    assert record["path"] == "/rest/search3"
    assert record["params"] == {
        "u": "***",
        "p": "***",
        "c": "my-client",
        "query": "hello",
    }
    assert record["status"] == 200
    assert record["response_size"] == 5


@pytest.mark.asyncio
async def test_sink_injected_clock_controls_record_date(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        access_log_module,
        "utc_now",
        lambda: dt.datetime(2027, 1, 2, 12, 0, tzinfo=dt.UTC),
    )
    log_dir = tmp_path / "logs"
    day = dt.datetime(2026, 12, 31, 23, 59, 59, tzinfo=dt.UTC)
    sink = AccessLogSink(log_dir, clock=lambda: day)
    await sink.start()
    sink.log_request(_scope(), status=200, duration_ms=1, response_size=1)
    await sink.stop()

    path = log_dir / "requests-2026-12-31.jsonl"
    assert path.exists()
    assert not (log_dir / "requests-2027-01-02.jsonl").exists()
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["timestamp"] == "2026-12-31T23:59:59.000Z"


@pytest.mark.asyncio
async def test_sink_same_day_restart_appends(tmp_path: Path) -> None:
    log_dir = tmp_path / "logs"
    day = dt.datetime(2026, 12, 31, 23, 59, 59, tzinfo=dt.UTC)
    first = AccessLogSink(log_dir, clock=lambda: day)
    await first.start()
    first.log_request(_scope(), status=200, duration_ms=1, response_size=1)
    await first.stop()

    second = AccessLogSink(log_dir, clock=lambda: day)
    await second.start()
    second.log_request(
        _scope(path="/health"), status=200, duration_ms=2, response_size=2
    )
    await second.stop()

    path = log_dir / "requests-2026-12-31.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    records = [json.loads(line) for line in lines]
    assert [r["path"] for r in records] == ["/rest/search3", "/health"]


@pytest.mark.asyncio
async def test_sink_rollover_creates_next_day_without_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    current = [dt.datetime(2026, 12, 31, 23, 59, 59, tzinfo=dt.UTC)]
    monkeypatch.setattr(access_log_module, "utc_now", lambda: current[0])
    log_dir = tmp_path / "logs"
    sink = AccessLogSink(log_dir)
    await sink.start()
    sink.log_request(_scope(path="/day1"), status=200, duration_ms=1, response_size=1)
    queue = sink._queue
    assert queue is not None
    await queue.join()
    current[0] = dt.datetime(2027, 1, 1, 0, 0, 1, tzinfo=dt.UTC)
    sink.log_request(_scope(path="/day2"), status=200, duration_ms=1, response_size=1)
    await queue.join()
    await sink.stop()

    day1 = json.loads(
        (log_dir / "requests-2026-12-31.jsonl").read_text(encoding="utf-8")
    )
    day2 = json.loads(
        (log_dir / "requests-2027-01-01.jsonl").read_text(encoding="utf-8")
    )
    assert day1["path"] == "/day1"
    assert day2["path"] == "/day2"
    assert day1["timestamp"].startswith("2026-12-31T")
    assert day2["timestamp"].startswith("2027-01-01T")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "retention_days, kept, deleted",
    [
        (1, ["2026-12-31"], ["2026-12-30", "2026-12-01"]),
        (
            14,
            ["2026-12-31", "2026-12-18"],
            ["2026-12-17", "2025-12-31"],
        ),
    ],
)
async def test_sink_retention_startup_boundaries(
    tmp_path: Path,
    retention_days: int,
    kept: list[str],
    deleted: list[str],
) -> None:
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    for date in kept + deleted:
        (log_dir / f"requests-{date}.jsonl").write_text("old\n", encoding="utf-8")
    today = dt.datetime(2026, 12, 31, 12, 0, tzinfo=dt.UTC)
    sink = AccessLogSink(log_dir, retention_days=retention_days, clock=lambda: today)
    await sink.start()
    await sink.stop()

    for date in kept:
        assert (log_dir / f"requests-{date}.jsonl").exists()
    for date in deleted:
        assert not (log_dir / f"requests-{date}.jsonl").exists()


@pytest.mark.asyncio
async def test_sink_retention_ignores_unrelated_malformed_future_and_directories(
    tmp_path: Path,
) -> None:
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    names = [
        "notes.txt",
        "other.jsonl",
        "requests-2026-1-1.jsonl",
        "requests-2026-02-30.jsonl",
        "requests-bad.jsonl",
        "requests-2027-01-01.jsonl",
    ]
    for name in names:
        (log_dir / name).write_text("keep\n", encoding="utf-8")
    matching_dir = log_dir / "requests-2025-01-01.jsonl"
    matching_dir.mkdir()
    today = dt.datetime(2026, 12, 31, 12, 0, tzinfo=dt.UTC)
    sink = AccessLogSink(log_dir, retention_days=14, clock=lambda: today)
    await sink.start()
    await sink.stop()

    for name in names:
        assert (log_dir / name).exists(), name
    assert matching_dir.exists()


@pytest.mark.asyncio
async def test_sink_retention_does_not_follow_symlinks(tmp_path: Path) -> None:
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    outside = tmp_path / "outside-requests-2025-01-01.jsonl"
    outside.write_text("keep\n", encoding="utf-8")
    link = log_dir / "requests-2025-01-01.jsonl"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlink creation is not supported on this platform")
    today = dt.datetime(2026, 12, 31, 12, 0, tzinfo=dt.UTC)
    sink = AccessLogSink(log_dir, retention_days=14, clock=lambda: today)
    await sink.start()
    await sink.stop()

    assert link.is_symlink()
    assert outside.exists()


@pytest.mark.asyncio
async def test_sink_rollover_cleanup_deletes_old_day_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    current = [dt.datetime(2026, 12, 30, 12, 0, tzinfo=dt.UTC)]
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    (log_dir / "requests-2026-12-30.jsonl").write_text("old\n", encoding="utf-8")
    sink = AccessLogSink(log_dir, retention_days=1)
    monkeypatch.setattr(access_log_module, "utc_now", lambda: current[0])
    await sink.start()
    sink.log_request(_scope(path="/day1"), status=200, duration_ms=1, response_size=1)
    queue = sink._queue
    assert queue is not None
    await queue.join()
    current[0] = dt.datetime(2026, 12, 31, 12, 0, tzinfo=dt.UTC)
    sink.log_request(_scope(path="/day2"), status=200, duration_ms=1, response_size=1)
    await queue.join()
    await sink.stop()

    assert not (log_dir / "requests-2026-12-30.jsonl").exists()
    assert (log_dir / "requests-2026-12-31.jsonl").exists()


@pytest.mark.asyncio
async def test_sink_cleanup_failure_is_nonfatal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    old_file = log_dir / "requests-2025-01-01.jsonl"
    old_file.write_text("old\n", encoding="utf-8")

    def fail_unlink(path: Any, *args: Any, **kwargs: Any) -> None:
        raise PermissionError(f"cannot remove {path}")

    monkeypatch.setattr(os, "unlink", fail_unlink)
    today = dt.datetime(2026, 12, 31, 12, 0, tzinfo=dt.UTC)
    sink = AccessLogSink(log_dir, retention_days=14, clock=lambda: today)
    with capture_logs() as logs:
        await sink.start()
        sink.log_request(_scope(), status=200, duration_ms=1, response_size=1)
        await sink.stop()
    assert any(event["event"] == "access_log_cleanup_failed" for event in logs)
    assert old_file.exists()
    assert (log_dir / "requests-2026-12-31.jsonl").exists()


@pytest.mark.asyncio
async def test_sink_startup_failure_is_nonfatal_and_request_not_raised(
    tmp_path: Path,
) -> None:
    blocked = tmp_path / "blocked"
    blocked.write_text("not a directory", encoding="utf-8")
    sink = AccessLogSink(blocked)
    with capture_logs() as logs:
        await sink.start()
        sink.log_request(_scope(), status=200, duration_ms=1, response_size=1)
        await sink.stop()
    assert any(event["event"] == "access_log_startup_failed" for event in logs)
    assert blocked.is_file()


@pytest.mark.asyncio
async def test_sink_write_failure_bounded_warning_and_nonfatal(
    tmp_path: Path,
) -> None:
    log_dir = tmp_path / "logs"
    sink = AccessLogSink(log_dir, warning_interval_seconds=3600)
    await sink.start()
    log_dir.rmdir()
    log_dir.write_text("now a file", encoding="utf-8")
    queue = sink._queue
    assert queue is not None
    with capture_logs() as logs:
        for index in range(3):
            sink.log_request(
                _scope(path=f"/req{index}"),
                status=200,
                duration_ms=1,
                response_size=1,
            )
        await queue.join()
    await sink.stop()
    write_warnings = [
        event for event in logs if event["event"] == "access_log_write_failed"
    ]
    assert len(write_warnings) == 1


@pytest.mark.asyncio
async def test_sink_queue_full_drops_record_and_warns_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_dir = tmp_path / "logs"
    sink = AccessLogSink(log_dir, queue_maxsize=1, warning_interval_seconds=3600)
    release = threading.Event()
    started = threading.Event()
    original_write = sink._write_record_sync

    def slow_write(record: dict[str, Any]) -> None:
        started.set()
        release.wait(timeout=5)
        original_write(record)

    monkeypatch.setattr(sink, "_write_record_sync", slow_write)
    await sink.start()
    record = _record()
    assert sink.enqueue(record) is True
    await asyncio.to_thread(started.wait, 5)
    assert started.is_set()
    with capture_logs() as logs:
        assert sink.enqueue(record) is True
        assert sink.enqueue(record) is False
        assert sink.enqueue(record) is False
    release.set()
    queue = sink._queue
    assert queue is not None
    await queue.join()
    await sink.stop()
    full_warnings = [
        event for event in logs if event["event"] == "access_log_queue_full"
    ]
    assert len(full_warnings) == 1
    lines = (
        (log_dir / "requests-2026-12-31.jsonl").read_text(encoding="utf-8").splitlines()
    )
    assert len(lines) == 2


@pytest.mark.asyncio
async def test_sink_log_request_never_raises_when_record_build_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def fail_build(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("build failed")

    monkeypatch.setattr(access_log_module, "build_access_record", fail_build)
    sink = AccessLogSink(tmp_path / "logs")
    with capture_logs() as logs:
        sink.log_request(_scope(), status=200, duration_ms=1, response_size=1)
    assert any(event["event"] == "access_log_record_failed" for event in logs)
    assert sink.enqueue(_record()) is False
    await sink.stop()


# ---------------------------------------------------------------------------
# Middleware / lifespan integration
# ---------------------------------------------------------------------------


async def _ok(request: Request) -> Response:
    return PlainTextResponse("hello")


async def _stream(request: Request) -> Response:
    async def chunks() -> AsyncIterator[bytes]:
        yield b"abc"
        yield b"de"

    return StreamingResponse(chunks(), media_type="text/plain")


async def _body_echo(request: Request) -> Response:
    body = await request.body()
    return Response(content=b"response-body-secret:" + body, media_type="text/plain")


async def _error(request: Request) -> Response:
    raise RuntimeError("boom")


def _middleware_app(
    sink: AccessLogSink | None,
    *,
    settings: Settings,
    routes: list[Route] | None = None,
    monkeypatch: pytest.MonkeyPatch | None = None,
) -> Starlette:
    if monkeypatch is not None:
        monkeypatch.setattr(config_module, "settings", settings)

    @asynccontextmanager
    async def lifecycle(app: Starlette) -> AsyncIterator[None]:
        if sink is not None:
            await sink.start()
        try:
            yield
        finally:
            if sink is not None:
                await sink.stop()

    app = Starlette(
        routes=routes
        or [
            Route("/ok", _ok),
            Route("/stream", _stream),
            Route("/echo", _body_echo, methods=["POST"]),
            Route("/error", _error),
        ],
        lifespan=lifecycle,
    )
    app.add_middleware(_RequestLoggingMiddleware, access_log_sink=sink)
    return app


def _read_records(log_dir: Path, date: dt.date) -> list[dict[str, Any]]:
    path = log_dir / f"requests-{date}.jsonl"
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line
    ]


def test_middleware_records_all_requests_streaming_errors_and_no_secrets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log_dir = tmp_path / "logs"
    settings = _settings(
        logging={
            "level": "info",
            "format": "json",
            "access": True,
            "suppress": ["httpx", "httpcore", "httpx2", "httpcore2"],
            "access_log": {"enabled": True, "dir": str(log_dir)},
        }
    )
    today = dt.datetime(2026, 12, 31, 12, 0, tzinfo=dt.UTC)
    sink = AccessLogSink(log_dir, clock=lambda: today)
    app = _middleware_app(sink, settings=settings, monkeypatch=monkeypatch)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get(
            "/ok?u=alice&p=secret&query=radiohead",
            headers={
                "User-Agent": "TestAgent/1.0",
                "Authorization": "Bearer header-token",
                "Cookie": "session=cookie-secret",
                "X-Forwarded-For": "203.0.113.5",
            },
        )
        assert response.status_code == 200
        assert response.text == "hello"
        assert client.get("/stream").content == b"abcde"
        response = client.post(
            "/echo?c=my-client&token=query-secret",
            content=b"request-body-secret",
        )
        assert response.status_code == 200
        assert response.content == b"response-body-secret:request-body-secret"
        assert client.get("/error").status_code == 500
        assert client.get("/unknown-path").status_code == 404

    records = _read_records(log_dir, today.date())
    assert len(records) == 5
    by_path = {record["path"]: record for record in records}
    ok = by_path["/ok"]
    assert ok["status"] == 200
    assert ok["response_size"] == 5
    assert ok["duration_ms"] >= 0
    assert ok["params"]["u"] == "***"
    assert ok["params"]["p"] == "***"
    assert ok["params"]["query"] == "radiohead"
    assert ok["user_agent"] == "TestAgent/1.0"
    assert ok["client"]
    assert by_path["/stream"]["response_size"] == 5
    assert by_path["/echo"]["response_size"] == len(
        b"response-body-secret:request-body-secret"
    )
    assert by_path["/echo"]["params"]["token"] == "***"
    assert by_path["/error"]["status"] == 500
    assert by_path["/unknown-path"]["status"] == 404
    all_output = json.dumps(records)
    for forbidden in (
        "header-token",
        "cookie-secret",
        "query-secret",
        "request-body-secret",
        "response-body-secret",
        "203.0.113.5",
    ):
        assert forbidden not in all_output
    assert "secret" not in json.dumps(by_path["/ok"]["params"])


def test_middleware_stdout_and_file_both_emit_exactly_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log_dir = tmp_path / "logs"
    settings = _settings(
        logging={
            "level": "info",
            "format": "json",
            "access": True,
            "suppress": ["httpx", "httpcore", "httpx2", "httpcore2"],
            "access_log": {"enabled": True, "dir": str(log_dir)},
        }
    )
    today = dt.datetime(2026, 12, 31, 12, 0, tzinfo=dt.UTC)
    sink = AccessLogSink(log_dir, clock=lambda: today)
    app = _middleware_app(sink, settings=settings, monkeypatch=monkeypatch)
    with TestClient(app) as client, capture_logs() as logs:
        assert client.get("/ok").status_code == 200
    access_events = [event for event in logs if event["event"] == "access"]
    assert len(access_events) == 1
    assert access_events[0]["status"] == 200
    records = _read_records(log_dir, today.date())
    assert len(records) == 1
    assert records[0]["path"] == "/ok"
    assert records[0]["status"] == 200


def test_middleware_file_logging_independent_of_stdout_access_false(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log_dir = tmp_path / "logs"
    settings = _settings(
        logging={
            "level": "critical",
            "format": "json",
            "access": False,
            "access_log": {"enabled": True, "dir": str(log_dir)},
        }
    )
    today = dt.datetime(2026, 12, 31, 12, 0, tzinfo=dt.UTC)
    sink = AccessLogSink(log_dir, clock=lambda: today)
    app = _middleware_app(sink, settings=settings, monkeypatch=monkeypatch)
    with TestClient(app) as client, capture_logs() as logs:
        assert client.get("/ok").status_code == 200
    assert not any(event["event"] == "access" for event in logs)
    records = _read_records(log_dir, today.date())
    assert len(records) == 1
    assert records[0]["status"] == 200


def test_middleware_shutdown_503_is_recorded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log_dir = tmp_path / "logs"
    settings = _settings(
        logging={
            "level": "info",
            "format": "json",
            "access": True,
            "access_log": {"enabled": True, "dir": str(log_dir)},
        }
    )
    today = dt.datetime(2026, 12, 31, 12, 0, tzinfo=dt.UTC)
    sink = AccessLogSink(log_dir, clock=lambda: today)
    app = _middleware_app(sink, settings=settings, monkeypatch=monkeypatch)
    monkeypatch.setattr(main_module, "_shutting_down", True)
    with TestClient(app) as client, capture_logs() as logs:
        response = client.get("/ping?u=alice&p=secret")
        assert response.status_code == 503
        assert response.content == b"Service Unavailable"
    records = _read_records(log_dir, today.date())
    assert len(records) == 1
    assert records[0]["status"] == 503
    assert records[0]["response_size"] == len(b"Service Unavailable")
    assert records[0]["params"] == {"u": "***", "p": "***"}
    access_events = [event for event in logs if event["event"] == "access"]
    assert len(access_events) == 1
    assert access_events[0]["status"] == 503


@pytest.mark.asyncio
async def test_middleware_aborted_response_counts_only_sent_chunks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(logging={"access": False, "access_log": {"enabled": True}})
    monkeypatch.setattr(config_module, "settings", settings)
    log_dir = tmp_path / "logs"
    today = dt.datetime(2026, 12, 31, 12, 0, tzinfo=dt.UTC)
    sink = AccessLogSink(log_dir, clock=lambda: today)

    async def aborted_app(scope: Any, receive: Any, send: Any) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/plain")],
            }
        )
        await send({"type": "http.response.body", "body": b"abc", "more_body": True})
        raise RuntimeError("client aborted")

    middleware = _RequestLoggingMiddleware(aborted_app, access_log_sink=sink)
    messages: list[MutableMapping[str, Any]] = []

    async def send(message: MutableMapping[str, Any]) -> None:
        messages.append(message)

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    await sink.start()
    with pytest.raises(RuntimeError, match="client aborted"):
        await middleware(
            _scope(method="GET", path="/aborted", query=b"p=secret"),
            receive,
            send,
        )
    queue = sink._queue
    assert queue is not None
    await queue.join()
    await sink.stop()
    records = _read_records(log_dir, today.date())
    assert len(records) == 1
    assert records[0]["status"] == 200
    assert records[0]["response_size"] == 3
    assert records[0]["params"] == {"p": "***"}


def test_middleware_does_no_blocking_file_io_on_event_loop_thread(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log_dir = tmp_path / "logs"
    settings = _settings(
        logging={
            "access": True,
            "access_log": {"enabled": True, "dir": str(log_dir)},
        }
    )
    today = dt.datetime(2026, 12, 31, 12, 0, tzinfo=dt.UTC)
    sink = AccessLogSink(log_dir, clock=lambda: today)
    io_threads: list[int] = []
    loop_threads: set[int] = set()
    recording = [True]
    original_open = Path.open
    original_mkdir = Path.mkdir
    original_scandir = os.scandir

    def tracked_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        if recording[0]:
            io_threads.append(threading.get_ident())
        return original_open(self, *args, **kwargs)

    def tracked_mkdir(self: Path, *args: Any, **kwargs: Any) -> None:
        if recording[0]:
            io_threads.append(threading.get_ident())
        original_mkdir(self, *args, **kwargs)

    def tracked_scandir(path: Any = ".") -> Any:
        if recording[0]:
            io_threads.append(threading.get_ident())
        return original_scandir(path)

    monkeypatch.setattr(Path, "open", tracked_open)
    monkeypatch.setattr(Path, "mkdir", tracked_mkdir)
    monkeypatch.setattr(os, "scandir", tracked_scandir)

    @asynccontextmanager
    async def lifecycle(app: Starlette) -> AsyncIterator[None]:
        loop_threads.add(threading.get_ident())
        await sink.start()
        try:
            yield
        finally:
            await sink.stop()

    async def thread_route(request: Request) -> Response:
        loop_threads.add(threading.get_ident())
        return PlainTextResponse("ok")

    app = Starlette(routes=[Route("/ok", thread_route)], lifespan=lifecycle)
    app.add_middleware(_RequestLoggingMiddleware, access_log_sink=sink)
    monkeypatch.setattr(config_module, "settings", settings)
    try:
        with TestClient(app) as client:
            assert client.get("/ok").status_code == 200
    finally:
        recording[0] = False
    assert io_threads
    assert loop_threads
    assert all(thread_id not in loop_threads for thread_id in io_threads)
    assert len(_read_records(log_dir, today.date())) == 1


def test_access_log_disabled_creates_no_directory_or_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log_dir = tmp_path / "disabled-logs"
    settings = _settings(
        logging={"access": True, "access_log": {"enabled": False, "dir": str(log_dir)}}
    )
    monkeypatch.setattr(config_module, "settings", settings)
    app = _middleware_app(None, settings=settings, monkeypatch=monkeypatch)
    with TestClient(app) as client:
        assert client.get("/ok").status_code == 200
    assert not log_dir.exists()


def test_create_app_disabled_has_no_sink_and_no_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log_dir = tmp_path / "disabled-app-logs"
    settings = _settings(
        data_dir=str(tmp_path / "data"),
        logging={"access": True, "access_log": {"enabled": False, "dir": str(log_dir)}},
    )
    monkeypatch.setattr(config_module, "settings", settings)
    monkeypatch.setattr(main_module, "_app", None)
    monkeypatch.setattr(main_module, "_provider_registry", None)
    app = main_module.create_app()
    assert app.state.access_log_sink is None
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
    assert not log_dir.exists()


def test_create_app_enabled_records_health_metrics_and_unknown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log_dir = tmp_path / "app-logs"
    settings = _settings(
        data_dir=str(tmp_path / "data"),
        logging={
            "access": False,
            "access_log": {"enabled": True, "dir": str(log_dir), "retention_days": 14},
        },
        observability={"metrics_enabled": True},
    )
    monkeypatch.setattr(config_module, "settings", settings)
    monkeypatch.setattr(main_module, "_app", None)
    monkeypatch.setattr(main_module, "_provider_registry", None)
    today = dt.datetime(2026, 12, 31, 12, 0, tzinfo=dt.UTC)
    monkeypatch.setattr(access_log_module, "utc_now", lambda: today)
    app = main_module.create_app()
    assert isinstance(app.state.access_log_sink, AccessLogSink)
    with TestClient(app) as client:
        health = client.get("/health?p=secret")
        assert health.status_code == 200
        assert client.get("/metrics").status_code == 200
        assert client.get("/does-not-exist").status_code == 404
    records = _read_records(log_dir, today.date())
    assert len(records) == 3
    by_path = {record["path"]: record for record in records}
    assert by_path["/health"]["status"] == 200
    assert by_path["/health"]["response_size"] == len(health.content)
    assert by_path["/health"]["params"] == {"p": "***"}
    assert by_path["/metrics"]["status"] == 200
    assert by_path["/does-not-exist"]["status"] == 404
    assert "secret" not in json.dumps(by_path["/health"]["params"])


def test_lifespan_shutdown_stops_sink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_dir = tmp_path / "logs"
    settings = _settings(
        logging={"access": False, "access_log": {"enabled": True, "dir": str(log_dir)}},
        storage={"backend": "sqlite", "sqlite_path": ":memory:"},
    )
    monkeypatch.setattr(config_module, "settings", settings)
    monkeypatch.setattr(main_module, "_app", None)
    monkeypatch.setattr(main_module, "_provider_registry", None)
    today = dt.datetime(2026, 12, 31, 12, 0, tzinfo=dt.UTC)
    monkeypatch.setattr(access_log_module, "utc_now", lambda: today)
    app = main_module.create_app()
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
    assert len(_read_records(log_dir, today.date())) == 1


def test_existing_logging_behavior_unchanged_without_access_log() -> None:
    config = LoggingConfig()
    expected = {
        "level": "info",
        "format": "console",
        "access": True,
        "upstream_interval": 60,
    }
    assert {key: getattr(config, key) for key in expected} == expected
    settings = _settings()
    assert settings.logging.access is True
    assert settings.logging.level == "info"
    assert settings.logging.format == "json"
