#!/usr/bin/env python3
"""Deterministic guard: the frozen plugin_api v1.0 surface may not change
semver-breakingly without failing CI.

Surface definition (documented here, in the PR body, and in CI):

The compared frozen surface of plugin_api v1.0 (docs/plugin-api/CHANGELOG.md:18-34) is:

* ``MusicProvider`` abstract methods + signatures + ``PLUGIN_API_VERSION``
  (src/subshim/core/provider.py) — change requires an ADR under docs/adr/ and
  a ``PLUGIN_API_VERSION`` bump (existing rule, ADR-0016 / 4.5.5).
* ``ProviderFeature`` enum members (name + value).
* ``CAPABILITY_METHOD_MAP`` keys.
* ``SearchResult`` dataclass fields (name + annotation).
* ``Quality`` enum members (name + value).
* ``StreamHandle.__init__`` parameters (name + annotation).
* ``Track`` model fields (name + annotation, including inherited fields).

Any change to the strict surface (everything but the MusicProvider ABC rule)
fails CI outright — the v1.0 contract is frozen and a change to any of these
is semver-breaking.

The surface is extracted from the base commit and from the head commit with
the :mod:`ast` module (standard library only, no project imports, no network).

Usage (CI, pull_request, base sha from the event):

    python scripts/check_plugin_api.py --base ${{ github.event.pull_request.base.sha }}

Usage (local, default base = origin/main, head = HEAD):

    python scripts/check_plugin_api.py

Options:

    --base REF   base commit/branch to compare against (default: origin/main)
    --head REF   head commit/branch (default: HEAD)

Exit status: 0 on pass, 1 on failure.
"""

from __future__ import annotations

import argparse
import ast
import subprocess
import sys
from dataclasses import dataclass

PROVIDER_PATH = "src/subshim/core/provider.py"
MODELS_PATH = "src/subshim/core/models.py"
ADR_DIR = "docs/adr"
DEFAULT_BASE = "origin/main"

# A field/member entry: (name, annotation-or-value). Annotation/value may be
# missing (None) for enum members without an explicit value or untyped fields.
FieldPair = tuple[str, str | None]


@dataclass(frozen=True)
class MethodSignature:
    """Deterministic description of one abstract method's signature."""

    name: str
    args: str  # ast.unparse of the arguments node (kinds, defaults, annotations)
    returns: str | None


@dataclass(frozen=True)
class AbcSurface:
    """The compared surface of ``MusicProvider`` at one commit."""

    methods: frozenset[MethodSignature]
    plugin_api_version: str | None


@dataclass(frozen=True)
class FrozenSurface:
    """The compared frozen plugin_api v1.0 surface at one commit."""

    provider_feature_members: frozenset[FieldPair]
    capability_method_map_keys: frozenset[str]
    search_result_fields: frozenset[FieldPair]
    quality_members: frozenset[FieldPair]
    stream_handle_params: frozenset[FieldPair]
    track_fields: frozenset[FieldPair]


def _annotation(node: ast.AST | None) -> str | None:
    if node is None:
        return None
    return ast.unparse(node)


def _value(node: ast.AST | None) -> str | None:
    if node is None:
        return None
    return ast.unparse(node)


def _signature(func: ast.FunctionDef | ast.AsyncFunctionDef) -> MethodSignature:
    return MethodSignature(
        name=func.name,
        args=ast.unparse(func.args),
        returns=_annotation(func.returns),
    )


def _is_abstractmethod(decorator: ast.expr) -> bool:
    if isinstance(decorator, ast.Name):
        return decorator.id == "abstractmethod"
    if isinstance(decorator, ast.Attribute):
        return decorator.attr == "abstractmethod"
    return False


def extract_abc_surface(source: str) -> AbcSurface:
    """Parse ``provider.py`` source and return its ``MusicProvider`` ABC surface."""

    tree = ast.parse(source)

    methods: set[MethodSignature] = set()
    plugin_api_version: str | None = None

    # PLUGIN_API_VERSION is a module-level constant (frozen plugin API contract
    # version), not a class attribute.
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if (
                isinstance(target, ast.Name)
                and target.id == "PLUGIN_API_VERSION"
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            ):
                plugin_api_version = node.value.value

    # MusicProvider class body: abstract methods + signatures.
    for node in tree.body:
        if not isinstance(node, ast.ClassDef) or node.name != "MusicProvider":
            continue
        for item in node.body:
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if any(_is_abstractmethod(d) for d in item.decorator_list):
                    methods.add(_signature(item))
        break

    return AbcSurface(
        methods=frozenset[MethodSignature](methods),
        plugin_api_version=plugin_api_version,
    )


