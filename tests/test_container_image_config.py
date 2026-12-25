"""Static checks for the Docker image, compose defaults and plugin fixture."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest
import yaml
from smoke.make_plugin_fixture import (
    ENTRY_POINT_NAME,
    ENTRY_POINT_VALUE,
    PLUGIN_MODULE,
    PLUGIN_NAME,
    PLUGIN_VERSION,
    WHEEL_FILENAME,
    wheel_bytes,
    write_fixture,
)

from subshim.core.config import Settings

ROOT = Path(__file__).resolve().parents[1]


def _compose_mounts() -> dict[str, tuple[str, str]]:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text("utf-8"))
    mounts: dict[str, tuple[str, str]] = {}
    for spec in compose["services"]["subshim"]["volumes"]:
        parts = str(spec).split(":")
        assert len(parts) in (2, 3), spec
        source, target = parts[0], parts[1]
        mode = parts[2] if len(parts) == 3 else "rw"
        mounts[target] = (source, mode)
    return mounts


def test_compose_mounts_match_image_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text("utf-8"))
    env = compose["services"]["subshim"]["environment"]
    assert env["SUBSHIM_DATA_DIR"] == "/data"

    default_config = yaml.safe_load(
        (ROOT / "docker" / "config.default.yaml").read_text("utf-8")
    )
    image_settings = Settings.model_validate(default_config)
    assert image_settings.download.downloads_dir == "/data/downloads"
    assert image_settings.download.persisted_dir == "/data/downloads-persisted"

    monkeypatch.setenv("SUBSHIM_UPSTREAM_URL", "https://example.com")
    monkeypatch.setenv("SUBSHIM_CLIENT_USER", "test")
    monkeypatch.setenv("SUBSHIM_DATA_DIR", "/data")
    code_defaults = Settings(_env_file=None)  # type: ignore[call-arg]
    assert code_defaults.download.downloads_dir == "/data/downloads"
    assert code_defaults.download.persisted_dir == "/data/downloads-persisted"

    mounts = _compose_mounts()
    assert mounts["/data/downloads"] == ("./downloads", "rw")
    assert mounts["/data/downloads-persisted"] == ("./persisted", "rw")
    assert mounts["/plugins"] == ("./plugins", "ro")
    assert mounts["/config"] == ("./config", "ro")
    assert mounts["/data"] == ("./data", "rw")
    assert image_settings.download.downloads_dir in mounts
    assert image_settings.download.persisted_dir in mounts


def test_dockerfile_plugins_constraints_and_paths() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text("utf-8")
    compose = (ROOT / "docker-compose.yml").read_text("utf-8")
    env_example = (ROOT / ".env.example").read_text("utf-8")
    makefile = (ROOT / "Makefile").read_text("utf-8")
    smoke = (ROOT / "tests" / "smoke" / "container_smoke.sh").read_text("utf-8")
    gitignore = (ROOT / ".gitignore").read_text("utf-8")

    assert "ENV SUBSHIM_PLUGINS_DIR=/plugins" in dockerfile
    assert "SUBSHIM_DOWNLOAD__DOWNLOADS_DIR" not in dockerfile
    assert "SUBSHIM_DOWNLOAD__PERSISTED_DIR" not in dockerfile
    assert "/cache/downloads" not in dockerfile
    assert "/cache/persisted" not in dockerfile
    assert (
        "RUN mkdir -p /data/downloads /data/downloads-persisted "
        "/config /music /plugins" in dockerfile
    )
    assert "chown -R appuser:appuser /data /config /plugins" in dockerfile
    assert "uv export --frozen --no-dev" in dockerfile
    assert "--output-file /app/constraints.txt" in dockerfile
    assert "COPY --from=builder /app/constraints.txt /app/constraints.txt" in dockerfile
    assert "test -r /app/constraints.txt" in dockerfile

    assert "./plugins:/plugins:ro" in compose
    assert "./downloads:/data/downloads" in compose
    assert "./persisted:/data/downloads-persisted" in compose
    assert "/cache/" not in compose
    assert "/cache/" not in env_example
    assert "downloads:/data/downloads" in makefile
    assert "persisted:/data/downloads-persisted" in makefile
    assert "plugins:/plugins:ro" in makefile
    assert "/cache/" not in smoke
    assert "/data/downloads" in smoke
    assert "/data/downloads-persisted" in smoke
    assert "/plugins/" in gitignore.splitlines()


def test_plugin_fixture_wheel_is_deterministic_and_valid() -> None:
    first = wheel_bytes()
    second = wheel_bytes()
    assert first == second

    with zipfile.ZipFile(__import__("io").BytesIO(first)) as archive:
        names = archive.namelist()
        assert f"{PLUGIN_MODULE}/__init__.py" in names
        metadata = archive.read(
            f"{PLUGIN_MODULE}-{PLUGIN_VERSION}.dist-info/METADATA"
        ).decode()
        entry_points = archive.read(
            f"{PLUGIN_MODULE}-{PLUGIN_VERSION}.dist-info/entry_points.txt"
        ).decode()
        record = archive.read(
            f"{PLUGIN_MODULE}-{PLUGIN_VERSION}.dist-info/RECORD"
        ).decode()

    assert f"Name: {PLUGIN_NAME}" in metadata
    assert f"Version: {PLUGIN_VERSION}" in metadata
    assert "Provides-Extra: subshim-plugin-api-1" in metadata
    assert "Requires-Dist: subshim>=0.0.0" in metadata
    assert "Requires-Dist: httpx>=0.27.0" in metadata
    assert f"{ENTRY_POINT_NAME} = {ENTRY_POINT_VALUE}" in entry_points
    assert f"{PLUGIN_MODULE}-{PLUGIN_VERSION}.dist-info/RECORD,," in record
    assert f"{PLUGIN_MODULE}/__init__.py,sha256=" in record


def test_plugin_fixture_writes_wheelhouse_and_configs(tmp_path: Path) -> None:
    wheel = write_fixture(tmp_path)
    assert wheel == tmp_path / "wheels" / WHEEL_FILENAME
    assert wheel.read_bytes() == wheel_bytes()
    manifest = yaml.safe_load((tmp_path / "config" / "plugins.yaml").read_text("utf-8"))
    assert manifest == {"plugins": [f"{PLUGIN_NAME}=={PLUGIN_VERSION}"]}
    config = yaml.safe_load((tmp_path / "config" / "config.yaml").read_text("utf-8"))
    assert config["upstreams"][0]["type"] == "yandex"
    assert config["download"]["downloads_dir"] == "/data/downloads"
    assert config["download"]["persisted_dir"] == "/data/downloads-persisted"
