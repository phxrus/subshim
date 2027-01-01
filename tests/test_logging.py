"""Tests for logging configuration: precedence, formats, suppression, redaction."""

from __future__ import annotations

import importlib.metadata
import json
import logging
import re
import shutil
import subprocess
import sys
from collections.abc import AsyncIterator, Generator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
import structlog
from fastapi.testclient import TestClient
from pydantic import ValidationError

import subshim.api.main as main_module
from subshim.api.main import _provider_version
from subshim.api.routers import relay as relay_module
from subshim.core import config as config_module
from subshim.core.config import (
    ClientConfig,
    LoggingConfig,
    Settings,
    UpstreamConfig,
    load_config,
)
from subshim.core.enricher_registry import (
    EnricherCandidate,
    EnricherCandidateStatus,
)
from subshim.core.models import StreamHandle
from subshim.core.provider import MusicProvider, ProviderRegistry
from subshim.core.provider_registry import (
    ProviderCandidate,
    ProviderCandidateStatus,
)
from subshim.core.storage import TrackIndex, TrackMapping
from subshim.logging_setup import (
    MAX_LOGGED_VALUE_CHARS,
    _colorize,
    _ConsoleRenderer,
    _LevelFilter,
    configure_logging,
    redact_text,
    sanitize_url,
    short_level,
)
from subshim.providers.subsonic.api import SubsonicAPI
from subshim.services.enrichment_service import _dist_version
from subshim.services.library import LibraryService
from subshim.services.stream import StreamService


@pytest.fixture(autouse=True)
def _restore_settings() -> Generator[None, None, None]:
    old_settings = config_module.settings
    yield
    config_module.settings = old_settings


def _json_events(output: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in output.splitlines() if line.startswith("{")]


_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")


def _plain(text: str) -> str:
    return _ANSI_RE.sub("", text)


def _write_config(tmp_path: Path, logging_yaml: str = "") -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(
        "upstreams:\n"
        "  - name: local\n"
        "    type: local\n"
        "    url: /music\n"
        "clients:\n"
        "  - username: testuser\n"
        "    password: testpass\n" + logging_yaml,
        encoding="utf-8",
    )
    return path