def _enum_members(tree: ast.Module, class_name: str) -> frozenset[FieldPair]:
    """Return {(name, value)} for the enum members of ``class_name``."""
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            members: set[FieldPair] = set()
            for item in node.body:
                if isinstance(item, ast.Assign):
                    for target in item.targets:
                        if isinstance(target, ast.Name):
                            members.add((target.id, _value(item.value)))
            return frozenset(members)
    return frozenset()


def _capability_method_map_keys(tree: ast.Module) -> frozenset[str]:
    """Return the feature names used as keys of ``CAPABILITY_METHOD_MAP``."""
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(
            node.value, ast.Dict
        ):
            targets: list[ast.AST] = []
            if isinstance(node, ast.Assign):
                targets = list(node.targets)
            else:
                targets = [node.target]
            for target in targets:
                if (
                    isinstance(target, ast.Name)
                    and target.id == "CAPABILITY_METHOD_MAP"
                ):
                    keys: set[str] = set()
                    for key in node.value.keys:
                        if isinstance(key, ast.Attribute):
                            keys.add(key.attr)
                        elif isinstance(key, ast.Name):
                            keys.add(key.id)
                    return frozenset(keys)
    return frozenset()


def _dataclass_fields(tree: ast.Module, class_name: str) -> frozenset[FieldPair]:
    """Return {(name, annotation)} for the AnnAssign fields of ``class_name``."""
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            fields: set[FieldPair] = set()
            for item in node.body:
                if isinstance(item, ast.AnnAssign) and isinstance(
                    item.target, ast.Name
                ):
                    fields.add((item.target.id, _annotation(item.annotation)))
            return frozenset(fields)
    return frozenset()


def _init_params(tree: ast.Module, class_name: str) -> frozenset[FieldPair]:
    """Return {(name, annotation)} for the ``__init__`` parameters of
    ``class_name`` (excluding ``self``)."""
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            for item in node.body:
                if (
                    isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and item.name == "__init__"
                ):
                    params: set[FieldPair] = set()
                    for arg in item.args.args[1:]:  # skip self
                        params.add((arg.arg, _annotation(arg.annotation)))
                    return frozenset(params)
    return frozenset()


def _class_nodes(tree: ast.Module) -> dict[str, ast.ClassDef]:
    return {node.name: node for node in tree.body if isinstance(node, ast.ClassDef)}


def _model_fields(tree: ast.Module, class_name: str) -> frozenset[FieldPair]:
    """Return {(name, annotation)} for the fields of ``class_name``, walking
    into base classes defined in the same source (covers pydantic inheritance)."""
    classes = _class_nodes(tree)
    fields: set[FieldPair] = set()
    seen: set[str] = set()

    def _collect(name: str) -> None:
        if name in seen or name not in classes:
            return
        seen.add(name)
        node = classes[name]
        for base in node.bases:
            base_name = base.id if isinstance(base, ast.Name) else None
            if base_name:
                _collect(base_name)
        for item in node.body:
            if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                fields.add((item.target.id, _annotation(item.annotation)))

    _collect(class_name)
    return frozenset(fields)


def extract_frozen_surface(provider_source: str, models_source: str) -> FrozenSurface:
    """Parse provider.py and models.py and return the frozen v1.0 surface."""
    provider_tree = ast.parse(provider_source)
    models_tree = ast.parse(models_source)

    return FrozenSurface(
        provider_feature_members=_enum_members(provider_tree, "ProviderFeature"),
        capability_method_map_keys=_capability_method_map_keys(provider_tree),
        search_result_fields=_dataclass_fields(provider_tree, "SearchResult"),
        quality_members=_enum_members(models_tree, "Quality"),
        stream_handle_params=_init_params(models_tree, "StreamHandle"),
        track_fields=_model_fields(models_tree, "Track"),
    )


