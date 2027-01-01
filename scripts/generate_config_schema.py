#!/usr/bin/env python3
"""Generate docs/config.schema.json from the subshim config model.

Dev-only tool. The schema is JSON Schema 2020-12 and describes every key of
the effective configuration (server, upstreams, clients, auth, storage,
logging, observability, path_templates, tagging, lyrics, negative_cache,
download, circuit_breaker, enrichment, subsonic, library, playlist_sync plus the flat
SUBSHIM_* fields), as implemented in src/subshim/core/config.py.

Run without arguments to (re)generate the committed schema:

    uv run python scripts/generate_config_schema.py

Run with --check to verify the committed schema is up to date with the
config model: exits 0 when in sync, exits 1 and prints a diff when it has
drifted. Wired into CI (.github/workflows/ci.yml, check job).

The output is deterministic: pydantic's model_json_schema() walks the model
in field declaration order, keys are emitted sorted, and the file is always
written with LF line endings, so the same model produces the same bytes on
Linux and Windows.
"""

from __future__ import annotations

import argparse
import difflib
import json
import sys
from pathlib import Path
from typing import Any, cast

from subshim.core.config import Settings

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "docs" / "config.schema.json"

SCHEMA_ID = "https://subshim.org/config.schema.json"
SCHEMA_DESCRIPTION = (
    "Subshim effective configuration schema, generated from the config model "
    "in src/subshim/core/config.py by scripts/generate_config_schema.py. "
    "Covers all config keys (server, upstreams, clients, auth, storage, "
    "logging, observability, path_templates, tagging, lyrics, negative_cache, "
    "download, circuit_breaker, enrichment, subsonic, library, playlist_sync) plus the "
    "flat SUBSHIM_* environment fields. Unknown keys are allowed (forward "
    "compat; they are warnings at load time, not errors). Regenerate with "
    "scripts/generate_config_schema.py after any config-model change."
)

# Numeric constraints enforced by pydantic validators in
# src/subshim/core/config.py, keyed by the absolute schema property path.
# The schema expresses them so documents the model rejects are rejected at
# validation time too.
NUMERIC_CONSTRAINTS: dict[tuple[str, ...], dict[str, Any]] = {
    ("server", "shutdown_timeout_seconds"): {"exclusiveMinimum": 0},
    ("negative_cache", "ttl_seconds"): {"minimum": 0},
    ("negative_cache", "max_entries"): {"minimum": 1},
    ("circuit_breaker", "failure_threshold"): {"minimum": 1},
    ("circuit_breaker", "cooldown_seconds"): {"exclusiveMinimum": 0},
    ("download", "min_free_bytes"): {"minimum": 0},
    ("download", "max_total_bytes"): {"minimum": 0},
    ("download", "orphan_max_age_seconds"): {"minimum": 0},
    ("lyrics", "timeout_seconds"): {"exclusiveMinimum": 0},
    ("lyrics", "miss_cache_ttl_seconds"): {"minimum": 0},
    ("lyrics", "miss_cache_max_entries"): {"minimum": 1},
    ("playlist_sync", "interval_seconds"): {"exclusiveMinimum": 0},
    ("promote_min_rating",): {"minimum": 0, "maximum": 5},
    ("cache_ttl",): {"minimum": 0},
    ("logging", "access_log", "retention_days"): {"minimum": 1},
    ("library", "quality_upgrade", "ttl_days"): {"minimum": 1},
    ("library", "quality_upgrade", "keep_original_days"): {"minimum": 0},
}

ENUM_CONSTRAINTS: dict[tuple[str, ...], list[str]] = {
    ("logging", "level"): [
        "trace",
        "debug",
        "info",
        "warning",
        "warn",
        "error",
        "critical",
    ],
    ("logging", "format"): ["json", "console"],
    ("library", "quality_upgrade", "match_mode"): ["exact", "exact+fallback"],
}

# Secret input fields: accepted at config load, masked everywhere they surface.
SECRET_FIELDS: set[tuple[str, ...]] = {
    ("upstreams", "password"),
    ("clients", "password"),
    ("upstream_pass",),
    ("client_pass",),
}