def test_env_nested_overrides_yaml_values(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Nested env vars override the matching fields from config.yaml."""
    monkeypatch.setenv("SUBSHIM_LOGGING__LEVEL", "debug")
    monkeypatch.setenv("SUBSHIM_LYRICS__TIMEOUT_SECONDS", "1.5")
    path = _write_config(
        tmp_path,
        "logging:\n  level: info\n  format: console\nlyrics:\n  timeout_seconds: 9.0\n",
    )

    settings = load_config(path)

    assert settings.logging.level == "debug"
    assert settings.logging.format == "console"
    assert settings.lyrics.timeout_seconds == 1.5


def test_env_debug_level_produces_debug_logs(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """SUBSHIM_LOGGING__LEVEL=debug wins over a baked config.yaml info level."""
    monkeypatch.setenv("SUBSHIM_LOGGING__LEVEL", "debug")
    path = _write_config(tmp_path, "logging:\n  level: info\n  format: json\n")

    settings = load_config(path)
    configure_logging(settings.logging)
    structlog.get_logger("subshim.tests").debug("debug_visible", provider="p")

    output = capsys.readouterr().out
    assert "\x1b[" not in output
    events = _json_events(output)
    assert any(
        event["event"] == "debug_visible" and event["level"] == "debug"
        for event in events
    )


def test_info_level_hides_debug_events(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(LoggingConfig(level="info", suppress=[]))
    logger = structlog.get_logger("subshim.tests")

    logger.debug("hidden_event")
    logger.info("visible_event")

    output = capsys.readouterr().out
    assert "hidden_event" not in output
    assert "visible_event" in output


def test_info_level_hides_large_debug_payload(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(LoggingConfig(level="info", format="json", suppress=[]))
    structlog.get_logger("subshim.tests").debug("hidden_payload", payload="x" * 5000)

    output = capsys.readouterr().out
    assert "hidden_payload" not in output
    assert "x" * 100 not in output


@pytest.mark.parametrize("log_format", ["console", "json"])
def test_large_debug_payload_is_truncated_with_original_length(
    log_format: str, capsys: pytest.CaptureFixture[str]
) -> None:
    configure_logging(LoggingConfig(level="debug", format=log_format, suppress=[]))
    nested = {"raw": "y" * 5000}
    structlog.get_logger("subshim.tests").debug(
        "provider_payload", payload="x" * 5000, nested=nested
    )

    output = capsys.readouterr().out
    assert "...[truncated, original length 5000 chars]" in output
    assert len(output) < 5000
    if log_format == "json":
        event = next(
            item for item in _json_events(output) if item["event"] == "provider_payload"
        )
        assert len(event["payload"]) == MAX_LOGGED_VALUE_CHARS
        assert event["payload"].startswith("x" * 100)
        assert isinstance(event["nested"], str)
        assert len(event["nested"]) == MAX_LOGGED_VALUE_CHARS
        nested_length = len(json.dumps(nested))
        assert (
            f"...[truncated, original length {nested_length} chars]" in event["nested"]
        )


def test_small_debug_payload_is_unchanged(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(LoggingConfig(level="debug", format="json", suppress=[]))
    structlog.get_logger("subshim.tests").debug(
        "provider_small",
        payload='{"status": "ok"}',
        nested={"items": [1, 2]},
    )

    event = next(
        item
        for item in _json_events(capsys.readouterr().out)
        if item["event"] == "provider_small"
    )
    assert event["payload"] == '{"status": "ok"}'
    assert event["nested"] == {"items": [1, 2]}
    assert "truncated" not in json.dumps(event)


def test_oversized_payload_is_redacted_before_truncation(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(LoggingConfig(level="debug", format="json", suppress=[]))
    payload = "password=hunter2&blob=" + "x" * 5000
    structlog.get_logger("subshim.tests").debug("redacted_payload", payload=payload)

    event = next(
        item
        for item in _json_events(capsys.readouterr().out)
        if item["event"] == "redacted_payload"
    )
    assert "hunter2" not in event["payload"]
    assert event["payload"].startswith("password=***&blob=")
    assert len(event["payload"]) == MAX_LOGGED_VALUE_CHARS
    original_length = len(redact_text(payload))
    assert (
        f"...[truncated, original length {original_length} chars]" in event["payload"]
    )


def test_json_format_includes_required_fields_and_extra_fields(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(
        LoggingConfig(
            level="debug",
            format="json",
            extra_fields={"service": "subshim", "env": "test"},
            suppress=[],
        )
    )
    structlog.get_logger("subshim.tests").debug(
        "hello_event", provider="p", duration_ms=12
    )
    logging.getLogger("subshim.stdlib").info("stdlib_event")

    events = _json_events(capsys.readouterr().out)
    structured = next(event for event in events if event["event"] == "hello_event")
    assert structured["level"] == "debug"
    assert structured["logger"] == "subshim.tests"
    assert structured["provider"] == "p"
    assert structured["duration_ms"] == 12
    assert structured["service"] == "subshim"
    assert structured["env"] == "test"
    assert "timestamp" in structured

    stdlib_event = next(event for event in events if event["event"] == "stdlib_event")
    assert stdlib_event["level"] == "info"
    assert stdlib_event["logger"] == "subshim.stdlib"
    assert stdlib_event["service"] == "subshim"
    assert "timestamp" in stdlib_event


def test_console_format_is_plain_text(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    configure_logging(
        LoggingConfig(
            level="info",
            format="console",
            extra_fields={"service": "subshim"},
            suppress=[],
        )
    )
    structlog.get_logger("subshim.tests").info("console_event", provider="p")

    output = capsys.readouterr().out
    line = next(line for line in output.splitlines() if "console_event" in line)
    assert not line.lstrip().startswith("{")
    assert "service=subshim" not in line  # console has no service=subshim (JSON only)
    assert "\x1b[" in output  # owner decision: colors always on without NO_COLOR


def test_suppress_drops_listed_loggers_and_children(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(
        LoggingConfig(
            level="debug",
            format="json",
            extra_fields={"service": "subshim"},
            suppress=["httpx", "httpcore"],
        )
    )
    structlog.get_logger("subshim.tests").debug("kept_event")
    logging.getLogger("httpx").warning("httpx_event")
    logging.getLogger("httpx.client").warning("httpx_child_event")
    logging.getLogger("httpcore").debug("httpcore_event")

    output = capsys.readouterr().out
    assert "kept_event" in output
    assert "httpx_event" not in output
    assert "httpx_child_event" not in output
    assert "httpcore_event" not in output

    # Reconfiguring replaces our handler, so a removed name is emitted again.
    configure_logging(LoggingConfig(level="debug", format="json", suppress=[]))
    logging.getLogger("httpx").warning("httpx_now_visible")
    assert "httpx_now_visible" in capsys.readouterr().out


def test_redaction_scrubs_secrets_in_structlog_and_stdlib(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(LoggingConfig(level="debug", format="json", suppress=[]))
    secrets = [
        "pw-secret",
        "tok-secret",
        "salt-secret",
        "user-secret",
        "bearer-secret",
        "dXNlcjpwYXNz",
        "nested-secret",
        "alpha-secret",
        "beta-secret",
    ]
    structlog.get_logger("subshim.tests").debug(
        "auth_probe",
        password="pw-secret",
        token="tok-secret",
        authorization="Bearer bearer-secret",
        headers={
            "Authorization": "Bearer nested-secret",
            "X-Note": ["password=alpha-secret"],
        },
        pair=("token=beta-secret",),
        url=(
            "https://up.example/rest/ping"
            "?u=user-secret&p=pw-secret&t=tok-secret&s=salt-secret"
        ),
        error="Authorization: Basic dXNlcjpwYXNz",
    )
    logging.getLogger("subshim.stdlib").warning(
        "GET /rest/ping?u=user-secret&p=pw-secret&t=tok-secret&s=salt-secret"
    )

    output = capsys.readouterr().out
    for secret in secrets:
        assert secret not in output
    events = _json_events(output)
    probe = next(event for event in events if event["event"] == "auth_probe")
    assert probe["password"] == "***"
    assert probe["token"] == "***"
    assert "p=***" in probe["url"]


def test_configured_secrets_are_redacted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(
        upstreams=[
            UpstreamConfig(
                name="up",
                type="subsonic",
                url="https://up.example",
                username="up-user-value",
                password="up-pass-value",
                token="up-token-value",
                extra={"api_key": "extra-secret-value", "quality": "320"},
            )
        ],
        clients=[
            ClientConfig(username="client-user-value", password="client-pass-value")
        ],
        _env_file=None,  # type: ignore[call-arg]
    )
    monkeypatch.setattr(config_module, "settings", settings)

    text = (
        "up-user-value up-pass-value up-token-value "
        "client-user-value client-pass-value "
        "Authorization: Basic dXNlcjpwYXNz "
        "https://user:pass@up.example/rest/ping?u=up-user-value&p=up-pass-value"
    )
    redacted = redact_text(text)

    for secret in (
        "up-user-value",
        "up-pass-value",
        "up-token-value",
        "extra-secret-value",
        "client-user-value",
        "client-pass-value",
        "dXNlcjpwYXNz",
        "user:pass@",
    ):
        assert secret not in redacted


def _user_secret_settings() -> Settings:
    return Settings(
        upstreams=[
            UpstreamConfig(
                name="up",
                type="subsonic",
                url="https://up.example",
                username="user",
                password="user_secret",
            )
        ],
        clients=[ClientConfig(username="user", password="pass")],
        _env_file=None,  # type: ignore[call-arg]
    )


def test_configured_secrets_preserve_json_and_query_field_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config_module, "settings", _user_secret_settings())

    payload = json.dumps(
        {
            "available_for_premium_users": True,
            "user_info": {
                "available_for_premium_users": True,
                "u": "user",
                "p": "pass",
            },
        }
    )
    assert json.loads(redact_text(payload)) == {
        "available_for_premium_users": True,
        "user_info": {
            "available_for_premium_users": True,
            "u": "***",
            "p": "***",
        },
    }
    assert json.loads(redact_text('{"user_secret": "user_secret"}')) == {
        "user_secret": "***"
    }

    query = (
        "/rest/search3?available_for_premium_users=true&user_info=ok&user-id=1"
        "&u=user&p=pass&t=tok&s=salt&password=pass&token=pass"
    )
    assert redact_text(query) == (
        "/rest/search3?available_for_premium_users=true&user_info=ok&user-id=1"
        "&u=***&p=***&t=***&s=***&password=***&token=***"
    )
    assert redact_text("connected as user with pass") == "connected as *** with ***"
    assert redact_text('login failed for "user": bad') == 'login failed for "***": bad'
    assert (
        redact_text('trace back "user_secret": invalid') == 'trace back "***": invalid'
    )
    assert redact_text("note prefix_user_secret_suffix") == (
        "note prefix_user_secret_suffix"
    )
    assert redact_text("token scope x_user_secret") == "token scope x_user_secret"
    assert redact_text("note prefix:user_secret:suffix") == "note prefix:***:suffix"
    assert redact_text("token scope (user_secret)") == "token scope (***)"


def test_configured_secrets_preserve_client_user_field_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "user")
    monkeypatch.setenv("SUBSHIM_CLIENT_PASS", "real-client-pass")
    settings = Settings(
        upstreams=[
            UpstreamConfig(
                name="up",
                type="subsonic",
                url="https://up.example",
                username="user",
                password="real_password",
                token="real-token",
                extra={"api_key": "real-api-key"},
            )
        ],
        _env_file=None,  # type: ignore[call-arg]
    )
    monkeypatch.setattr(config_module, "settings", settings)

    message = (
        "hosted_user=False made_for_user=None user_info=ok x_user=1 "
        "user_account=acct available_for_premium_users=true x-user=1 "
        "user.name=name prefix_user_suffix "
        "login user: real_password, token real-token, key real-api-key "
        "client real-client-pass."
    )
    redacted = redact_text(message)
    for preserved in (
        "hosted_user=False",
        "made_for_user=None",
        "user_info=ok",
        "x_user=1",
        "user_account=acct",
        "available_for_premium_users=true",
        "x-user=1",
        "user.name=name",
        "prefix_user_suffix",
    ):
        assert preserved in redacted
    assert "hosted_***" not in redacted
    for secret in ("real_password", "real-token", "real-api-key", "real-client-pass"):
        assert secret not in redacted
    assert "login ***: ***, token ***, key *** client ***." in redacted
    assert redact_text("connected as user, user. and 'user'") == (
        "connected as ***, ***. and '***'"
    )


def test_configured_secrets_preserve_structlog_field_names(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(config_module, "settings", _user_secret_settings())
    configure_logging(LoggingConfig(level="debug", format="json", suppress=[]))

    structlog.get_logger("subshim.tests").info(
        "masking_probe",
        available_for_premium_users=True,
        user_info={
            "available_for_premium_users": True,
            "u": "user",
            "password": "pass",
        },
        url="/rest/search3?available_for_premium_users=true&u=user&p=pass",
    )

    events = _json_events(capsys.readouterr().out)
    event = next(item for item in events if item["event"] == "masking_probe")
    assert event["available_for_premium_users"] is True
    assert event["user_info"] == {
        "available_for_premium_users": True,
        "u": "***",
        "password": "***",
    }
    assert event["url"] == (
        "/rest/search3?available_for_premium_users=true&u=***&p=***"
    )


def test_redact_text_without_loaded_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config_module, "settings", None)
    assert redact_text("GET /rest/ping?u=user&p=pass") == ("GET /rest/ping?u=***&p=***")


def test_sanitize_url_removes_credential_parameters() -> None:
    assert (
        sanitize_url("https://up.example/rest/stream?u=user&p=pass&t=token&s=salt&id=7")
        == "https://up.example/rest/stream?u=***&p=***&t=***&s=***&id=7"
    )


def test_default_logging_format_is_console() -> None:
    """Owner decision: LOG_FORMAT=console is the default, not json."""
    cfg = LoggingConfig()
    assert cfg.format == "console"
    assert cfg.level == "info"


def test_short_log_env_aliases(monkeypatch: pytest.MonkeyPatch) -> None:
    """LOG_LEVEL/LOG_FORMAT/LOG_ACCESS/LOG_LEVEL_<COMPONENT> are honored as
    aliases for the SUBSHIM_LOGGING__* variables (spec acceptance)."""
    monkeypatch.delenv("SUBSHIM_LOGGING__LEVEL", raising=False)
    monkeypatch.delenv("SUBSHIM_LOGGING__FORMAT", raising=False)
    monkeypatch.delenv("SUBSHIM_LOGGING__ACCESS", raising=False)
    monkeypatch.delenv("SUBSHIM_LOGGING__COMPONENT_LEVELS", raising=False)
    monkeypatch.setenv("LOG_LEVEL", "debug")
    monkeypatch.setenv("LOG_FORMAT", "json")
    monkeypatch.setenv("LOG_ACCESS", "0")
    monkeypatch.setenv("LOG_LEVEL_RELAY", "error")

    cfg = LoggingConfig()
    assert cfg.level == "debug"
    assert cfg.format == "json"
    assert cfg.access is False
    assert cfg.component_levels == {"relay": "error"}


def test_short_log_env_aliases_yield_to_explicit_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """SUBSHIM_LOGGING__* wins over the short LOG_* aliases when both are set."""
    monkeypatch.setenv("SUBSHIM_LOGGING__LEVEL", "error")
    monkeypatch.setenv("LOG_LEVEL", "debug")
    monkeypatch.setenv("SUBSHIM_LOGGING__FORMAT", "json")
    monkeypatch.setenv("LOG_FORMAT", "console")
    path = _write_config(tmp_path, "logging:\n  level: info\n  format: console\n")

    settings = load_config(path)

    assert settings.logging.level == "error"
    assert settings.logging.format == "json"


def test_short_log_env_aliases_override_yaml(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """LOG_* beats the config file (env precedence), like SUBSHIM_LOGGING__*."""
    monkeypatch.delenv("SUBSHIM_LOGGING__LEVEL", raising=False)
    monkeypatch.delenv("SUBSHIM_LOGGING__FORMAT", raising=False)
    monkeypatch.setenv("LOG_LEVEL", "debug")
    path = _write_config(tmp_path, "logging:\n  level: info\n  format: json\n")

    settings = load_config(path)

    assert settings.logging.level == "debug"
    # format comes from YAML (no LOG_FORMAT set): json stays
    assert settings.logging.format == "json"


@pytest.mark.parametrize(
    "level",
    ["trace", "warn", "TRACE", "Trace"],
)
def test_logging_level_rejects_non_five_levels(level: str) -> None:
    """Exactly five levels (R2/owner): trace/warn aliases are rejected."""
    with pytest.raises(ValidationError, match="logging.level"):
        LoggingConfig.model_validate({"level": level})
    with pytest.raises(ValidationError, match="component_levels"):
        LoggingConfig.model_validate({"component_levels": {"relay": level}})


def test_console_url_truncated_to_scheme_host_path() -> None:
    """R3: console URL values keep scheme://host[:port]/path, the query is
    never logged, userinfo is masked. JSON keeps the masked full URL."""
    renderer = _ConsoleRenderer(colors=False)
    event = {
        "timestamp": "2026-12-23 09:37:46.312",
        "level": "info",
        "logger": "subshim.relay",
        "event": "upstream request failed",
        "url": "https://alice:secret@navidrome:4533/rest/getPlayQueue.view"
        "?v=1.16.1&c=psysonic&f=json&u=alice&p=secret&id=7",
        "provider": "main",
    }
    line = renderer("logger", "debug", event)
    assert "url=https://navidrome:4533/rest/getPlayQueue.view" in line
    assert "secret" not in line
    assert "v=1.16.1" not in line
    # bare path (no scheme) falls back to masked text
    bare = {
        "timestamp": "t",
        "level": "info",
        "logger": "subshim.x",
        "event": "e",
        "url": "/rest/stream?u=user&p=pass",
    }
    bare_line = renderer("logger", "debug", bare)
    assert 'url="/rest/stream?u=***&p=***"' in bare_line


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"level": "loud"}, "logging.level"),
        ({"format": "xml"}, "logging.format"),
    ],
)
def test_logging_config_rejects_invalid_values(
    kwargs: dict[str, str], match: str
) -> None:
    with pytest.raises(ValidationError, match=match):
        LoggingConfig.model_validate(kwargs)


def test_logging_config_rejects_invalid_component_level() -> None:
    with pytest.raises(ValidationError, match="component_levels"):
        LoggingConfig.model_validate({"component_levels": {"relay": "loud"}})


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"upstream_interval": -1}, "upstream_interval"),
        ({"upstream_interval": -100}, "upstream_interval"),
    ],
)
def test_logging_config_rejects_negative_upstream_interval(
    kwargs: dict[str, int], match: str
) -> None:
    with pytest.raises(ValidationError, match=match):
        LoggingConfig.model_validate(kwargs)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"upstream_interval": 0},
        {"upstream_interval": 60},
        {"upstream_interval": 3600},
    ],
)
def test_logging_config_accepts_valid_upstream_interval(kwargs: dict[str, int]) -> None:
    cfg = LoggingConfig.model_validate(kwargs)
    assert cfg.upstream_interval == kwargs["upstream_interval"]


def test_upstream_interval_default_is_60() -> None:
    assert LoggingConfig().upstream_interval == 60


def test_upstream_interval_env_override(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SUBSHIM_LOGGING__UPSTREAM_INTERVAL", "120")
    path = _write_config(tmp_path, "logging:\n  level: info\n  format: json\n")
    settings = load_config(path)
    assert settings.logging.upstream_interval == 120


def _console_line(output: str, needle: str) -> str:
    return next(line for line in output.splitlines() if needle in line)


def test_console_format_renders_r3_line(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    configure_logging(
        LoggingConfig(
            level="debug",
            format="console",
            extra_fields={"service": "subshim", "env": "test"},
            suppress=[],
        )
    )
    structlog.get_logger("subshim.relay").info(
        "upstream request failed",
        method="GET",
        path="/rest/getPlayQueue.view",
        duration_ms=7.7,
        error="Name or service not known",
        provider="main",
    )

    output = capsys.readouterr().out
    line = _console_line(output, "upstream request failed")

    assert not line.lstrip().startswith("{")
    assert "\x1b[32mINFO\x1b[0m relay upstream request failed" in line
    assert "service=subshim" not in line  # console has no service=subshim (JSON only)
    assert "env=test" in line
    assert "dur=7.7ms" in line
    assert "method=GET" in line
    assert 'error="Name or service not known"' in line
    assert "path=/rest/getPlayQueue.view" in line
    assert "provider=main" in line
    # fields are sorted by name
    fields_tail = line[line.index("dur=") :]
    assert (
        fields_tail.index("dur=")
        < fields_tail.index("env=")
        < fields_tail.index("error=")
    )
    assert fields_tail.index("error=") < fields_tail.index("method=")
    # Owner decision: ANSI colors are ALWAYS on, even when stdout is not a
    # TTY (docker logs/Portainer); only NO_COLOR disables them.
    assert "\x1b[" in output


def test_console_renders_r5_upstream_state_lines(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    configure_logging(LoggingConfig(level="debug", format="console", suppress=[]))
    log = structlog.get_logger("subshim.api.routers.relay")

    log.warning(
        "upstream unreachable",
        provider="main",
        host="navidrome:4533",
        state_event="upstream_unreachable",
        suppressing_repeats=1,
        suppressed_repeats=0,
        duration_ms=12.0,
    )
    log.warning(
        "upstream still down",
        provider="main",
        host="navidrome:4533",
        state_event="upstream_still_down",
        suppressed_repeats=2,
        failed=3,
        down_s=120.0,
        duration_ms=8.5,
    )
    log.info(
        "upstream recovered",
        provider="main",
        host="navidrome:4533",
        state_event="upstream_recovered",
        suppressed_repeats=18,
        failed=19,
        down_s=45.0,
        duration_ms=3.5,
    )

    lines = [line for line in capsys.readouterr().out.splitlines() if line]
    first, still, recovered = lines[-3:]
    # First failure: suppressing_repeats=1 flag, no failed/failures counter.
    assert "upstream unreachable" in first
    assert "provider=main" in first and "host=navidrome:4533" in first
    assert "suppressing_repeats=1" in first
    assert "failed=" not in first and "failures=" not in first
    assert "suppressed_repeats" not in first
    # Still down: after=<elapsed>s, failed=<suppressed>, failures=<total>.
    assert "upstream still down" in still
    assert "after=120s" in still
    assert "failed=2" in still and "failures=3" in still
    # Recovery: after=<downtime>s, failed=<suppressed>, failures=<total>.
    assert "upstream recovered" in recovered
    assert "after=45s" in recovered
    assert "failed=18" in recovered and "failures=19" in recovered
    assert "suppressed_repeats" not in recovered


def test_console_level_names_are_four_char_padded(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(LoggingConfig(level="debug", format="console", suppress=[]))
    relay = logging.getLogger("subshim.relay")

    relay.debug("d", extra={"c": "x"})
    relay.info("i", extra={"c": "x"})
    relay.warning("w", extra={"c": "x"})
    relay.error("e", extra={"c": "x"})
    relay.critical("c", extra={"c": "x"})

    output = _plain(capsys.readouterr().out)
    levels = set()
    for line in output.splitlines():
        parts = line.split()
        if len(parts) > 2 and parts[2] in (
            "DBG",
            "INFO",
            "WARN",
            "ERR",
            "CRIT",
        ):
            levels.add(parts[2])
    assert levels == {"DBG", "INFO", "WARN", "ERR", "CRIT"}
    # each level token is exactly 4 chars before the component
    for token in ("DBG", "INFO", "WARN", "ERR", "CRIT"):
        assert any(line.split()[2] == token for line in output.splitlines())


def test_component_level_override(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(
        LoggingConfig(
            level="info",
            format="console",
            component_levels={"relay": "debug"},
            suppress=[],
        )
    )
    relay = structlog.get_logger("subshim.relay")
    deps = structlog.get_logger("subshim.deps")

    relay.debug("relay_debug_visible")
    deps.debug("deps_debug_hidden")
    relay.info("relay_info_visible")

    output = capsys.readouterr().out
    assert "relay_debug_visible" in output
    assert "deps_debug_hidden" not in output
    assert "relay_info_visible" in output


def test_console_keeps_colors_when_stdout_not_tty(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Owner decision: console ANSI colors are on even without a TTY; only
    NO_COLOR turns them off."""
    monkeypatch.delenv("NO_COLOR", raising=False)
    configure_logging(LoggingConfig(level="debug", format="console", suppress=[]))
    structlog.get_logger("subshim.tests").info("console_event", provider="p")
    output = capsys.readouterr().out
    line = _console_line(output, "console_event")
    assert not line.lstrip().startswith("{")
    assert "provider=p" in line
    assert "\x1b[32mINFO\x1b[0m" in line
    assert line.count("\x1b[") == 2
    assert "\x1b[" not in line.split("\x1b[0m", 1)[1]

    structlog.get_logger("subshim.tests").error("error_event", provider="p")
    output = capsys.readouterr().out
    error_line = _console_line(output, "error_event")
    assert "\x1b[31mERR \x1b[0m" in error_line
    assert "\x1b[" not in error_line.split("\x1b[0m", 1)[1]

    # Empty NO_COLOR keeps colors on (only non-empty NO_COLOR disables them).
    monkeypatch.setenv("NO_COLOR", "")
    configure_logging(LoggingConfig(level="debug", format="console", suppress=[]))
    structlog.get_logger("subshim.tests").info("empty_no_color_event", provider="p")
    output = capsys.readouterr().out
    empty_no_color_line = _console_line(output, "empty_no_color_event")
    assert "\x1b[32mINFO\x1b[0m" in empty_no_color_line

    monkeypatch.setenv("NO_COLOR", "1")
    configure_logging(LoggingConfig(level="debug", format="console", suppress=[]))
    structlog.get_logger("subshim.tests").info("no_color_event", provider="p")
    output = capsys.readouterr().out
    assert "\x1b[" not in output
    assert "no_color_event" in output


def test_console_colorizes_only_level_label_for_all_five_levels(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    configure_logging(LoggingConfig(level="debug", format="console", suppress=[]))
    relay = logging.getLogger("subshim.relay")
    cases = [
        (relay.debug, "DBG ", "36"),
        (relay.info, "INFO", "32"),
        (relay.warning, "WARN", "33"),
        (relay.error, "ERR ", "31"),
        (relay.critical, "CRIT", "1;31"),
    ]
    for log_fn, _label, _code in cases:
        log_fn("msg", extra={"k": 1})

    lines = [line for line in capsys.readouterr().out.splitlines() if "msg" in line]
    assert len(lines) == 5
    for line, (_, label, code) in zip(lines, cases, strict=True):
        colored = f"\x1b[{code}m{label}\x1b[0m"
        assert colored in line
        assert line.count("\x1b[") == 2  # one SGR open + one reset
        before, after = line.split(colored, 1)
        assert "\x1b[" not in before
        assert "\x1b[" not in after
        assert after.startswith(" relay msg")
        assert "k=1" in after
    # Unknown level names are left uncolored.
    assert _colorize("bogus", "BOGU") == "BOGU"


def _test_settings(**overrides: Any) -> Settings:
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
            "level": "debug",
            "format": "json",
            "extra_fields": {"service": "subshim"},
            "suppress": ["httpx", "httpcore", "httpx2", "httpcore2"],
        },
    }
    data.update(overrides)
    return Settings.model_validate(data)


