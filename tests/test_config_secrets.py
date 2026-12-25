"""Unit tests for ``*_FILE`` secrets and the masking helper (1.5.0 B8).

Covers `src/subshim/core/config_secrets.py` and its wiring into config
loading: each ``_FILE`` var loads and maps to the right secret, file wins over
plain env with a warning, exactly one trailing newline is stripped, content
is otherwise preserved, missing/unreadable/empty files fail config load
naming the var and path without the content, and the masker keeps secrets out
of config dumps, env dumps and log records.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from subshim.core.config import Settings
from subshim.core.config_secrets import (
    FILE_SECRET_VARS,
    MASK,
    FileSecretError,
    apply_file_secrets,
    is_secret_env_var,
    load_file_secret,
    load_file_secrets,
    mask_config,
    mask_env,
    mask_value,
)
from subshim.logging_setup import _configured_secrets, redact_text

UPSTREAM_PASS_FILE = "SUBSHIM_UPSTREAM_PASS_FILE"
CLIENT_PASS_FILE = "SUBSHIM_CLIENT_PASS_FILE"
YANDEX_TOKEN_FILE = "SUBSHIM_YANDEX_OAUTH_TOKEN_FILE"

MINIMAL_ENV = {
    "SUBSHIM_UPSTREAM_URL": "https://upstream.example.com",
    "SUBSHIM_CLIENT_USER": "client_user",
}


def write_secret(tmp_path: Path, name: str, content: str) -> str:
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return str(path)


def set_minimal_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in MINIMAL_ENV.items():
        monkeypatch.setenv(key, value)


# ---------------------------------------------------------------------------
# load_file_secret
# ---------------------------------------------------------------------------


def test_load_file_secret_without_trailing_newline(tmp_path: Path) -> None:
    path = write_secret(tmp_path, "pass", "hunter2")
    assert load_file_secret(UPSTREAM_PASS_FILE, path) == "hunter2"


@pytest.mark.parametrize(
    "content,expected",
    [
        ("hunter2\n", "hunter2"),
        ("hunter2\n\n", "hunter2\n"),
        ("hunter2\n\n\n", "hunter2\n\n"),
    ],
)
def test_load_file_secret_strips_exactly_one_trailing_newline(
    tmp_path: Path, content: str, expected: str
) -> None:
    path = write_secret(tmp_path, "pass", content)
    assert load_file_secret(UPSTREAM_PASS_FILE, path) == expected


def test_load_file_secret_preserves_other_whitespace(tmp_path: Path) -> None:
    path = write_secret(tmp_path, "pass", "  hunter2  \n")
    assert load_file_secret(UPSTREAM_PASS_FILE, path) == "  hunter2  "


def test_load_file_secret_missing_file_names_var_and_path(tmp_path: Path) -> None:
    missing = tmp_path / "does-not-exist"
    with pytest.raises(FileSecretError) as exc:
        load_file_secret(UPSTREAM_PASS_FILE, str(missing))
    message = str(exc.value)
    assert UPSTREAM_PASS_FILE in message
    assert str(missing) in message
    assert "hunter2" not in message


def test_load_file_secret_empty_file(tmp_path: Path) -> None:
    path = write_secret(tmp_path, "pass", "")
    with pytest.raises(FileSecretError) as exc:
        load_file_secret(UPSTREAM_PASS_FILE, path)
    message = str(exc.value)
    assert UPSTREAM_PASS_FILE in message
    assert str(path) in message


def test_load_file_secret_newline_only_file_is_empty(tmp_path: Path) -> None:
    path = write_secret(tmp_path, "pass", "\n")
    with pytest.raises(FileSecretError) as exc:
        load_file_secret(UPSTREAM_PASS_FILE, path)
    message = str(exc.value)
    assert UPSTREAM_PASS_FILE in message
    assert str(path) in message


def test_load_file_secret_unreadable_file(tmp_path: Path) -> None:
    # A directory is a path that cannot be opened as a file on any platform.
    with pytest.raises(FileSecretError) as exc:
        load_file_secret(UPSTREAM_PASS_FILE, str(tmp_path))
    message = str(exc.value)
    assert UPSTREAM_PASS_FILE in message
    assert str(tmp_path) in message


def test_load_file_secret_windows_style_path_named_in_error(tmp_path: Path) -> None:
    # Platform handling: a Windows-style path string is accepted as a value
    # and named in the error without being parsed as a POSIX path.
    missing = tmp_path / "C:" / "secrets" / "upstream_pass"
    with pytest.raises(FileSecretError) as exc:
        load_file_secret(UPSTREAM_PASS_FILE, str(missing))
    message = str(exc.value)
    assert UPSTREAM_PASS_FILE in message
    assert str(missing) in message


# ---------------------------------------------------------------------------
# load_file_secrets / apply_file_secrets
# ---------------------------------------------------------------------------


def test_load_file_secrets_all_three(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    upstream = write_secret(tmp_path, "upstream_pass", "up-secret\n")
    client = write_secret(tmp_path, "client_pass", "client-secret\n")
    yandex = write_secret(tmp_path, "yandex.token", "yandex-token\n\n")
    monkeypatch.setenv(UPSTREAM_PASS_FILE, upstream)
    monkeypatch.setenv(CLIENT_PASS_FILE, client)
    monkeypatch.setenv(YANDEX_TOKEN_FILE, yandex)

    secrets = load_file_secrets(os.environ)
    assert secrets == {
        "SUBSHIM_UPSTREAM_PASS": "up-secret",
        "SUBSHIM_CLIENT_PASS": "client-secret",
        "SUBSHIM_YANDEX_OAUTH_TOKEN": "yandex-token\n",
    }


def test_load_file_secrets_none_set(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in FILE_SECRET_VARS:
        monkeypatch.delenv(var, raising=False)
    assert load_file_secrets(os.environ) == {}


def test_apply_file_secrets_updates_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write_secret(tmp_path, "pass", "from-file\n")
    monkeypatch.setenv(UPSTREAM_PASS_FILE, path)
    set_minimal_env(monkeypatch)

    returned = apply_file_secrets()
    assert returned["SUBSHIM_UPSTREAM_PASS"] == "from-file"
    assert os.environ[UPSTREAM_PASS_FILE] == path
    assert os.environ["SUBSHIM_UPSTREAM_PASS"] == "from-file"


# ---------------------------------------------------------------------------
# Settings wiring: each _FILE var maps to the right secret
# ---------------------------------------------------------------------------


def test_upstream_pass_file_maps_to_upstream_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write_secret(tmp_path, "pass", "file-upstream-pass\n")
    monkeypatch.setenv(UPSTREAM_PASS_FILE, path)
    set_minimal_env(monkeypatch)

    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert len(settings.upstreams) == 1
    assert settings.upstreams[0].password == "file-upstream-pass"


def test_client_pass_file_maps_to_client_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write_secret(tmp_path, "pass", "file-client-pass\n")
    monkeypatch.setenv(CLIENT_PASS_FILE, path)
    set_minimal_env(monkeypatch)

    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert len(settings.clients) == 1
    assert settings.clients[0].password == "file-client-pass"


def test_yandex_oauth_token_file_is_resolved_to_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write_secret(tmp_path, "token", "file-yandex-token\n")
    monkeypatch.setenv(YANDEX_TOKEN_FILE, path)
    set_minimal_env(monkeypatch)

    Settings(_env_file=None)  # type: ignore[call-arg]
    assert os.environ["SUBSHIM_YANDEX_OAUTH_TOKEN"] == "file-yandex-token"


def test_file_wins_over_plain_env_with_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    path = write_secret(tmp_path, "pass", "file-pass\n")
    monkeypatch.setenv(UPSTREAM_PASS_FILE, path)
    monkeypatch.setenv("SUBSHIM_UPSTREAM_PASS", "plain-pass")
    set_minimal_env(monkeypatch)

    caplog.set_level(logging.WARNING)
    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.upstreams[0].password == "file-pass"
    assert "plain-pass" not in caplog.text
    messages = [rec.getMessage() for rec in caplog.records]
    assert any(
        UPSTREAM_PASS_FILE in m and "SUBSHIM_UPSTREAM_PASS" in m for m in messages
    )


def test_plain_env_unchanged_without_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("SUBSHIM_UPSTREAM_PASS", "plain-pass")
    set_minimal_env(monkeypatch)

    caplog.set_level(logging.WARNING)
    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.upstreams[0].password == "plain-pass"
    assert not any("_FILE" in rec.getMessage() for rec in caplog.records)


def test_missing_file_fails_config_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(UPSTREAM_PASS_FILE, str(tmp_path / "missing"))
    set_minimal_env(monkeypatch)

    with pytest.raises(ValidationError) as exc:
        Settings(_env_file=None)  # type: ignore[call-arg]
    message = str(exc.value)
    assert UPSTREAM_PASS_FILE in message
    assert str(tmp_path / "missing") in message


def test_empty_file_fails_config_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write_secret(tmp_path, "pass", "\n")
    monkeypatch.setenv(UPSTREAM_PASS_FILE, path)
    set_minimal_env(monkeypatch)

    with pytest.raises(ValidationError):
        Settings(_env_file=None)  # type: ignore[call-arg]


# ---------------------------------------------------------------------------
# Masking
# ---------------------------------------------------------------------------


def test_mask_config_masks_secret_paths() -> None:
    config = {
        "upstreams": [
            {
                "name": "main",
                "password": "upstream-pass",
                "extra": {"token": "yandex-token", "quality": "MP3_320"},
            }
        ],
        "clients": [{"username": "player", "password": "client-pass"}],
        "logging": {"level": "info"},
    }
    masked = mask_config(config)
    assert masked["upstreams"][0]["password"] == MASK
    assert masked["upstreams"][0]["extra"]["token"] == MASK
    assert masked["upstreams"][0]["extra"]["quality"] == "MP3_320"
    assert masked["upstreams"][0]["name"] == "main"
    assert masked["clients"][0]["password"] == MASK
    assert masked["clients"][0]["username"] == "player"
    assert masked["logging"]["level"] == "info"


def test_mask_config_recurses_into_lists() -> None:
    config = {"upstreams": [{"password": "pass-one"}, {"password": "pass-two"}]}
    masked = mask_config(config)
    assert masked["upstreams"][0]["password"] == MASK
    assert masked["upstreams"][1]["password"] == MASK


def test_mask_config_masks_secret_string_values() -> None:
    config = {"password": "upstream-pass", "text": "upstream-pass"}
    masked = mask_config(config, secrets=frozenset({"upstream-pass"}))
    assert masked["password"] == MASK  # secret key
    assert masked["text"] == MASK  # secret string value


def test_mask_config_is_idempotent() -> None:
    config = {"upstreams": [{"password": "secret"}]}
    once = mask_config(config)
    twice = mask_config(once)
    assert twice == once
    assert twice["upstreams"][0]["password"] == MASK


def test_mask_value_masks_nested_secret_strings() -> None:
    record = {
        "event": "upstream_selected",
        "config": {
            "upstreams": [{"password": "the-secret"}],
            "extra": {"token": "the-secret"},
        },
        "clients": [{"password": "the-secret"}],
    }
    masked = mask_value(record, secrets=frozenset({"the-secret"}))
    assert masked["config"]["upstreams"][0]["password"] == MASK
    assert masked["config"]["extra"]["token"] == MASK
    assert masked["clients"][0]["password"] == MASK
    assert masked["event"] == "upstream_selected"


def test_mask_value_leaves_mask_untouched() -> None:
    assert mask_value(MASK, secrets=frozenset({MASK})) == MASK
    assert mask_value({"password": MASK}) == {"password": MASK}


def test_mask_env_masks_secret_vars(tmp_path: Path) -> None:
    posix_path = "/run/secrets/subshim/upstream_pass"
    windows_path = "C:\\secrets\\subshim\\upstream_pass"
    env = {
        UPSTREAM_PASS_FILE: posix_path,
        CLIENT_PASS_FILE: windows_path,
        YANDEX_TOKEN_FILE: posix_path,
        "SUBSHIM_UPSTREAM_PASS": "up-secret",
        "SUBSHIM_SERVER__PORT": "8080",
        "SUBSHIM_DATA_DIR": "/data",
    }
    masked = mask_env(env)
    for var in FILE_SECRET_VARS:
        assert masked[var] == MASK, var
    assert masked["SUBSHIM_UPSTREAM_PASS"] == MASK
    assert masked["SUBSHIM_SERVER__PORT"] == "8080"
    assert masked["SUBSHIM_DATA_DIR"] == "/data"


@pytest.mark.parametrize(
    "path",
    [
        "/run/secrets/subshim/upstream_pass",
        "/run/secrets/subshim/client_pass",
        r"C:\secrets\subshim\yandex_oauth_token",
    ],
)
def test_mask_env_masks_posix_and_windows_file_paths(path: str) -> None:
    env = {"SUBSHIM_CLIENT_PASS_FILE": path}
    assert mask_env(env)["SUBSHIM_CLIENT_PASS_FILE"] == MASK


def test_is_secret_env_var_exact_names_only() -> None:
    for var in FILE_SECRET_VARS:
        assert is_secret_env_var(var) is True
    for var in (
        "SUBSHIM_UPSTREAM_PASS",
        "SUBSHIM_CLIENT_PASS",
        "SUBSHIM_YANDEX_OAUTH_TOKEN",
    ):
        assert is_secret_env_var(var) is True
    assert is_secret_env_var("SUBSHIM_SERVER__PORT") is False
    assert is_secret_env_var("SUBSHIM_UPSTREAM_PASS_FILE_EXTRA") is False


def test_configured_secrets_include_env_resolved_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SUBSHIM_YANDEX_OAUTH_TOKEN", "yandex-env-token")
    assert "yandex-env-token" in _configured_secrets()


def test_redact_text_masks_env_resolved_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SUBSHIM_CLIENT_PASS", "client-secret")
    assert redact_text("password=client-secret") == "password=***"