def build_schema() -> dict[str, Any]:
    """Build the JSON Schema 2020-12 document from the pydantic config model."""
    schema: dict[str, Any] = Settings.model_json_schema()
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = SCHEMA_ID
    schema["title"] = "Subshim configuration"
    schema["description"] = SCHEMA_DESCRIPTION
    schema.setdefault("type", "object")
    _apply_constraints(schema, (), schema)
    return schema


def _resolve(node: dict[str, Any], root: dict[str, Any]) -> dict[str, Any]:
    """Resolve a ``#/$defs/...`` reference to the referenced subschema."""
    ref = node.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/$defs/"):
        return cast("dict[str, Any]", root["$defs"][ref.split("/")[-1]])
    return node


def _apply_constraints(
    node: dict[str, Any], path: tuple[str, ...], root: dict[str, Any]
) -> None:
    """Recursively add forward-compat, enum, range and secret markers.

    ``node`` may be a ``{"$ref": ...}`` wrapper; all mutations happen on the
    resolved subschema so they land in ``$defs`` where the schema lives.
    """
    if not isinstance(node, dict):
        return
    resolved = _resolve(node, root)
    if resolved.get("type") == "object" or "properties" in resolved:
        existing_ap = resolved.get("additionalProperties")
        if existing_ap is None or existing_ap is False:
            # extra="ignore" on all settings models: unknown keys are allowed
            # (forward compat), so the schema permits them.
            resolved["additionalProperties"] = True
    props = resolved.get("properties")
    if isinstance(props, dict):
        for name, sub in props.items():
            absolute = path + (name,)
            sub_resolved = _resolve(sub, root) if isinstance(sub, dict) else sub
            if isinstance(sub_resolved, dict):
                constraints = NUMERIC_CONSTRAINTS.get(absolute)
                if constraints:
                    sub_resolved.update(constraints)
                enum_values = ENUM_CONSTRAINTS.get(absolute)
                if enum_values is not None:
                    sub_resolved["enum"] = enum_values
                if absolute in SECRET_FIELDS:
                    sub_resolved["writeOnly"] = True
            _apply_constraints(
                sub_resolved if isinstance(sub_resolved, dict) else sub,
                absolute,
                root,
            )
    items = resolved.get("items")
    if isinstance(items, dict):
        _apply_constraints(items, path, root)
    ap = resolved.get("additionalProperties")
    if isinstance(ap, dict):
        _apply_constraints(ap, path, root)


def format_schema(schema: dict[str, Any]) -> str:
    """Serialize the schema deterministically (sorted keys, LF endings)."""
    return json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _generated_bytes() -> bytes:
    return format_schema(build_schema()).encode("utf-8")


def write_schema(schema_path: Path = SCHEMA_PATH) -> bool:
    """Write the generated schema, only when content changed. True if written."""
    content = _generated_bytes()
    if schema_path.exists() and schema_path.read_bytes() == content:
        return False
    schema_path.write_bytes(content)
    return True


def _normalize_newlines(text: str) -> str:
    """Normalize line endings to LF for deterministic cross-platform comparison."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def check_schema(schema_path: Path = SCHEMA_PATH) -> tuple[bool, str]:
    """Return (in_sync, message) comparing the committed schema with generation."""
    generated = format_schema(build_schema())
    if schema_path.exists():
        committed = _normalize_newlines(schema_path.read_text(encoding="utf-8"))
        if committed == generated:
            return True, f"OK: {schema_path} is up to date with the config model"
        previous = committed.splitlines(keepends=True)
    else:
        previous = []
    generated_lines = generated.splitlines(keepends=True)
    diff = difflib.unified_diff(
        previous, generated_lines, f"a/{schema_path}", f"b/{schema_path}", lineterm=""
    )
    return False, "".join(diff)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify the committed schema is up to date; exit 1 on drift",
    )
    args = parser.parse_args(argv)

    if args.check:
        in_sync, message = check_schema()
        sys.stdout.write(message if message.endswith("\n") else message + "\n")
        if not in_sync:
            sys.stdout.write(
                "Regenerate with: uv run python scripts/generate_config_schema.py\n"
            )
        return 0 if in_sync else 1

    wrote = write_schema()
    if wrote:
        print(f"generated {SCHEMA_PATH.relative_to(ROOT)}")
    else:
        print(f"{SCHEMA_PATH.relative_to(ROOT)} is up to date")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