def test_stdlib_extra_fields_become_structured_event_fields(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(LoggingConfig(level="debug", format="json", suppress=[]))
    logging.getLogger("subshim.providers.subsonic.api").debug(
        "upstream_http",
        extra={
            "method": "GET",
            "url": "https://up.example/rest/stream?u=user&p=pass",
            "status": 206,
            "duration_ms": 12.5,
            "bytes": 64,
        },
    )

    events = _json_events(capsys.readouterr().out)
    event = next(item for item in events if item["event"] == "upstream_http")
    assert event["method"] == "GET"
    assert event["status"] == 206
    assert event["bytes"] == 64
    assert "u=***" in event["url"]
    assert "p=***" in event["url"]


def test_authenticated_request_debug_log_has_no_secrets(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(config_module, "settings", _test_settings())
    monkeypatch.setattr(main_module, "_provider_registry", None)
    token = "6336d0f9c696716ed36bd107a6a3c6a4"  # md5("testpass"+"s4lt-unique")
    client = TestClient(main_module.create_app())

    ok_password = client.get(
        "/rest/getMusicFolders", params={"u": "testuser", "p": "testpass"}
    )
    ok_token = client.get(
        "/rest/getMusicFolders",
        params={"u": "testuser", "t": token, "s": "s4lt-unique"},
    )
    failed = client.get(
        "/rest/getMusicFolders",
        params={"u": "testuser", "p": "wrong-pass-value"},
    )

    assert ok_password.status_code == 200
    assert ok_token.status_code == 200
    assert failed.status_code == 200
    assert failed.json()["subsonic-response"]["status"] == "failed"

    output = capsys.readouterr().out
    for secret in (
        "testpass",
        token,
        "s4lt-unique",
        "wrong-pass-value",
        "Authorization",
    ):
        assert secret not in output
    # Query params are masked: keys appear with *** values, never raw secrets.
    assert "u=***" in output
    assert "p=***" in output
    assert "t=***" in output
    requests = [event for event in _json_events(output) if event["event"] == "access"]
    assert [event["status"] for event in requests] == [200, 200, 200]
    assert all(event["method"] == "GET" for event in requests)
    assert all("rest/getMusicFolders" in event["path"] for event in requests)
    assert all("dur" in event for event in requests)
    # Secrets are masked: query keys kept with *** values, raw secrets absent.
    assert all("***" in event["path"] for event in requests)


async def test_subsonic_api_upstream_http_debug_logs_and_redacts(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(LoggingConfig(level="debug", format="json", suppress=[]))

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"subsonic-response": {"status": "ok", "ping": "ok"}},
            request=request,
        )

    api = SubsonicAPI(
        "https://up.example", username="user-secret", password="pass-secret"
    )
    api._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url=api.base_url
    )
    try:
        await api._request("ping")
    finally:
        await api.close()

    output = capsys.readouterr().out
    events = [
        event for event in _json_events(output) if event["event"] == "upstream_http"
    ]
    assert events
    event = events[-1]
    assert event["method"] == "GET"
    assert event["status"] == 200
    assert event["bytes"] > 0
    assert "duration_ms" in event
    assert "/rest/ping" in event["url"]
    assert "user-secret" not in output
    assert "pass-secret" not in output


