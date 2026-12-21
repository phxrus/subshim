"""Tests for logging configuration: precedence, formats, suppression, redaction."""

from __future__ import annotations

import json
import logging
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
import structlog
from pydantic import ValidationError

from subshim.core import config as config_module
from subshim.core.config import (
    ClientConfig,
    LoggingConfig,
    Settings,
    UpstreamConfig,
    load_config,
)
from subshim.logging_setup import configure_logging, redact_text, sanitize_url


@pytest.fixture(autouse=True)
def _restore_settings() -> Generator[None, None, None]:
    old_settings = config_module.settings
    yield
    config_module.settings = old_settings


def _json_events(output: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in output.splitlines() if line.startswith("{")]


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

    events = _json_events(capsys.readouterr().out)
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


def test_console_format_is_plain_text(capsys: pytest.CaptureFixture[str]) -> None:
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
    assert "service=subshim" in line
    assert "\x1b[" not in output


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
