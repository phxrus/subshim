"""Tests for the startup warning about provider env vars without an upstream."""

from __future__ import annotations

import importlib.metadata
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

import subshim.api.main as main_module
from subshim.core import config as config_module
from subshim.core.config import Settings, load_config
from subshim.core.provider_env import PROVIDER_ENV_HINT, unregistered_provider_env_vars


def _settings(**overrides: Any) -> Settings:
    data: dict[str, Any] = {
        "upstreams": [{"name": "local", "type": "local", "url": "/music"}],
        "clients": [{"username": "testuser", "password": "testpass"}],
        "logging": {
            "level": "debug",
            "format": "json",
            "suppress": ["httpx", "httpcore"],
        },
    }
    data.update(overrides)
    return Settings.model_validate(data)


def _events(output: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in output.splitlines() if line.startswith("{")]


def _fake_entry_point(name: str) -> MagicMock:
    ep = MagicMock()
    ep.name = name
    ep.dist.metadata.get.return_value = f"subshim-provider-{name}"
    ep.dist.metadata.get_all.return_value = []
    return ep


def _startup(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    api_storage: Any,
    *,
    settings: Settings,
    entry_points: list[MagicMock],
) -> list[dict[str, Any]]:
    monkeypatch.setattr(importlib.metadata, "entry_points", lambda **_: entry_points)
    monkeypatch.setattr(config_module, "settings", settings)
    monkeypatch.setattr(main_module, "_provider_registry", None)
    monkeypatch.setattr(main_module, "_provider_candidate_registry", None)
    with TestClient(main_module.create_app()) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/health").status_code == 200
    return _events(capsys.readouterr().out)


def test_unregistered_provider_env_vars_reports_keys_only() -> None:
    env = {
        "SUBSHIM_KION_OAUTH_TOKEN": "top-secret-token",
        "SUBSHIM_KION_QUALITY": "lossless",
        "SUBSHIM_YANDEX_OAUTH_TOKEN": "other-secret",
    }
    gaps = unregistered_provider_env_vars(
        known_types={"kion", "yandex"}, registered_types={"yandex"}, env=env
    )
    assert gaps == {"kion": ["SUBSHIM_KION_OAUTH_TOKEN", "SUBSHIM_KION_QUALITY"]}
    assert "top-secret-token" not in repr(gaps)


def test_unregistered_provider_env_vars_ignores_core_settings() -> None:
    env = {
        "SUBSHIM_LOGGING__LEVEL": "debug",
        "SUBSHIM_UPSTREAM_URL": "https://up.example",
        "SUBSHIM_UPSTREAM_PASS_FILE": "/run/secrets/upstream",
        "SUBSHIM_DATA_DIR": "/data",
        "SUBSHIM_CACHE_TTL": "60",
        "SUBSHIM_PLUGINS_DIR": "/plugins",
        "SUBSHIM_CONFIG_FILE": "/etc/subshim/config.yaml",
    }
    assert (
        unregistered_provider_env_vars(
            known_types={"logging", "upstream", "data", "cache", "plugins", "config"},
            registered_types=set(),
            env=env,
        )
        == {}
    )


@pytest.mark.parametrize(
    ("env", "allow_missing"),
    [
        ({}, False),
        (
            {
                "SUBSHIM_UPSTREAMS": '[{"name":"kion","type":"kion"}]',
                "SUBSHIM_AUTH__GUEST_MODE": "true",
            },
            True,
        ),
        (
            {
                "SUBSHIM_UPSTREAM_TYPE": "kion",
                "SUBSHIM_UPSTREAM_URL": "https://kion.example",
                "SUBSHIM_AUTH__GUEST_MODE": "true",
            },
            True,
        ),
    ],
    ids=["yaml", "subshim_upstreams_json", "flat_upstream"],
)
def test_registration_paths_suppress_warning(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    env: dict[str, str],
    allow_missing: bool,
) -> None:
    yaml_path = tmp_path / "config.yaml"
    if not env:
        yaml_path.write_text(
            "upstreams:\n  - name: kion\n    type: kion\n    url: https://kion.example\n"
            "clients:\n  - username: testuser\n    password: testpass\n",
            encoding="utf-8",
        )
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(config_module, "settings", config_module.settings)
    settings = load_config(
        yaml_path if not env else tmp_path / "missing.yaml",
        allow_missing=allow_missing,
    )
    assert [upstream.type for upstream in settings.upstreams] == ["kion"]
    assert (
        unregistered_provider_env_vars(
            known_types={"kion"},
            registered_types={upstream.type for upstream in settings.upstreams},
            env={"SUBSHIM_KION_OAUTH_TOKEN": "secret-value"},
        )
        == {}
    )


def test_startup_warns_once_and_never_logs_values(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    api_storage: Any,
) -> None:
    monkeypatch.setenv("SUBSHIM_KION_OAUTH_TOKEN", "top-secret-token")
    monkeypatch.setenv("SUBSHIM_KION_QUALITY", "lossless")
    events = _startup(
        monkeypatch,
        capsys,
        api_storage,
        settings=_settings(),
        entry_points=[_fake_entry_point("kion")],
    )
    warnings = [
        event
        for event in events
        if event.get("event") == "provider_env_without_upstream"
    ]
    assert len(warnings) == 1
    warning = warnings[0]
    assert warning["level"] == "warning"
    assert warning["provider_types"] == ["kion"]
    assert warning["env_vars"] == [
        "SUBSHIM_KION_OAUTH_TOKEN",
        "SUBSHIM_KION_QUALITY",
    ]
    assert warning["hint"] == PROVIDER_ENV_HINT
    for path in ("upstreams", "SUBSHIM_UPSTREAMS", "SUBSHIM_UPSTREAM_*"):
        assert path in warning["hint"]
    assert "top-secret-token" not in json.dumps(events)


def test_startup_does_not_warn_when_provider_has_upstream(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    api_storage: Any,
) -> None:
    monkeypatch.setenv("SUBSHIM_KION_OAUTH_TOKEN", "top-secret-token")
    events = _startup(
        monkeypatch,
        capsys,
        api_storage,
        settings=_settings(
            upstreams=[{"name": "kion", "type": "kion", "url": "https://kion.example"}]
        ),
        entry_points=[],
    )
    assert not [
        event
        for event in events
        if event.get("event") == "provider_env_without_upstream"
    ]
