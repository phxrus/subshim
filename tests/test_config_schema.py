"""Tests for docs/config.schema.json.

Covers:
- the schema itself is a valid JSON Schema 2020-12 document;
- the committed schema matches a fresh generation (CI drift-check equivalent);
- repo config examples validate against it;
- representative valid configs are accepted and invalid ones rejected;
- the schema covers every config key of the config model (all Stage A/B keys);
- jsonschema is dev/test-only: no runtime package code imports it.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from jsonschema import Draft202012Validator

from subshim.core.config import Settings

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "docs" / "config.schema.json"
EXAMPLE_PATH = ROOT / "config.yaml.example"
DOCKER_DEFAULT_PATH = ROOT / "docker" / "config.default.yaml"
SCRIPT_PATH = ROOT / "scripts" / "generate_config_schema.py"


def load_schema() -> dict[str, Any]:
    return cast("dict[str, Any]", json.loads(SCHEMA_PATH.read_text(encoding="utf-8")))


SCHEMA = load_schema()


@pytest.fixture
def validator() -> Draft202012Validator:
    return Draft202012Validator(SCHEMA)


def test_schema_is_valid_draft202012(validator: Draft202012Validator) -> None:
    """The committed schema is a valid JSON Schema 2020-12 document."""
    Draft202012Validator.check_schema(validator.schema)
    assert SCHEMA["$schema"] == "https://json-schema.org/draft/2020-12/schema"


def test_committed_schema_matches_generator(validator: Draft202012Validator) -> None:
    """The committed schema equals a fresh generation (CI --check equivalent)."""
    spec = importlib.util.spec_from_file_location("generate_config_schema", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    generated = module.format_schema(module.build_schema())
    committed = SCHEMA_PATH.read_text(encoding="utf-8")
    assert committed == generated


def test_generator_check_exits_zero() -> None:
    """The generator's --check mode exits 0 on the committed schema."""
    result = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "--check"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_config_example_validates(validator: Draft202012Validator) -> None:
    """config.yaml.example must validate against the schema."""
    data = yaml.safe_load(EXAMPLE_PATH.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    errors = sorted(validator.iter_errors(data), key=lambda error: error.message)
    assert not errors, [error.message for error in errors]


def test_docker_config_default_validates(validator: Draft202012Validator) -> None:
    """docker/config.default.yaml must validate against the schema."""
    data = yaml.safe_load(DOCKER_DEFAULT_PATH.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    errors = sorted(validator.iter_errors(data), key=lambda error: error.message)
    assert not errors, [error.message for error in errors]


def _all_model_keys() -> set[str]:
    """Every config key of the config model, as dotted paths."""
    keys: set[str] = set()

    def walk(model_cls: type[Any], prefix: str) -> None:
        model_fields = getattr(model_cls, "model_fields", None)
        if not isinstance(model_fields, dict):
            return
        for name, field in model_fields.items():
            key = f"{prefix}{name}"
            keys.add(key)
            tp = getattr(field, "annotation", None)
            origin = getattr(tp, "__origin__", None)
            args: tuple[Any, ...] = (
                getattr(tp, "__args__", ()) if tp is not None else ()
            )
            nested: Any = None
            if origin is dict:
                nested = args[1] if len(args) > 1 else None
            elif origin in (list, tuple):
                nested = args[0] if args else None
            elif isinstance(tp, type):
                nested = tp
            nested_fields = (
                getattr(nested, "model_fields", None) if nested is not None else None
            )
            if isinstance(nested_fields, dict):
                walk(nested, f"{key}.")

    walk(Settings, "")
    return keys


def _normalize(segments: list[str]) -> str:
    return ".".join(segment for segment in segments if segment != "*")


def _schema_property_paths(node: dict[str, Any], segments: list[str]) -> set[str]:
    """Logical config-key paths addressed by the schema."""
    paths: set[str] = set()
    ref = node.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/$defs/"):
        node = SCHEMA["$defs"][ref.split("/")[-1]]
    props = node.get("properties")
    if isinstance(props, dict):
        for name, sub in props.items():
            new_segments = segments + [name]
            paths.add(_normalize(new_segments))
            paths |= _schema_property_paths(sub, new_segments)
    items = node.get("items")
    if isinstance(items, dict):
        paths |= _schema_property_paths(items, segments)
    ap = node.get("additionalProperties")
    if isinstance(ap, dict):
        paths |= _schema_property_paths(ap, segments + ["*"])
    return paths


def test_schema_covers_all_config_keys() -> None:
    """Every config model key is addressed by the schema and vice versa."""
    model_keys = _all_model_keys()
    schema_keys = _schema_property_paths(SCHEMA, [])
    assert model_keys == schema_keys, {
        "only_in_model": sorted(model_keys - schema_keys),
        "only_in_schema": sorted(schema_keys - model_keys),
    }


INVALID_CONFIGS = [
    {"server": {"shutdown_timeout_seconds": 0}},
    {"server": {"shutdown_timeout_seconds": -5}},
    {"server": {"port": "eight-hundred-eighty"}},
    {"negative_cache": {"ttl_seconds": -1}},
    {"negative_cache": {"max_entries": 0}},
    {"circuit_breaker": {"failure_threshold": 0}},
    {"circuit_breaker": {"cooldown_seconds": 0}},
    {"download": {"min_free_bytes": -1}},
    {"download": {"max_total_bytes": -1}},
    {"download": {"max_total_bytes": 1.5}},
    {"download": {"max_total_bytes": True}},
    {"download": {"orphan_max_age_seconds": -5}},
    {"lyrics": {"timeout_seconds": 0}},
    {"playlist_sync": {"interval_seconds": 0}},
    {"promote_min_rating": -1},
    {"promote_min_rating": 6},
    {"cache_ttl": -1},
    {"logging": {"level": "verbose"}},
    {"logging": {"format": "xml"}},
    {"logging": {"access_log": {"retention_days": 0}}},
    {"logging": {"access_log": {"retention_days": -1}}},
    {"logging": {"access_log": {"retention_days": 1.5}}},
    {"storage_mode": "temp"},
]


@pytest.mark.parametrize("invalid", INVALID_CONFIGS)
def test_invalid_configs_are_rejected(
    validator: Draft202012Validator, invalid: dict[str, Any]
) -> None:
    errors = list(validator.iter_errors(invalid))
    assert errors, f"expected {invalid!r} to be invalid"


VALID_CONFIGS = [
    {"server": {"shutdown_timeout_seconds": 0.001}},
    {"server": {"shutdown_timeout_seconds": 15.0}},
    {"negative_cache": {"ttl_seconds": 0}},
    {"negative_cache": {"max_entries": 1}},
    {"circuit_breaker": {"failure_threshold": 1}},
    {"circuit_breaker": {"cooldown_seconds": 0.5}},
    {"download": {"min_free_bytes": 0}},
    {"download": {"max_total_bytes": 0}},
    {"download": {"max_total_bytes": 1024}},
    {"download": {"orphan_max_age_seconds": 0}},
    {"lyrics": {"timeout_seconds": 0.001}},
    {"playlist_sync": {"interval_seconds": 1}},
    {"promote_min_rating": 0},
    {"promote_min_rating": 5},
    {"cache_ttl": 0},
    {"logging": {"level": "warn"}},
    {"logging": {"format": "console"}},
    {
        "logging": {
            "access_log": {
                "enabled": True,
                "dir": "/var/log/subshim",
                "retention_days": 1,
            }
        }
    },
    {"logging": {"access_log": {"retention_days": 14}}},
    {"storage_mode": "persist"},
    {"upstream_type": "local"},
    {"data_dir": "/data"},
]


@pytest.mark.parametrize("valid", VALID_CONFIGS)
def test_valid_configs_are_accepted(
    validator: Draft202012Validator, valid: dict[str, Any]
) -> None:
    errors = list(validator.iter_errors(valid))
    assert not errors, [error.message for error in errors]


def test_jsonschema_not_imported_by_runtime_code() -> None:
    """jsonschema must stay dev/test-only: no import in src/subshim."""
    src = ROOT / "src" / "subshim"
    for py_file in sorted(src.rglob("*.py")):
        text = py_file.read_text(encoding="utf-8")
        assert "import jsonschema" not in text, f"{py_file} imports jsonschema"
        assert "from jsonschema" not in text, f"{py_file} imports jsonschema"