def decide_abc(
    abc_changed: bool,
    adr_changed: bool,
    version_bumped: bool,
) -> tuple[bool, str]:
    """Pure decision logic for the MusicProvider ABC rule.

    Returns ``(passed, message)``. Independent of git and the filesystem so it
    can be unit-tested directly.
    """
    if not abc_changed:
        return True, "PASS: MusicProvider ABC surface unchanged vs base."

    missing: list[str] = []
    if not adr_changed:
        missing.append("an ADR file added or modified under docs/adr/")
    if not version_bumped:
        missing.append("PLUGIN_API_VERSION bumped in src/subshim/core/provider.py")

    if missing:
        lines = [
            "FAIL: MusicProvider ABC surface changed; required governance",
            "is missing:",
        ]
        lines.extend(f"  - {m}" for m in missing)
        lines.append(
            "Add an ADR under docs/adr/ and bump PLUGIN_API_VERSION per ADR-0016."
        )
        return False, "\n".join(lines)

    return True, "PASS: MusicProvider ABC surface changed with ADR + version bump."


def decide_frozen(
    strict_changes: dict[str, bool],
) -> tuple[bool, str]:
    """Pure decision logic for the strict frozen surface.

    ``strict_changes`` maps a surface component name to whether it changed.
    Any change fails outright (no ADR/version-bump escape).
    """
    changed = [name for name, did_change in strict_changes.items() if did_change]
    if not changed:
        return True, "PASS: frozen plugin_api v1.0 surface unchanged vs base."

    lines = [
        "FAIL: frozen plugin_api v1.0 surface changed (semver-breaking):",
    ]
    lines.extend(f"  - {name}" for name in changed)
    lines.append(
        "The v1.0 contract is frozen; revert the surface change (no ADR/version-bump "
        "escape applies to the strict surface)."
    )
    return False, "\n".join(lines)


def _run(args: list[str]) -> str:
    result = subprocess.run(args, check=True, capture_output=True, text=True)  # noqa: S603
    return result.stdout


def _file_at_ref(ref: str, path: str) -> str:
    return _run(["git", "show", f"{ref}:{path}"])


def _changed_files(base: str, head: str, subdir: str) -> list[tuple[str, str]]:
    """Return [(status, path)] for files changed under subdir between base and head."""
    output = _run(["git", "diff", base, head, "--name-status", "--", subdir])
    changes: list[tuple[str, str]] = []
    for line in output.splitlines():
        if not line:
            continue
        parts = line.split("\t")
        changes.append((parts[0], parts[-1]))
    return changes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Guard: frozen plugin_api v1.0 surface may not change semver-breakingly."
        ),
    )
    parser.add_argument(
        "--base",
        default=DEFAULT_BASE,
        help="base commit/branch (default: origin/main)",
    )
    parser.add_argument("--head", default="HEAD", help="head commit/branch")
    args = parser.parse_args(argv)

    base_provider = _file_at_ref(args.base, PROVIDER_PATH)
    head_provider = _file_at_ref(args.head, PROVIDER_PATH)
    base_models = _file_at_ref(args.base, MODELS_PATH)
    head_models = _file_at_ref(args.head, MODELS_PATH)

    base_abc = extract_abc_surface(base_provider)
    head_abc = extract_abc_surface(head_provider)
    abc_changed = base_abc.methods != head_abc.methods

    base_frozen = extract_frozen_surface(base_provider, base_models)
    head_frozen = extract_frozen_surface(head_provider, head_models)
    strict_changes = {
        "ProviderFeature members": base_frozen.provider_feature_members
        != head_frozen.provider_feature_members,
        "CAPABILITY_METHOD_MAP keys": base_frozen.capability_method_map_keys
        != head_frozen.capability_method_map_keys,
        "SearchResult fields": base_frozen.search_result_fields
        != head_frozen.search_result_fields,
        "Quality members": base_frozen.quality_members != head_frozen.quality_members,
        "StreamHandle.__init__ params": base_frozen.stream_handle_params
        != head_frozen.stream_handle_params,
        "Track fields": base_frozen.track_fields != head_frozen.track_fields,
    }

    passed_abc, message_abc = decide_abc(
        abc_changed=abc_changed,
        adr_changed=any(
            status in ("A", "M")
            for status, _ in _changed_files(args.base, args.head, ADR_DIR)
        ),
        version_bumped=base_abc.plugin_api_version != head_abc.plugin_api_version,
    )
    passed_frozen, message_frozen = decide_frozen(strict_changes)

    passed = passed_abc and passed_frozen
    message = "\n".join(m for m in (message_abc, message_frozen) if m)
    print(message)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