async def test_subsonic_api_upstream_http_error_logs_status_none(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(LoggingConfig(level="debug", format="json", suppress=[]))

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down p=top-secret", request=request)

    api = SubsonicAPI("https://up.example", username="user", password="pass")
    api._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url=api.base_url
    )
    try:
        with pytest.raises(httpx.ConnectError):
            await api._request("ping")
    finally:
        await api.close()

    output = capsys.readouterr().out
    events = [
        event for event in _json_events(output) if event["event"] == "upstream_http"
    ]
    assert events
    event = events[-1]
    assert event["status"] is None
    assert event["error_type"] == "ConnectError"
    assert event["bytes"] == 0
    assert "top-secret" not in output


async def test_metadata_cache_and_provider_resolution_debug_logs(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(LoggingConfig(level="debug", format="json", suppress=[]))
    provider = MagicMock(spec=MusicProvider)
    provider.id = "mock"
    provider.get_track = AsyncMock(return_value=None)
    registry = ProviderRegistry()
    registry.register(provider)
    mapping = TrackMapping(
        provider="mock",
        external_id="1",
        local_path="Artist/Track.mp3",
        title="T",
        artist="A",
    )
    storage = MagicMock()
    storage.get = AsyncMock(side_effect=[None, mapping, None])
    service = LibraryService(registry, storage)

    assert await service.get_track("mock:1") is None
    track = await service.get_track("mock:1")
    assert track is not None and track.id == "mock:1"
    assert await service.get_track("2") is None
    stream_service = StreamService(registry, storage)
    assert stream_service._resolve_provider("bare")[0] is provider

    events = _json_events(capsys.readouterr().out)
    assert any(
        event["event"] == "cache_miss" and event["cache"] == "metadata"
        for event in events
    )
    assert any(
        event["event"] == "cache_hit" and event["cache"] == "metadata"
        for event in events
    )
    resolved = [event for event in events if event["event"] == "provider_resolved"]
    assert [event["default"] for event in resolved] == [
        False,
        False,
        True,
        True,
    ]


def test_relay_upstream_http_debug_log_redacts_credentials(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(config_module, "settings", _test_settings())
    upstream = UpstreamConfig(
        name="up",
        type="subsonic",
        url="http://up.example:4533",
        username="up-user-secret",
        password="up-pass-secret",
    )
    monkeypatch.setattr(relay_module, "_select_upstream", lambda: upstream)
    body = b'{"subsonic-response":{"status":"ok"}}'

    class _Body(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield body

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            stream=_Body(),
        )

    monkeypatch.setattr(
        relay_module,
        "create_relay_client",
        lambda timeout: httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            timeout=httpx.Timeout(timeout),
        ),
    )
    client = TestClient(main_module.create_app())

    response = client.get("/rest/getAlbumInfo2")

    assert response.status_code == 200
    output = capsys.readouterr().out
    events = [
        event for event in _json_events(output) if event["event"] == "upstream_http"
    ]
    assert len(events) == 1
    event = events[0]
    assert event["method"] == "GET"
    assert event["status"] == 200
    assert event["bytes"] > 0
    assert "duration_ms" in event
    assert "/rest/getAlbumInfo2" in event["url"]
    assert "up-user-secret" not in output
    assert "up-pass-secret" not in output
    assert "u=***" in event["url"]
    assert "p=***" in event["url"]


def test_stream_start_and_finish_debug_logs(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    client: TestClient,
) -> None:
    import subshim.api.routes as routes_module

    async def chunks() -> AsyncIterator[bytes]:
        yield b"abc"
        yield b"de"

    handle = StreamHandle(chunks(), "audio/mpeg", 5)
    service = MagicMock()
    service.open_stream = AsyncMock(return_value=handle)
    monkeypatch.setattr(routes_module, "get_stream", lambda: service)
    configure_logging(LoggingConfig(level="debug", format="json", suppress=[]))

    response = client.get("/rest/stream?id=mock:1", headers={"Range": "bytes=0-4"})

    assert response.status_code == 200
    assert response.content == b"abcde"
    events = _json_events(capsys.readouterr().out)
    started = next(event for event in events if event["event"] == "stream_started")
    finished = next(event for event in events if event["event"] == "stream_finished")
    assert started["track_id"] == "mock:1"
    assert started["range"] == "bytes=0-4"
    assert started["status"] == 200
    assert finished["track_id"] == "mock:1"
    assert finished["bytes"] == 5
    assert finished["status"] == 200
    assert "duration_ms" in finished


@pytest.mark.parametrize(
    ("path", "attribute"),
    [
        ("/rest/stream?id=mock:1", "open_stream"),
        ("/rest/download?id=mock:1", "open_stream"),
        ("/rest/getCoverArt?id=mock:1", "get_cover"),
    ],
)
def test_media_error_paths_log_client_error(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    client: TestClient,
    path: str,
    attribute: str,
) -> None:
    import subshim.api.routes as routes_module

    service = MagicMock()
    setattr(service, attribute, AsyncMock(side_effect=RuntimeError("upstream boom")))
    monkeypatch.setattr(routes_module, "get_stream", lambda: service)
    configure_logging(LoggingConfig(level="debug", format="json", suppress=[]))

    response = client.get(path)

    assert response.status_code == 502
    assert response.json()["subsonic-response"]["status"] == "failed"
    events = _json_events(capsys.readouterr().out)
    errors = [event for event in events if event["event"] == "client_error"]
    assert errors
    assert errors[-1]["code"] == 0
    assert "upstream boom" in errors[-1]["message"]
    assert "exception" not in errors[-1]


def test_render_response_error_logs_code_without_traceback(
    capsys: pytest.CaptureFixture[str],
    client: TestClient,
) -> None:
    configure_logging(LoggingConfig(level="debug", format="json", suppress=[]))
    response = client.get("/rest/getPlaylist?id=pl1")

    assert response.status_code == 200
    events = _json_events(capsys.readouterr().out)
    errors = [event for event in events if event["event"] == "client_error"]
    assert errors
    assert errors[-1]["code"] == 70
    assert "exception" not in errors[-1]


def test_console_renderer_covers_all_value_shapes() -> None:
    renderer = _ConsoleRenderer(colors=True)
    base = {
        "timestamp": "2026-12-23 09:37:46.312",
        "level": "info",
        "logger": "subshim.relay",
        "event": "upstream request failed",
    }

    # duration_ms -> dur=7.7ms
    event = dict(base, duration_ms=7.7)
    assert "dur=7.7ms" in renderer("logger", "debug", event)

    # dur key (fallback branch)
    event = dict(base, dur=3.14)
    assert "dur=3.1ms" in renderer("logger", "debug", event)

    # url string truncated to scheme://host/path, query dropped (R3)
    event = dict(base, url="https://up.example/rest/ping?u=user&p=pass")
    line = renderer("logger", "debug", event)
    assert "url=https://up.example/rest/ping" in line
    assert "u=" not in line
    assert "p=" not in line

    # bool
    event = dict(base, ok=True, ready=False)
    line = renderer("logger", "debug", event)
    assert "ok=true" in line and "ready=false" in line

    # int / float / None / str
    event = dict(base, count=5, ratio=0.5, empty=None, msg="hello")
    line = renderer("logger", "debug", event)
    assert "count=5" in line
    assert "ratio=0.5" in line
    assert "empty=" in line
    assert "msg=hello" in line

    # nested object -> str(value)
    event = dict(base, obj={"a": 1})
    assert "obj=" in renderer("logger", "debug", event)

    # value with spaces gets double-quoted
    event = dict(base, note="two words")
    line = renderer("logger", "debug", event)
    assert 'note="two words"' in line

    # value with quote gets escaped
    event = dict(base, note='say "hi"')
    line = renderer("logger", "debug", event)
    assert 'note="say \\"hi\\""' in line


def test_console_renderer_drops_fixed_fields() -> None:
    renderer = _ConsoleRenderer(colors=False)
    event = {
        "timestamp": "2026-12-23 09:37:46.312",
        "level": "debug",
        "logger": "subshim.deps",
        "event": "the event",
        "service": "subshim",
        "env": "test",
    }
    line = renderer("logger", "debug", event)
    assert "2026-12-23 09:37:46.312 DBG  deps the event" in line
    assert "service=subshim" not in line  # console has no service=subshim (JSON only)
    assert "env=test" in line


def test_console_renderer_exception_and_colorize(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    renderer = _ConsoleRenderer(colors=True)
    event = {
        "timestamp": "2026-12-23 09:37:46.312",
        "level": "error",
        "logger": "subshim.x",
        "event": "boom",
        "exception": "Traceback...\nValueError: bad",
    }
    line = renderer("logger", "debug", event)
    assert "ValueError: bad" in line
    lines = line.splitlines()
    # The ERROR line is colored; the raw traceback lines are left uncolored.
    assert "\x1b[31mERR \x1b[0m" in lines[0]
    assert lines[0].count("\x1b[") == 2
    assert "\x1b[" not in lines[0].split("\x1b[0m", 1)[1]
    assert lines[1] == "Traceback..."
    assert lines[2] == "ValueError: bad"
    # colorize directly: error -> red, wrapping only the given label
    assert _colorize("error", "ERR ") == "\x1b[31mERR \x1b[0m"
    assert _colorize("critical", "CRIT") == "\x1b[1;31mCRIT\x1b[0m"


def test_no_color_disables_color() -> None:
    import os

    old = os.environ.get("NO_COLOR")
    os.environ["NO_COLOR"] = "1"
    try:
        renderer = _ConsoleRenderer(colors=True)
        assert renderer._colors is False
    finally:
        if old is None:
            os.environ.pop("NO_COLOR", None)
        else:
            os.environ["NO_COLOR"] = old


def test_level_filter_component_override() -> None:
    import logging

    general = logging.INFO
    overrides = {"relay": logging.DEBUG}

    relay_rec = logging.LogRecord(
        name="subshim.relay",
        level=logging.DEBUG,
        pathname=__file__,
        lineno=1,
        msg="d",
        args=(),
        exc_info=None,
    )
    deps_rec = logging.LogRecord(
        name="subshim.deps",
        level=logging.DEBUG,
        pathname=__file__,
        lineno=1,
        msg="d",
        args=(),
        exc_info=None,
    )
    info_rec = logging.LogRecord(
        name="subshim.deps",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="i",
        args=(),
        exc_info=None,
    )

    f = _LevelFilter(general, overrides)
    assert f.filter(relay_rec) is True  # component override -> debug
    assert f.filter(deps_rec) is False  # general info hides debug
    assert f.filter(info_rec) is True


def test_short_level_names() -> None:
    assert short_level("debug") == "DBG "
    assert short_level("info") == "INFO"
    assert short_level("warning") == "WARN"
    assert short_level("warn") == "WARN"
    assert short_level("error") == "ERR "
    assert short_level("critical") == "CRIT"
    assert short_level("bogus") == "BOGU"


def test_json_renderer_error_is_one_event_line_then_raw_traceback_lines(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(LoggingConfig(level="debug", format="json", suppress=[]))
    try:
        raise ValueError("boom value")
    except ValueError:
        structlog.get_logger("subshim.x").exception("boom", provider="p")

    output = capsys.readouterr().out
    lines = output.splitlines()
    first = json.loads(lines[0])
    assert first["level"] == "error"
    assert first["event"] == "boom"
    assert first["logger"] == "subshim.x"
    assert first["provider"] == "p"
    # Exception is embedded inside the JSON record (one JSON object per line).
    assert "ValueError: boom value" in first["exception"]
    # Exactly one line, valid JSON.
    assert len(lines) == 1
    assert json.loads(lines[0])["level"] == "error"


def test_console_renderer_error_line_then_raw_traceback_lines(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(LoggingConfig(level="debug", format="console", suppress=[]))
    try:
        raise ValueError("boom value")
    except ValueError:
        structlog.get_logger("subshim.x").exception("boom", provider="p")

    output = capsys.readouterr().out
    lines = output.splitlines()
    assert "boom" in lines[0] and "provider=p" in lines[0]
    # R4: one ERROR line with message and fields, then the raw traceback lines
    # directly after it (no key=value wrapper, same timestamp only on line 0).
    assert "Traceback (most recent call last):" not in lines[0]
    assert len(lines) > 1
    assert "Traceback (most recent call last):" in lines
    assert "ValueError: boom value" in lines[-1]
    tb_lines = lines[lines.index("Traceback (most recent call last):") :]
    assert all("provider=" not in line for line in tb_lines)
    assert all(not line.startswith("2026-") for line in tb_lines)


def test_console_renderer_traceback_keeps_posix_and_windows_paths_verbatim() -> None:
    """AGENTS.md §11: raw traceback lines keep both POSIX- and Windows-style
    paths exactly as raised (no separator or encoding normalization)."""
    renderer = _ConsoleRenderer(colors=False)
    exc = (
        "Traceback (most recent call last):\n"
        '  File "/app/src/subshim/api/main.py", line 12, in <module>\n'
        "    run()\n"
        '  File "C:\\app\\src\\subshim\\api\\main.py", line 7, in run\n'
        "    raise RuntimeError('x')\n"
        "RuntimeError: x"
    )
    event = {
        "timestamp": "2026-12-23 09:37:46.312",
        "level": "error",
        "logger": "subshim.x",
        "event": "boom",
        "exception": exc,
    }
    lines = renderer("logger", "error", event).splitlines()
    assert lines[0].endswith("boom")
    assert '  File "/app/src/subshim/api/main.py", line 12, in <module>' in lines
    assert '  File "C:\\app\\src\\subshim\\api\\main.py", line 7, in run' in lines


def test_render_response_log_error_false_skips_client_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from subshim.api.deps import render_response
    from subshim.api.models import SubsonicError, SubsonicErrorResponse

    configure_logging(LoggingConfig(level="debug", format="json", suppress=[]))
    envelope = SubsonicErrorResponse(
        error=SubsonicError(code=0, message="Upstream service unavailable")
    )

    response = render_response(envelope, "json", log_error=False)

    assert response.status_code == 200
    events = _json_events(capsys.readouterr().out)
    assert not any(e["event"] == "client_error" for e in events)


def test_relay_failure_logs_one_warn_and_no_client_error_duplicate(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(config_module, "settings", _test_settings())
    upstream = UpstreamConfig(
        name="up",
        type="subsonic",
        url="http://up.example:4533",
        username="up-user",
        password="up-pass",
    )
    monkeypatch.setattr(relay_module, "_select_upstream", lambda: upstream)
    configure_logging(LoggingConfig(level="debug", format="json", suppress=[]))

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(
        relay_module,
        "create_relay_client",
        lambda timeout: httpx.AsyncClient(
            transport=httpx.MockTransport(handler), timeout=httpx.Timeout(timeout)
        ),
    )
    monkeypatch.setattr(main_module, "_provider_registry", None)
    client = TestClient(main_module.create_app())

    response = client.get(
        "/rest/getAlbumInfo2", params={"u": "testuser", "p": "testpass"}
    )

    assert response.status_code == 200
    output = capsys.readouterr().out
    events = _json_events(output)
    warnings = [e for e in events if e.get("level") == "warning"]
    assert len(warnings) == 1
    assert not any(e["event"] == "client_error" for e in events)
    access = [e for e in events if e["event"] == "access"]
    assert len(access) == 1


def test_traceback_renderer_json_pops_exception(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from subshim.logging_setup import _TracebackRenderer

    renderer = _TracebackRenderer()
    event = {
        "timestamp": "2026-12-23 09:37:46.312",
        "level": "error",
        "logger": "subshim.x",
        "event": "boom",
        "exception": "Traceback...\nValueError: bad",
        "provider": "p",
    }
    line = renderer("logger", "error", event)
    # One line only: valid JSON object with exception embedded inside.
    assert "\n" not in line
    payload = json.loads(line)
    assert payload["level"] == "error"
    assert payload["event"] == "boom"
    assert payload["provider"] == "p"
    assert payload["exception"] == "Traceback... ValueError: bad"


def test_startup_banner_emits_all_fields(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from subshim.logging_setup import log_startup_banner

    configure_logging(LoggingConfig(level="debug", format="json", suppress=[]))
    log_startup_banner(
        version="1.3.1.dev7",
        commit="abc1234",
        config_path="/etc/subshim/config.yaml",
        level="debug",
        log_format="json",
        listen="0.0.0.0:8080",
        providers=[("subsonic_upstream", None, "loaded"), ("local", None, "loaded")],
        enrichers=[("cover_art", None, "loaded")],
        ready_seconds=1.23,
    )
    events = _json_events(capsys.readouterr().out)
    fields = {e["event"]: e for e in events if e.get("logger") == "subshim.startup"}
    assert fields["version"]["value"] == "1.3.1.dev7"
    assert fields["commit"]["value"] == "abc1234"
    assert fields["config"]["value"] == "/etc/subshim/config.yaml"
    assert fields["level"]["value"] == "debug"
    assert fields["format"]["value"] == "json"
    assert fields["listen"]["value"] == "0.0.0.0:8080"
    assert fields["ready"]["value"] == "1.2s"


def test_startup_banner_contains_version_and_disabled(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from subshim.logging_setup import log_startup_banner

    configure_logging(LoggingConfig(level="debug", format="console", suppress=[]))
    log_startup_banner(
        version="1.3.1.dev7",
        config_path="/etc/subshim/config.yaml",
        level="debug",
        log_format="console",
        listen="0.0.0.0:8080",
        providers=[
            ("subsonic_upstream", "1.2.3", "loaded"),
            ("disabled_provider", None, "disabled"),
        ],
        enrichers=[
            ("cover_art", "4.5.6", "loaded"),
            ("disabled_enricher", None, "disabled"),
        ],
        ready_seconds=1.23,
    )
    lines = capsys.readouterr().out
    assert 'provider  value="subsonic_upstream 1.2.3 loaded"' in lines
    assert 'provider  value="disabled_provider disabled"' in lines
    assert 'enricher  value="cover_art 4.5.6 loaded"' in lines
    assert 'enricher  value="disabled_enricher disabled"' in lines


def test_startup_banner_emits_problems(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from subshim.logging_setup import log_startup_banner

    configure_logging(LoggingConfig(level="debug", format="json", suppress=[]))
    log_startup_banner(
        version="1.3.1.dev7",
        config_path="/etc/subshim/config.yaml",
        level="debug",
        log_format="json",
        listen="0.0.0.0:8080",
        providers=[],
        enrichers=[],
        ready_seconds=1.0,
        problems=["boom"],
    )
    events = _json_events(capsys.readouterr().out)
    problem_events = [
        e
        for e in events
        if e.get("logger") == "subshim.startup" and e["event"] == "startup_problem"
    ]
    assert problem_events
    assert problem_events[0]["problem"] == "boom"


def test_access_log_line_all_fields(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(config_module, "settings", _test_settings())
    monkeypatch.setattr(main_module, "_provider_registry", None)
    client = TestClient(main_module.create_app())
    client.get("/rest/getMusicFolders", params={"u": "testuser", "p": "testpass"})
    output = capsys.readouterr().out
    events = [e for e in _json_events(output) if e["event"] == "access"]
    assert len(events) >= 1
    ev = events[0]
    assert ev["method"] == "GET"
    assert "rest/getMusicFolders" in ev["path"]
    assert ev["status"] == 200
    assert "dur" in ev
    assert "u=***" in ev["path"]
    assert "p=***" in ev["path"]


def test_access_log_disabled(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    settings = _test_settings(logging={"access": False})
    monkeypatch.setattr(config_module, "settings", settings)
    monkeypatch.setattr(main_module, "_provider_registry", None)
    client = TestClient(main_module.create_app())
    client.get("/rest/getMusicFolders", params={"u": "testuser", "p": "testpass"})
    output = capsys.readouterr().out
    events = [e for e in _json_events(output) if e["event"] == "access"]
    assert events == []


def test_access_log_path_decodes_query_string_bytes(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(config_module, "settings", _test_settings())
    monkeypatch.setattr(main_module, "_provider_registry", None)
    client = TestClient(main_module.create_app())
    client.get("/rest/search3", params={"query": "ab c", "u": "user"})
    output = capsys.readouterr().out
    events = [e for e in _json_events(output) if e["event"] == "access"]
    assert events
    assert "b'" not in events[0]["path"]
    assert "query=ab+c" in events[0]["path"] or "query=ab%20c" in events[0]["path"]


def test_startup_banner_config_missing_emits_warn_no_plain_text(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from subshim.logging_setup import log_startup_banner

    configure_logging(LoggingConfig(level="debug", format="json", suppress=[]))
    log_startup_banner(
        version="1.3.1.dev7",
        config_path="/nonexistent/config.yaml",
        level="debug",
        log_format="json",
        listen="0.0.0.0:8080",
        providers=[],
        enrichers=[],
        ready_seconds=1.0,
        problems=["config /nonexistent/config.yaml not found"],
    )
    output = capsys.readouterr().out
    events = _json_events(output)
    problem_events = [e for e in events if e.get("event") == "startup_problem"]
    assert problem_events
    assert "/nonexistent/config.yaml" in problem_events[0]["problem"]
    # No plain-text stdout line: every line is a JSON object.
    assert all(line.lstrip().startswith("{") for line in output.splitlines())


def test_startup_banner_enricher_none_when_empty(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from subshim.logging_setup import log_startup_banner

    configure_logging(LoggingConfig(level="debug", format="json", suppress=[]))
    log_startup_banner(
        version="1.3.1.dev7",
        config_path="/etc/subshim/config.yaml",
        level="debug",
        log_format="json",
        listen="0.0.0.0:8080",
        providers=[],
        enrichers=[],
        ready_seconds=1.0,
    )
    events = _json_events(capsys.readouterr().out)
    enricher_events = [e for e in events if e.get("event") == "enricher"]
    assert any(e["value"] == "none" for e in enricher_events)


def test_ansi_escapes_scrubbed_from_json_output(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(LoggingConfig(level="debug", format="json", suppress=[]))
    structlog.get_logger("subshim.x").info("event", msg="\x1b[31mred\x1b[0m")
    lines = capsys.readouterr().out.splitlines()
    assert lines
    payload = json.loads(lines[0])
    assert "\x1b" not in payload["msg"]
    assert payload["msg"] == "red"


def test_provider_version_resolves_owning_distribution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """G1: the version comes from the entry point's owning distribution
    (subshim-provider-kion 0.2.0), not its entry point name (kion), which
    would raise PackageNotFoundError. Built-ins report the core subshim
    version; anything unresolvable falls back to None."""
    versions = {"subshim-provider-kion": "0.2.0", "subshim": "1.4.0"}

    def fake_version(distribution: str) -> str:
        if distribution not in versions:
            raise importlib.metadata.PackageNotFoundError(distribution)
        return versions[distribution]

    monkeypatch.setattr(importlib.metadata, "version", fake_version)

    loaded_kion = ProviderCandidate(
        name="kion",
        id="kion",
        source="subshim-provider-kion#kion",
        status=ProviderCandidateStatus.LOADED,
    )
    assert _provider_version(loaded_kion) == "0.2.0"

    missing = ProviderCandidate(
        name="ghost",
        id="ghost",
        source="no-such-distribution#ghost",
        status=ProviderCandidateStatus.LOADED,
    )
    assert _provider_version(missing) is None

    builtin_no_dist = ProviderCandidate(
        name="subsonic_upstream",
        id="subsonic_upstream",
        source="unknown#subsonic_upstream",
        status=ProviderCandidateStatus.LOADED,
    )
    assert _provider_version(builtin_no_dist) == "1.4.0"  # core subshim version

    builtin_core_dist = ProviderCandidate(
        name="local",
        id="local",
        source="subshim#local",
        status=ProviderCandidateStatus.LOADED,
    )
    assert _provider_version(builtin_core_dist) == "1.4.0"  # core subshim version

    not_loaded = ProviderCandidate(
        name="kion",
        id=None,
        source="subshim-provider-kion#kion",
        status=ProviderCandidateStatus.FAILED,
    )
    assert _provider_version(not_loaded) is None


def test_enricher_dist_version_resolves_owning_distribution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """G1: enricher versions resolve from the owning distribution too, with
    the core subshim version as the built-in fallback."""
    versions = {"subshim-enricher-cover_art": "2.0.0", "subshim": "1.4.0"}

    def fake_version(distribution: str) -> str:
        if distribution not in versions:
            raise importlib.metadata.PackageNotFoundError(distribution)
        return versions[distribution]

    monkeypatch.setattr(importlib.metadata, "version", fake_version)

    loaded = EnricherCandidate(
        name="cover_art",
        id="cover_art",
        source="subshim-enricher-cover_art#cover_art",
        status=EnricherCandidateStatus.LOADED,
    )
    assert _dist_version(loaded) == "2.0.0"

    missing = EnricherCandidate(
        name="ghost", id="ghost", source="no-such-distribution#ghost"
    )
    assert _dist_version(missing) is None

    builtin = EnricherCandidate(
        name="local_cover",
        id="local_cover",
        source="unknown#local_cover",
    )
    assert _dist_version(builtin) == "1.4.0"  # core subshim version

    no_source = EnricherCandidate(name="no_source", id="no_source", source=None)
    assert _dist_version(no_source) == "1.4.0"  # core subshim version


def test_provider_version_core_unresolvable_returns_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """source without dist#ep hits the core fallback; core unresolvable -> None."""

    def fake_version(distribution: str) -> str:
        if distribution == "subshim":
            raise importlib.metadata.PackageNotFoundError("subshim")
        return "9.9.9"

    monkeypatch.setattr(importlib.metadata, "version", fake_version)

    no_hash = ProviderCandidate(
        name="x", id="x", source="nohash", status=ProviderCandidateStatus.LOADED
    )
    assert _provider_version(no_hash) is None


def test_enricher_dist_version_core_unresolvable_returns_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Enricher built-in fallback to core subshim; core unresolvable -> None."""

    def fake_version(distribution: str) -> str:
        if distribution == "subshim":
            raise importlib.metadata.PackageNotFoundError("subshim")
        return "9.9.9"

    monkeypatch.setattr(importlib.metadata, "version", fake_version)

    builtin = EnricherCandidate(name="x", id="x", source="unknown#x")
    assert _dist_version(builtin) is None


def test_serve_missing_config_emits_no_plain_text_stderr_line(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """G2: serve() with a missing config writes no plain-text warning to
    stderr; only the structured startup_problem is emitted (in the banner),
    in both json and console modes."""
    import subshim.cli.main as cli_module

    missing = tmp_path / "missing.yaml"
    monkeypatch.setenv("SUBSHIM_DATA_DIR", str(tmp_path / "data"))

    class _FakeUvicorn:
        def run(self, app: Any, **kwargs: Any) -> None:
            return None

    monkeypatch.setitem(sys.modules, "uvicorn", _FakeUvicorn())
    monkeypatch.setattr(config_module, "settings", _test_settings())

    cli_module.serve(config=missing, host=None, port=None)

    captured = capsys.readouterr()
    assert "WARNING: config file" not in captured.err
    assert str(missing) not in captured.err


def test_startup_banner_warns_for_upstream_with_unknown_provider_type(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    api_storage: TrackIndex,
) -> None:
    """G3: a configured upstream whose type has no installed provider entry
    point logs a WARN startup_problem inside the banner block, naming the
    provider name, type, and the one-phrase reason."""
    from fastapi.testclient import TestClient

    settings = _test_settings(
        upstreams=[
            {
                "name": "ghost",
                "type": "not_an_installed_provider",
                "url": "https://ghost.example",
            },
        ],
    )
    monkeypatch.setattr(config_module, "settings", settings)
    monkeypatch.setattr(main_module, "_app", None)
    monkeypatch.setattr(main_module, "_provider_registry", None)

    with TestClient(main_module.create_app()) as client:
        assert client.get("/health").status_code == 200

    events = _json_events(capsys.readouterr().out)
    problems = [
        e
        for e in events
        if e.get("logger") == "subshim.startup" and e.get("event") == "startup_problem"
    ]
    assert any(
        "ghost" in p["problem"]
        and "not_an_installed_provider" in p["problem"]
        and "unknown_provider_type" in p["problem"]
        for p in problems
    ), problems


def test_startup_banner_emits_commit_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """R6: the startup banner shows the short build commit on its own line."""
    from subshim.logging_setup import log_startup_banner

    configure_logging(LoggingConfig(level="info", format="console", suppress=[]))
    log_startup_banner(
        version="1.3.1",
        commit="abc1234",
        config_path="/etc/subshim/config.yaml",
        level="info",
        log_format="console",
        listen="0.0.0.0:8080",
        providers=[],
        enrichers=[],
    )
    output = _plain(capsys.readouterr().out)
    assert "INFO startup" in output
    assert "commit  value=abc1234" in output


def test_build_commit_sources(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Commit comes from SUBSHIM_COMMIT, packaged id, git, else 'unknown'."""
    import subshim

    monkeypatch.setenv("SUBSHIM_COMMIT", "abc1234")
    assert subshim.build_commit() == "abc1234"

    monkeypatch.delenv("SUBSHIM_COMMIT")
    monkeypatch.setattr(subshim, "__commit_id__", "cafebabe")
    assert subshim.build_commit() == "cafebabe"

    monkeypatch.setattr(subshim, "__commit_id__", None)
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    monkeypatch.setattr(
        subshim, "__file__", str(repo / "src" / "subshim" / "__init__.py")
    )
    calls: list[list[str]] = []
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/git")

    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="deadbee\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert subshim.build_commit() == "deadbee"
    assert calls and calls[0][0] == "/usr/bin/git"
    assert calls[0][-3:] == ["rev-parse", "--short", "HEAD"]

    def failing_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 128, stdout="", stderr="fatal")

    monkeypatch.setattr(subprocess, "run", failing_run)
    assert subshim.build_commit() == "unknown"

    monkeypatch.setattr(
        subshim,
        "__file__",
        str(tmp_path / "site-packages" / "subshim" / "__init__.py"),
    )
    monkeypatch.setattr(subprocess, "run", fake_run)
    assert subshim.build_commit() == "unknown"


def test_packaged_commit_id_is_exposed() -> None:
    """The built distribution commit id is importable from subshim."""
    import subshim
    from subshim import _version

    assert subshim.__commit_id__ == _version.__commit_id__
    if subshim.__commit_id__ is not None:
        assert len(subshim.__commit_id__) == 40
        assert not subshim.__commit_id__.startswith("g")


def test_packaged_commit_id_missing_version_module(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A source tree without generated _version.py returns None, not an error."""
    import sys

    import subshim

    monkeypatch.setitem(sys.modules, "subshim._version", None)
    monkeypatch.delattr(subshim, "_version", raising=False)
    assert subshim._packaged_commit_id() is None


def test_startup_config_dump_only_at_debug_and_masked(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    api_storage: TrackIndex,
) -> None:
    """R6: full config dump is a DEBUG-only event, separate from the banner,
    with secrets masked; the default INFO level emits no config dump."""
    monkeypatch.setenv("SUBSHIM_COMMIT", "abc1234")
    monkeypatch.setattr(config_module, "settings", _test_settings())
    monkeypatch.setattr(main_module, "_app", None)
    monkeypatch.setattr(main_module, "_provider_registry", None)

    with TestClient(main_module.create_app()) as client:
        assert client.get("/health").status_code == 200

    output = capsys.readouterr().out
    events = _json_events(output)
    dump = next(e for e in events if e.get("event") == "startup_config")
    assert dump["level"] == "debug"
    dump_config = json.loads(dump["config"])
    assert dump_config["clients"][0]["password"] == "***"
    assert "testpass" not in dump["config"]
    assert any(
        e.get("logger") == "subshim.startup"
        and e.get("event") == "commit"
        and e.get("value") == "abc1234"
        for e in events
    )

    info_settings = _test_settings(
        logging={"level": "info", "format": "json", "suppress": []}
    )
    monkeypatch.setattr(config_module, "settings", info_settings)
    monkeypatch.setattr(main_module, "_app", None)
    monkeypatch.setattr(main_module, "_provider_registry", None)
    capsys.readouterr()
    with TestClient(main_module.create_app()) as client:
        assert client.get("/health").status_code == 200
    events = _json_events(capsys.readouterr().out)
    assert not any(e.get("event") == "startup_config" for e in events)
    assert any(
        e.get("logger") == "subshim.startup" and e.get("event") == "version"
        for e in events
    )


def test_third_party_loggers_use_subshim_renderer_and_level(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """R7: uvicorn/httpx/aiohttp/sqlalchemy go through the subshim renderer
    and level; default uvicorn 'INFO: 127.0.0.1' access lines do not appear."""
    configure_logging(
        LoggingConfig(
            level="info",
            format="console",
            extra_fields={"service": "subshim"},
            suppress=[],
        )
    )
    logging.getLogger("uvicorn.error").debug("uvicorn_debug_event")
    logging.getLogger("uvicorn.error").info("Started server process [1]")
    logging.getLogger("uvicorn.access").info(
        '%s - "%s %s HTTP/%s" %d',
        "127.0.0.1:54321",
        "GET",
        "/rest/ping?u=me&p=secret",
        "1.1",
        200,
    )
    logging.getLogger("httpx").warning("httpx_warning_event")
    logging.getLogger("aiohttp.client").error("aiohttp_error_event")
    logging.getLogger("sqlalchemy.engine").info("sqlalchemy_info_event")
    logging.getLogger("sqlalchemy.engine").debug("sqlalchemy_debug_event")

    output = capsys.readouterr().out
    assert "INFO: 127.0.0.1" not in output
    assert "INFO:     Started server" not in output
    assert "uvicorn_debug_event" not in output
    assert "sqlalchemy_debug_event" not in output
    lines = output.splitlines()
    assert any("Started server process [1]" in line for line in lines)
    access_lines = [line for line in lines if "127.0.0.1:54321" in line]
    assert access_lines
    assert "p=***" in access_lines[0]
    assert "secret" not in output
    assert any("WARN" in line and "httpx_warning_event" in line for line in lines)
    assert any("ERR " in line and "aiohttp_error_event" in line for line in lines)
    assert any("INFO" in line and "sqlalchemy_info_event" in line for line in lines)


def test_shutting_down_503_is_a_separate_access_info_line(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """R4/R7: a shutdown 503 logs one access INFO line, not a WARN."""
    from starlette.applications import Starlette
    from starlette.responses import PlainTextResponse
    from starlette.routing import Route

    async def ping(request: Any) -> Any:
        return PlainTextResponse("ok")

    app = Starlette(routes=[Route("/ping", ping)])
    app.add_middleware(main_module._RequestLoggingMiddleware)
    monkeypatch.setattr(config_module, "settings", _test_settings())
    configure_logging(LoggingConfig(level="info", format="json", suppress=[]))
    monkeypatch.setattr(main_module, "_shutting_down", True)

    with TestClient(app) as client:
        response = client.get("/ping", params={"u": "testuser", "p": "testpass"})
        assert response.status_code == 503

    events = _json_events(capsys.readouterr().out)
    access = [e for e in events if e.get("event") == "access"]
    assert len(access) == 1
    assert access[0]["level"] == "info"
    assert access[0]["status"] == 503
    assert access[0]["method"] == "GET"
    assert "u=***" in access[0]["path"]
    assert all(e["level"] == "info" for e in events)
