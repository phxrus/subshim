"""Synchronise plugin packages declared in a manifest into a target directory.

``subshim plugins sync`` reads ``plugins.yaml`` (a ``plugins`` list of exact
PEP 508 pins), installs the plugin packages into a staging directory with the
system ``python -m pip``, resolves their shared dependencies against the core
environment and constraints, validates the result and only then swaps the
staging directory into place.

The module deliberately has no runtime dependency on ``packaging`` (the image
has no such dependency); the small PEP 440/508 helpers below cover the
version/specifier/marker syntax needed by the manifest and ``Requires-Dist``
metadata.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import yaml

PLUGINS_DIR_ENV = "SUBSHIM_PLUGINS_DIR"
DEFAULT_MANIFEST_PATH = Path("/config/plugins.yaml")
DEFAULT_CONSTRAINTS_PATH = Path("/app/constraints.txt")
STATE_FILENAME = ".plugins-state.json"
STATE_SCHEMA_VERSION = 1
CORE_DIST_NAME = "subshim"

PipRunner = Callable[[list[str]], None]


class PluginSyncError(RuntimeError):
    """Raised for manifest, dependency, pip or validation failures."""


def normalize_name(name: str) -> str:
    """Normalise a distribution/package name per PEP 503."""
    return re.sub(r"[-_.]+", "-", name.strip()).lower()


# ---------------------------------------------------------------------------
# PEP 440 versions and specifiers
# ---------------------------------------------------------------------------

_VERSION_RE = re.compile(
    r"""
    ^\s*v?
    (?:(?P<epoch>[0-9]+)!)?
    (?P<release>[0-9]+(?:\.[0-9]+)*)
    (?P<pre>[-_.]?(?P<pre_l>alpha|beta|preview|pre|rc|a|b|c)[-_.]?(?P<pre_n>[0-9]+)?)?
    (?P<post>(?:-(?P<post_n1>[0-9]+))|(?:[-_.]?(?:post|rev|r)[-_.]?(?P<post_n2>[0-9]+)?))?
    (?P<dev>[-_.]?dev[-_.]?(?P<dev_n>[0-9]+)?)?
    (?:\+(?P<local>[a-z0-9]+(?:[-_.][a-z0-9]+)*))?
    \s*$
    """,
    re.IGNORECASE | re.VERBOSE,
)

_PRE_RANK = {
    "a": 0,
    "alpha": 0,
    "b": 1,
    "beta": 1,
    "c": 2,
    "rc": 2,
    "pre": 2,
    "preview": 2,
}

VersionKey = tuple[
    int,
    tuple[int, ...],
    tuple[object, ...],
    tuple[object, ...],
    tuple[object, ...],
    tuple[object, ...],
]


class Version:
    """Minimal PEP 440 version with ordering and equality."""

    __slots__ = ("epoch", "local", "release", "_key", "text")

    def __init__(self, text: str) -> None:
        raw = text.strip()
        match = _VERSION_RE.match(raw)
        if match is None:
            raise ValueError(f"invalid version: {text!r}")
        self.text = raw
        self.epoch = int(match.group("epoch") or 0)
        self.release = tuple(int(part) for part in match.group("release").split("."))

        pre_l = match.group("pre_l")
        pre_n = int(match.group("pre_n") or 0)
        post_n1 = match.group("post_n1")
        post_n2 = match.group("post_n2")
        has_post = match.group("post") is not None
        post_n = int(post_n1) if post_n1 is not None else int(post_n2 or 0)
        dev_n = int(match.group("dev_n") or 0)
        has_dev = match.group("dev") is not None
        local_text = match.group("local")
        self.local: tuple[int | str, ...] | None = (
            tuple(
                int(part) if part.isdigit() else part.lower()
                for part in re.split(r"[-_.]", local_text)
            )
            if local_text is not None
            else None
        )

        release_trimmed = self.release
        while len(release_trimmed) > 1 and release_trimmed[-1] == 0:
            release_trimmed = release_trimmed[:-1]

        if pre_l is not None:
            pre_key: tuple[object, ...] = (1, _PRE_RANK[pre_l.lower()], pre_n)
        elif not has_post and has_dev:
            pre_key = (0,)
        else:
            pre_key = (2,)
        post_key: tuple[object, ...] = (1, post_n) if has_post else (0,)
        dev_key: tuple[object, ...] = (0, dev_n) if has_dev else (1,)
        if self.local is None:
            local_key: tuple[object, ...] = (0,)
        else:
            segments: list[tuple[int, object]] = []
            for part in self.local:
                if isinstance(part, int):
                    segments.append((1, part))
                else:
                    segments.append((0, part))
            local_key = (1, tuple(segments))
        self._key: VersionKey = (
            self.epoch,
            release_trimmed,
            pre_key,
            post_key,
            dev_key,
            local_key,
        )

    @property
    def public_key(self) -> tuple[object, ...]:
        """Comparison key without the local version label."""
        return self._key[:5]

    @property
    def key(self) -> VersionKey:
        """Full comparison key."""
        return self._key

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return self._key == other._key

    def __lt__(self, other: Version) -> bool:
        return self._key < other._key

    def __le__(self, other: Version) -> bool:
        return self._key <= other._key

    def __gt__(self, other: Version) -> bool:
        return self._key > other._key

    def __ge__(self, other: Version) -> bool:
        return self._key >= other._key

    def __hash__(self) -> int:
        return hash(self._key)

    def __repr__(self) -> str:
        return f"Version({self.text!r})"

    def __str__(self) -> str:
        return self.text


_CLAUSE_RE = re.compile(r"^(===|==|!=|~=|>=|<=|>|<)\s*(.+)$")


@dataclass(frozen=True)
class SpecifierClause:
    """One version specifier clause such as ``>=1.0`` or ``==1.2.*``."""

    op: str
    version_text: str
    version: Version | None
    prefix: tuple[int, tuple[int, ...]] | None = None


@dataclass(frozen=True)
class Specifier:
    """Conjunction of version specifier clauses (empty matches anything)."""

    clauses: tuple[SpecifierClause, ...]

    @classmethod
    def parse(cls, text: str) -> Specifier:
        """Parse a comma-separated PEP 440 specifier set."""
        stripped = text.strip()
        if not stripped:
            return cls(())
        clauses: list[SpecifierClause] = []
        for raw_part in stripped.split(","):
            part = raw_part.strip()
            if not part:
                raise ValueError(f"empty clause in specifier {text!r}")
            match = _CLAUSE_RE.match(part)
            if match is None:
                raise ValueError(f"invalid specifier clause {part!r}")
            op = match.group(1)
            version_text = match.group(2).strip()
            if any(char.isspace() for char in version_text):
                raise ValueError(f"invalid version in specifier {part!r}")
            if op == "===":
                clauses.append(SpecifierClause(op, version_text, None))
                continue
            if version_text.endswith(".*"):
                if op not in ("==", "!="):
                    raise ValueError(f"wildcard is only valid with ==/!=: {part!r}")
                base = Version(version_text[:-2])
                clauses.append(
                    SpecifierClause(
                        op,
                        version_text,
                        base,
                        (base.epoch, base.release),
                    )
                )
                continue
            if "*" in version_text:
                raise ValueError(f"invalid wildcard in specifier {part!r}")
            version = Version(version_text)
            if op == "~=" and len(version.release) < 2:
                raise ValueError(f"~= requires at least two release segments: {part!r}")
            clauses.append(SpecifierClause(op, version_text, version))
        return cls(tuple(clauses))

    def contains(self, version: Version) -> bool:
        """Return True when ``version`` satisfies every clause."""
        return all(_clause_contains(clause, version) for clause in self.clauses)

    def __str__(self) -> str:
        return ",".join(f"{c.op}{c.version_text}" for c in self.clauses)


def _same_public_version(candidate: Version, spec_version: Version) -> bool:
    if spec_version.local is None:
        return candidate.public_key == spec_version.public_key
    return candidate == spec_version


def _prefix_matches(
    version: Version, epoch: int, release_prefix: tuple[int, ...]
) -> bool:
    return (
        version.epoch == epoch
        and len(version.release) >= len(release_prefix)
        and version.release[: len(release_prefix)] == release_prefix
    )


def _clause_contains(clause: SpecifierClause, version: Version) -> bool:
    op = clause.op
    if op == "===":
        return version.text.lower() == clause.version_text.lower()
    if clause.prefix is not None:
        epoch, release_prefix = clause.prefix
        matched = _prefix_matches(version, epoch, release_prefix)
        return matched if op == "==" else not matched
    spec_version = clause.version
    if spec_version is None:  # pragma: no cover - defensive, parser guarantees it
        raise PluginSyncError(f"invalid specifier {clause.version_text!r}")
    if op == "==":
        return _same_public_version(version, spec_version)
    if op == "!=":
        return not _same_public_version(version, spec_version)
    if op == ">=":
        return version >= spec_version
    if op == "<=":
        return version <= spec_version
    if op == ">":
        return version > spec_version
    if op == "<":
        return version < spec_version
    if op == "~=":
        if version < spec_version or version.epoch != spec_version.epoch:
            return False
        prefix = spec_version.release[:-1]
        return (
            len(version.release) >= len(prefix)
            and version.release[: len(prefix)] == prefix
        )
    raise PluginSyncError(f"unsupported specifier operator {op!r}")


# ---------------------------------------------------------------------------
# PEP 508 requirements and environment markers
# ---------------------------------------------------------------------------

_NAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?$")
_REQUIREMENT_RE = re.compile(
    r"^(?P<name>[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)"
    r"\s*(?:\[(?P<extras>[^\]]*)\])?\s*(?P<rest>.*)$"
)

_MARKER_TOKEN_RE = re.compile(
    r"\(|\)|===|==|!=|<=|>=|~=|<|>|'[^']*'|\"[^\"]*\"|[A-Za-z_][A-Za-z0-9_.]*"
)

_MARKER_VARS = frozenset(
    {
        "python_version",
        "python_full_version",
        "os_name",
        "sys_platform",
        "platform_release",
        "platform_system",
        "platform_version",
        "platform_machine",
        "platform_python_implementation",
        "implementation_name",
        "implementation_version",
        "extra",
    }
)
_VERSION_MARKER_VARS = frozenset(
    {
        "python_version",
        "python_full_version",
        "implementation_version",
    }
)


@dataclass(frozen=True)
class _Token:
    kind: str
    value: str


@dataclass(frozen=True)
class _MarkerCompare:
    left: tuple[str, str]
    op: str
    right: tuple[str, str]


@dataclass(frozen=True)
class _MarkerAnd:
    parts: tuple[object, ...]


@dataclass(frozen=True)
class _MarkerOr:
    parts: tuple[object, ...]


_Marker = _MarkerCompare | _MarkerAnd | _MarkerOr


def _tokenize_marker(text: str) -> list[_Token]:
    tokens: list[_Token] = []
    pos = 0
    while pos < len(text):
        while pos < len(text) and text[pos].isspace():
            pos += 1
        if pos >= len(text):
            break
        match = _MARKER_TOKEN_RE.match(text, pos)
        if match is None:
            raise PluginSyncError(
                f"invalid environment marker {text!r} near {text[pos:]!r}"
            )
        piece = match.group(0)
        pos = match.end()
        if piece == "(":
            tokens.append(_Token("lparen", piece))
        elif piece == ")":
            tokens.append(_Token("rparen", piece))
        elif piece[0] in "'\"":
            tokens.append(_Token("str", piece[1:-1]))
        elif piece[0].isalpha() or piece[0] == "_":
            tokens.append(_Token("word", piece))
        else:
            tokens.append(_Token("op", piece))
    return tokens


class _MarkerParser:
    def __init__(self, text: str) -> None:
        self.text = text
        self.tokens = _tokenize_marker(text)
        self.pos = 0

    def parse(self) -> _Marker:
        if not self.tokens:
            raise PluginSyncError(f"empty environment marker {self.text!r}")
        node = self._parse_or()
        if self.pos != len(self.tokens):
            raise PluginSyncError(
                f"invalid environment marker {self.text!r}: unexpected token "
                f"{self.tokens[self.pos].value!r}"
            )
        return node

    def _peek(self) -> _Token | None:
        if self.pos >= len(self.tokens):
            return None
        return self.tokens[self.pos]

    def _take(self) -> _Token:
        token = self._peek()
        if token is None:
            raise PluginSyncError(
                f"invalid environment marker {self.text!r}: unexpected end"
            )
        self.pos += 1
        return token

    def _accept_word(self, word: str) -> bool:
        token = self._peek()
        if token is not None and token.kind == "word" and token.value == word:
            self.pos += 1
            return True
        return False

    def _parse_or(self) -> _Marker:
        parts = [self._parse_and()]
        while self._accept_word("or"):
            parts.append(self._parse_and())
        if len(parts) == 1:
            return parts[0]
        return _MarkerOr(tuple(parts))

    def _parse_and(self) -> _Marker:
        parts = [self._parse_atom()]
        while self._accept_word("and"):
            parts.append(self._parse_atom())
        if len(parts) == 1:
            return parts[0]
        return _MarkerAnd(tuple(parts))

    def _parse_atom(self) -> _Marker:
        token = self._peek()
        if token is not None and token.kind == "lparen":
            self._take()
            node = self._parse_or()
            closing = self._take()
            if closing.kind != "rparen":
                raise PluginSyncError(
                    f"invalid environment marker {self.text!r}: expected ')'"
                )
            return node
        return self._parse_compare()

    def _parse_compare(self) -> _Marker:
        left = self._parse_operand()
        operator = self._parse_operator()
        right = self._parse_operand()
        return _MarkerCompare(left, operator, right)

    def _parse_operand(self) -> tuple[str, str]:
        token = self._take()
        if token.kind == "str":
            return ("value", token.value)
        if token.kind == "word":
            if token.value not in _MARKER_VARS:
                raise PluginSyncError(
                    f"invalid environment marker {self.text!r}: unknown variable "
                    f"{token.value!r}"
                )
            return ("var", token.value)
        raise PluginSyncError(
            f"invalid environment marker {self.text!r}: expected operand, got "
            f"{token.value!r}"
        )

    def _parse_operator(self) -> str:
        token = self._take()
        if token.kind == "op":
            return token.value
        if token.kind == "word" and token.value == "in":
            return "in"
        if token.kind == "word" and token.value == "not":
            following = self._take()
            if following.kind == "word" and following.value == "in":
                return "not in"
            raise PluginSyncError(
                f"invalid environment marker {self.text!r}: expected 'in' after 'not'"
            )
        raise PluginSyncError(
            f"invalid environment marker {self.text!r}: expected operator, got "
            f"{token.value!r}"
        )


def _format_version_info(info: Any) -> str:
    return ".".join(str(part) for part in tuple(info)[:3])


def _marker_env(extra: str) -> dict[str, str]:
    return {
        "python_version": f"{sys.version_info.major}.{sys.version_info.minor}",
        "python_full_version": platform.python_version(),
        "os_name": os.name,
        "sys_platform": sys.platform,
        "platform_release": platform.release(),
        "platform_system": platform.system(),
        "platform_version": platform.version(),
        "platform_machine": platform.machine(),
        "platform_python_implementation": platform.python_implementation(),
        "implementation_name": sys.implementation.name,
        "implementation_version": _format_version_info(sys.implementation.version),
        "extra": extra,
    }


def _flip_operator(op: str) -> str:
    return {
        ">": "<",
        "<": ">",
        ">=": "<=",
        "<=": ">=",
    }.get(op, op)


def _compare_marker_values(
    left: str,
    op: str,
    right: str,
    left_operand: tuple[str, str],
    right_operand: tuple[str, str],
) -> bool:
    if left_operand == ("var", "extra") or right_operand == ("var", "extra"):
        left = normalize_name(left) if left else ""
        right = normalize_name(right) if right else ""
    if op == "in":
        return left in right
    if op == "not in":
        return left not in right

    versionish = (
        left_operand[0] == "var" and left_operand[1] in _VERSION_MARKER_VARS
    ) or (right_operand[0] == "var" and right_operand[1] in _VERSION_MARKER_VARS)
    if versionish:
        if left_operand[0] != "var":
            return _compare_versions(Version(right), _flip_operator(op), Version(left))
        return _compare_versions(Version(left), op, Version(right))
    if op in ("==", "==="):
        return left == right
    if op == "!=":
        return left != right
    if op == ">=":
        return left >= right
    if op == "<=":
        return left <= right
    if op == ">":
        return left > right
    if op == "<":
        return left < right
    raise PluginSyncError(f"unsupported marker operator {op!r}")


def _compare_versions(left: Version, op: str, right: Version) -> bool:
    if op == "==":
        return left == right
    if op == "===":
        return left.text.lower() == right.text.lower()
    if op == "!=":
        return left != right
    if op == ">=":
        return left >= right
    if op == "<=":
        return left <= right
    if op == ">":
        return left > right
    if op == "<":
        return left < right
    if op == "~=":
        if len(right.release) < 2:
            raise PluginSyncError(
                f"~= requires at least two release segments: {right.text!r}"
            )
        return _clause_contains(SpecifierClause("~=", right.text, right), left)
    raise PluginSyncError(f"unsupported marker operator {op!r}")


def _eval_marker(node: _Marker, env: Mapping[str, str]) -> bool:
    if isinstance(node, _MarkerAnd):
        return all(_eval_marker(cast(_Marker, part), env) for part in node.parts)
    if isinstance(node, _MarkerOr):
        return any(_eval_marker(cast(_Marker, part), env) for part in node.parts)
    left_operand = node.left
    right_operand = node.right
    left = env[left_operand[1]] if left_operand[0] == "var" else left_operand[1]
    right = env[right_operand[1]] if right_operand[0] == "var" else right_operand[1]
    try:
        return _compare_marker_values(left, node.op, right, left_operand, right_operand)
    except ValueError as exc:
        raise PluginSyncError(
            f"invalid version in environment marker: {left!r} {node.op} {right!r}"
        ) from exc


def marker_matches(marker: _Marker | None, extras: frozenset[str] | set[str]) -> bool:
    """Evaluate a parsed marker, considering requested extras."""
    if marker is None:
        return True
    candidates = sorted(extras) if extras else [""]
    return any(_eval_marker(marker, _marker_env(extra)) for extra in candidates)


@dataclass(frozen=True)
class Requirement:
    """A parsed PEP 508 requirement with normalised name."""

    name: str
    original_name: str
    extras: frozenset[str]
    specifier: Specifier
    marker: _Marker | None
    raw: str


def parse_requirement(text: str) -> Requirement:
    """Parse a PEP 508 requirement string."""
    raw = text.strip()
    if not raw:
        raise PluginSyncError("empty requirement")
    main, sep, marker_text = raw.partition(";")
    main = main.strip()
    marker: _Marker | None = None
    if sep:
        marker = _MarkerParser(marker_text.strip()).parse()
    match = _REQUIREMENT_RE.match(main)
    if match is None:
        raise PluginSyncError(f"invalid requirement {raw!r}")
    original_name = match.group("name")
    if not _NAME_RE.match(original_name):
        raise PluginSyncError(f"invalid requirement name in {raw!r}")
    name = normalize_name(original_name)
    extras_raw = match.group("extras")
    extras: set[str] = set()
    if extras_raw is not None:
        if not extras_raw.strip():
            raise PluginSyncError(f"empty extras in requirement {raw!r}")
        for part in extras_raw.split(","):
            extra = part.strip()
            if not _NAME_RE.match(extra):
                raise PluginSyncError(f"invalid extra {extra!r} in {raw!r}")
            extras.add(normalize_name(extra))
    rest = match.group("rest").strip()
    if rest.startswith("@"):
        raise PluginSyncError(f"direct reference requirements are unsupported: {raw!r}")
    if rest.startswith("("):
        if not rest.endswith(")"):
            raise PluginSyncError(f"invalid requirement {raw!r}")
        rest = rest[1:-1].strip()
    elif "(" in rest or ")" in rest:
        raise PluginSyncError(f"invalid requirement {raw!r}")
    try:
        specifier = Specifier.parse(rest)
    except ValueError as exc:
        raise PluginSyncError(f"invalid requirement {raw!r}: {exc}") from exc
    return Requirement(
        name=name,
        original_name=original_name,
        extras=frozenset(extras),
        specifier=specifier,
        marker=marker,
        raw=raw,
    )


# ---------------------------------------------------------------------------
# Manifest
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PinnedPlugin:
    """One exact-pinned plugin entry from plugins.yaml."""

    name: str
    original_name: str
    version_text: str
    version: Version
    raw: str


@dataclass(frozen=True)
class Manifest:
    """Parsed manifest with its raw-bytes SHA-256."""

    plugins: tuple[PinnedPlugin, ...]
    sha256: str


def parse_manifest(path: Path) -> Manifest:
    """Read and validate a plugins manifest without touching any target."""
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise PluginSyncError(f"cannot read manifest {path}: {exc}") from exc
    digest = hashlib.sha256(data).hexdigest()
    try:
        document = yaml.safe_load(data.decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        raise PluginSyncError(f"invalid manifest {path}: {exc}") from exc
    if not isinstance(document, dict):
        raise PluginSyncError(
            f"invalid manifest {path}: expected a mapping with a 'plugins' list"
        )
    unknown = sorted(str(key) for key in document if key != "plugins")
    if unknown:
        raise PluginSyncError(
            f"invalid manifest {path}: unknown key(s) {', '.join(unknown)}; "
            "only 'plugins' is allowed"
        )
    if "plugins" not in document:
        raise PluginSyncError(
            f"invalid manifest {path}: missing required 'plugins' list"
        )
    entries = document["plugins"]
    if not isinstance(entries, list):
        raise PluginSyncError(
            f"invalid manifest {path}: 'plugins' must be a list of exact-pinned "
            "requirements"
        )
    plugins: list[PinnedPlugin] = []
    seen: set[str] = set()
    for index, entry in enumerate(entries):
        if not isinstance(entry, str) or not entry.strip():
            raise PluginSyncError(
                f"invalid manifest {path}: plugins[{index}] must be a non-empty "
                "requirement string"
            )
        try:
            req = parse_requirement(entry)
        except PluginSyncError as exc:
            raise PluginSyncError(
                f"invalid manifest {path}: plugins[{index}]: {exc}"
            ) from exc
        if req.marker is not None or req.extras:
            raise PluginSyncError(
                f"invalid manifest {path}: plugins[{index}] {entry.strip()!r} "
                "must be an exact pin 'name==version' without extras or markers"
            )
        clauses = req.specifier.clauses
        if len(clauses) != 1 or clauses[0].op != "==" or clauses[0].prefix is not None:
            raise PluginSyncError(
                f"invalid manifest {path}: plugins[{index}] {entry.strip()!r} "
                "must be an exact pin 'name==version'"
            )
        pinned = clauses[0].version
        if pinned is None:  # pragma: no cover - exact == always has a version
            raise PluginSyncError(
                f"invalid manifest {path}: plugins[{index}] has no version"
            )
        if req.name == CORE_DIST_NAME:
            raise PluginSyncError(
                f"invalid manifest {path}: plugins[{index}] must not list the "
                "core 'subshim' package"
            )
        if req.name in seen:
            raise PluginSyncError(
                f"invalid manifest {path}: duplicate plugin {req.name!r}"
            )
        seen.add(req.name)
        plugins.append(
            PinnedPlugin(
                name=req.name,
                original_name=req.original_name,
                version_text=clauses[0].version_text,
                version=pinned,
                raw=f"{req.original_name}=={clauses[0].version_text}",
            )
        )
    return Manifest(plugins=tuple(plugins), sha256=digest)


# ---------------------------------------------------------------------------
# Installed distributions, constraints and core metadata
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class InstalledDist:
    """Metadata of one installed distribution in a target/staging directory."""

    name: str
    version_text: str
    version: Version
    requires: tuple[str, ...]


def _scan_distributions(directory: Path) -> dict[str, InstalledDist]:
    if not directory.is_dir():
        return {}
    try:
        entries = sorted(directory.iterdir(), key=lambda entry: entry.name)
    except OSError as exc:
        raise PluginSyncError(
            f"cannot scan distributions under {directory}: {exc}"
        ) from exc
    result: dict[str, InstalledDist] = {}
    for entry in entries:
        if not entry.name.endswith((".dist-info", ".egg-info")):
            continue
        if not entry.is_dir():
            continue
        # Read the metadata path directly instead of importlib.metadata's
        # path finder: FastPath caches directory mtimes and can miss freshly
        # staged dist-info directories within the same mtime tick.
        dist = importlib.metadata.Distribution.at(entry)
        metadata = dist.metadata
        raw_name = metadata.get("Name") if metadata is not None else None
        raw_version = metadata.get("Version") if metadata is not None else None
        if not raw_name or not raw_version:
            continue
        try:
            version = Version(raw_version)
        except ValueError as exc:
            raise PluginSyncError(
                f"invalid version {raw_version!r} in distribution {raw_name!r} "
                f"under {directory}"
            ) from exc
        result[normalize_name(raw_name)] = InstalledDist(
            name=normalize_name(raw_name),
            version_text=raw_version,
            version=version,
            requires=tuple(dist.requires or ()),
        )
    return result


@dataclass(frozen=True)
class Constraint:
    """One parsed constraints line."""

    raw: str
    specifier: Specifier
    pinned: Version | None
    pinned_text: str | None


def _load_constraints(path: Path | None) -> dict[str, Constraint]:
    if path is None or not path.is_file():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PluginSyncError(f"cannot read constraints file {path}: {exc}") from exc
    constraints: dict[str, Constraint] = {}
    for lineno, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.split("#", 1)[0].strip()
        if line.endswith("\\"):
            line = line[:-1].rstrip()
        if not line or line.startswith("-"):
            continue
        # Accept pip constraints lines carrying trailing hash options.
        line = re.split(r"\s+--hash=", line, maxsplit=1)[0].strip()
        if not line:
            continue
        try:
            req = parse_requirement(line)
        except PluginSyncError as exc:
            raise PluginSyncError(
                f"invalid constraints line {lineno} in {path}: {exc}"
            ) from exc
        if req.marker is not None and not marker_matches(req.marker, frozenset()):
            continue
        clauses = req.specifier.clauses
        pinned: Version | None = None
        pinned_text: str | None = None
        if len(clauses) == 1 and clauses[0].op == "==" and clauses[0].prefix is None:
            pinned = clauses[0].version
            pinned_text = clauses[0].version_text
        constraints[req.name] = Constraint(
            raw=line,
            specifier=req.specifier,
            pinned=pinned,
            pinned_text=pinned_text,
        )
    return constraints


def _is_within(path: Path, base: Path) -> bool:
    try:
        path.resolve().relative_to(base.resolve())
        return True
    except ValueError:
        return False


def _installed_core_versions(target: Path) -> dict[str, Version]:
    versions: dict[str, Version] = {}
    for dist in importlib.metadata.distributions():
        metadata = dist.metadata
        raw_name = metadata.get("Name") if metadata is not None else None
        raw_version = metadata.get("Version") if metadata is not None else None
        if not raw_name or not raw_version:
            continue
        dist_path = getattr(dist, "_path", None)
        if isinstance(dist_path, Path) and _is_within(dist_path, target):
            continue
        try:
            versions[normalize_name(raw_name)] = Version(raw_version)
        except ValueError:
            continue
    return versions


def _injected_core_versions(
    versions: Mapping[str, str],
) -> dict[str, Version]:
    parsed: dict[str, Version] = {}
    for raw_name, raw_version in versions.items():
        try:
            parsed[normalize_name(raw_name)] = Version(raw_version)
        except ValueError as exc:
            raise PluginSyncError(
                f"invalid core version {raw_version!r} for {raw_name!r}"
            ) from exc
    return parsed


# ---------------------------------------------------------------------------
# Pip runner and Python resolution
# ---------------------------------------------------------------------------


def resolve_pip_python() -> str:
    """Return the interpreter that provides ``python -m pip``.

    The container runs ``subshim`` from the uv virtualenv ``/app/.venv`` which
    does not ship pip; the base ``python:3.12-slim`` interpreter in
    ``sys.base_prefix`` does. Outside a virtualenv the running interpreter is
    used directly.
    """
    base = Path(sys.base_prefix)
    if sys.platform == "win32":
        candidates = [
            base / "python.exe",
            base / "Scripts" / "python.exe",
            Path(sys.executable),
        ]
    else:
        candidates = [
            base / "bin" / "python3",
            base / "bin" / "python",
            Path(sys.executable),
        ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return sys.executable


_URL_CREDENTIALS_RE = re.compile(r"(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*://)[^/@\s]+@")


def _sanitize_pip_output(text: str) -> str:
    masked = _URL_CREDENTIALS_RE.sub(r"\g<scheme>***@", text)
    lines = masked.splitlines()
    tail = "\n".join(lines[-10:])
    return tail[:2000]


def _default_runner(command: list[str]) -> None:
    completed = subprocess.run(  # noqa: S603 - fixed argv list, no shell
        command,
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        output = (completed.stderr or completed.stdout or "").strip()
        detail = _sanitize_pip_output(output)
        suffix = f": {detail}" if detail else ""
        raise PluginSyncError(f"pip failed (exit {completed.returncode}){suffix}")


def _run_pip(runner: PipRunner, python: str, args: list[str]) -> None:
    command = [python, "-m", "pip", *args]
    try:
        runner(command)
    except PluginSyncError:
        raise
    except OSError as exc:
        raise PluginSyncError(f"cannot run pip: {exc}") from exc


def _pip_requirement(req: Requirement) -> str:
    """Render a requirement for pip without markers/extras already resolved."""
    return f"{req.name}{req.specifier}"


def _pip_install_args(
    staging: Path,
    requirements: Sequence[str],
    *,
    constraints_path: Path | None,
) -> list[str]:
    args = [
        "install",
        "--disable-pip-version-check",
        "--no-input",
        "--no-warn-script-location",
        "--no-deps",
        "--target",
        str(staging),
    ]
    if constraints_path is not None and constraints_path.is_file():
        args.extend(["--constraint", str(constraints_path)])
    args.extend(requirements)
    return args


# ---------------------------------------------------------------------------
# State, validation and commit
# ---------------------------------------------------------------------------


def _subshim_entries(directory: Path, dists: Mapping[str, InstalledDist]) -> list[str]:
    entries: set[str] = set()
    if CORE_DIST_NAME in dists:
        entries.add(CORE_DIST_NAME)
    if directory.is_dir():
        for entry in directory.iterdir():
            lower = entry.name.lower()
            if (
                lower == "subshim"
                or lower.startswith("subshim.")
                or (lower.startswith("subshim-") and lower.endswith(".dist-info"))
            ):
                entries.add(entry.name)
    return sorted(entries)


def _assert_no_subshim(directory: Path, dists: Mapping[str, InstalledDist]) -> None:
    entries = _subshim_entries(directory, dists)
    if entries:
        raise PluginSyncError(
            "plugins target must not contain the core 'subshim' package: "
            + ", ".join(entries)
        )


def _state_path(target: Path) -> Path:
    return target / STATE_FILENAME


def _read_state(target: Path) -> dict[str, Any] | None:
    state_path = _state_path(target)
    if not state_path.is_file():
        return None
    try:
        data: Any = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    return cast(dict[str, Any], data)


def _check_noop(target: Path, manifest: Manifest) -> dict[str, str] | None:
    if not target.is_dir():
        return None
    state = _read_state(target)
    if state is None:
        return None
    if state.get("schema_version") != STATE_SCHEMA_VERSION:
        return None
    if state.get("manifest_sha256") != manifest.sha256:
        return None
    plugins_state = state.get("plugins")
    if not isinstance(plugins_state, dict):
        return None
    expected_names = {pin.name for pin in manifest.plugins}
    if set(plugins_state) != expected_names:
        return None
    shared_state = state.get("shared", {})
    if not isinstance(shared_state, dict):
        return None
    try:
        dists = _scan_distributions(target)
    except PluginSyncError:
        return None
    if _subshim_entries(target, dists):
        return None
    for pin in manifest.plugins:
        entry = plugins_state.get(pin.name)
        dist = dists.get(pin.name)
        if not isinstance(entry, dict) or dist is None:
            return None
        if entry.get("pin") != pin.version_text:
            return None
        entry_version = entry.get("version")
        if not isinstance(entry_version, str):
            return None
        try:
            if Version(entry_version) != dist.version:
                return None
        except ValueError:
            return None
        if dist.version != pin.version:
            return None
    shared_result: dict[str, str] = {}
    expected_shared: set[str] = set()
    for raw_name, raw_version in shared_state.items():
        if not isinstance(raw_name, str) or not isinstance(raw_version, str):
            return None
        name = normalize_name(raw_name)
        dist = dists.get(name)
        if dist is None:
            return None
        try:
            if dist.version != Version(raw_version):
                return None
        except ValueError:
            return None
        expected_shared.add(name)
        shared_result[name] = dist.version_text
    if set(dists) != expected_names | expected_shared:
        return None
    return shared_result


def _build_state(
    manifest: Manifest, dists: Mapping[str, InstalledDist]
) -> dict[str, Any]:
    plugin_names = {pin.name for pin in manifest.plugins}
    plugins_state: dict[str, dict[str, str]] = {}
    for pin in manifest.plugins:
        dist = dists[pin.name]
        plugins_state[pin.name] = {
            "pin": pin.version_text,
            "version": dist.version_text,
        }
    shared_state = {
        name: dist.version_text
        for name, dist in sorted(dists.items())
        if name not in plugin_names
    }
    return {
        "schema_version": STATE_SCHEMA_VERSION,
        "manifest_sha256": manifest.sha256,
        "plugins": plugins_state,
        "shared": shared_state,
    }


def _create_staging(target: Path) -> Path:
    parent = target.parent if str(target.parent) else Path(".")
    parent.mkdir(parents=True, exist_ok=True)
    if target.is_dir() and os.path.ismount(target):
        return Path(
            tempfile.mkdtemp(prefix=f".{target.name}.staging-", dir=str(target))
        )
    try:
        return Path(
            tempfile.mkdtemp(prefix=f".{target.name}.staging-", dir=str(parent))
        )
    except OSError:
        if not target.is_dir():
            raise
        # The target may be a writable mount with an unwritable parent
        # (for example /plugins with / not owned by the container user).
        return Path(
            tempfile.mkdtemp(prefix=f".{target.name}.staging-", dir=str(target))
        )


def _commit_staging(staging: Path, target: Path) -> None:
    if staging.parent == target:
        _commit_staging_in_place(staging, target)
        return
    parent = target.parent
    backup: Path | None = None
    if target.exists():
        backup = Path(
            tempfile.mkdtemp(prefix=f".{target.name}.backup-", dir=str(parent))
        )
        backup.rmdir()
        target.rename(backup)
    try:
        staging.rename(target)
    except BaseException:
        if backup is not None and backup.exists() and not target.exists():
            backup.rename(target)
        raise
    if backup is not None and backup.exists():
        shutil.rmtree(backup)


def _commit_staging_in_place(staging: Path, target: Path) -> None:
    """Swap validated staging contents into a mounted target directory.

    A bind-mounted target such as the container's ``/plugins`` cannot be
    renamed (``rename`` on a mount point fails with ``EBUSY``) and its parent
    (``/``) is not writable by the container user. Stage inside the target
    instead, move the old entries to a backup directory inside the target,
    move the new entries in, then remove the backup; restore the old entries
    if any move fails.
    """
    backup = Path(tempfile.mkdtemp(prefix=f".{target.name}.backup-", dir=str(target)))
    moved_old: list[Path] = []
    moved_new: list[Path] = []
    try:
        for entry in list(target.iterdir()):
            if entry == staging or entry == backup:
                continue
            entry.rename(backup / entry.name)
            moved_old.append(entry)
        for entry in list(staging.iterdir()):
            destination = target / entry.name
            entry.rename(destination)
            moved_new.append(destination)
        staging.rmdir()
    except BaseException:
        for destination in moved_new:
            if destination.is_dir():
                shutil.rmtree(destination)
            elif destination.exists() or destination.is_symlink():
                destination.unlink()
        for original in moved_old:
            backup_entry = backup / original.name
            if backup_entry.exists():
                backup_entry.rename(original)
        if backup.exists():
            shutil.rmtree(backup)
        raise
    if backup.exists():
        shutil.rmtree(backup)


# ---------------------------------------------------------------------------
# Dependency resolution
# ---------------------------------------------------------------------------


def _find_dist(staging: Path, name: str, *, context: str) -> InstalledDist:
    dists = _scan_distributions(staging)
    dist = dists.get(name)
    if dist is None:
        raise PluginSyncError(f"{context}: distribution {name!r} was not installed")
    return dist


def _check_subshim_requirement(
    req: Requirement,
    core_versions: Mapping[str, Version],
    constraints: Mapping[str, Constraint],
) -> None:
    installed = core_versions.get(CORE_DIST_NAME)
    if installed is None:
        raise PluginSyncError(
            f"cannot verify plugin requirement {req.raw!r}: core 'subshim' "
            "distribution metadata is not available"
        )
    constraint = constraints.get(CORE_DIST_NAME)
    if constraint is not None:
        if constraint.pinned is not None:
            if constraint.pinned != installed:
                raise PluginSyncError(
                    "core constraints conflict for subshim: constraints pin "
                    f"{constraint.pinned_text}, core has {installed.text}"
                )
        elif not constraint.specifier.contains(installed):
            raise PluginSyncError(
                "core constraints conflict for subshim: core has "
                f"{installed.text}, constraints require {constraint.raw!r}"
            )
    if not req.specifier.contains(installed):
        raise PluginSyncError(
            f"plugin requires subshim {req.specifier}, but core subshim is "
            f"{installed.text}"
        )


def _check_core_requirement(
    req: Requirement,
    core_versions: Mapping[str, Version],
    constraints: Mapping[str, Constraint],
) -> bool:
    constraint = constraints.get(req.name)
    installed = core_versions.get(req.name)
    if constraint is None and installed is None:
        return False
    effective: Version
    if constraint is not None:
        if constraint.pinned is not None:
            if installed is not None and installed != constraint.pinned:
                raise PluginSyncError(
                    f"core constraints conflict for {req.name}: constraints pin "
                    f"{constraint.pinned_text}, core has {installed.text}"
                )
            effective = constraint.pinned
        else:
            if installed is None:
                raise PluginSyncError(
                    f"core constraints entry for {req.name} is not an exact pin "
                    "and core metadata is missing"
                )
            if not constraint.specifier.contains(installed):
                raise PluginSyncError(
                    f"core constraints conflict for {req.name}: core has "
                    f"{installed.text}, constraints require {constraint.raw!r}"
                )
            effective = installed
    else:
        if installed is None:  # pragma: no cover - guarded above
            return False
        effective = installed
    if not req.specifier.contains(effective):
        raise PluginSyncError(
            f"plugin requires {req.raw!r}, but core pins "
            f"{req.name}=={effective.text}; plugins cannot shadow core packages"
        )
    return True


def _activate_requires(
    dist: InstalledDist,
    extras: frozenset[str] | set[str],
    processed: dict[str, set[str]],
    pending: list[Requirement],
) -> None:
    activated = processed.setdefault(dist.name, set())
    for raw_requires in dist.requires:
        if raw_requires in activated:
            continue
        try:
            req = parse_requirement(raw_requires)
        except PluginSyncError as exc:
            raise PluginSyncError(
                f"invalid Requires-Dist {raw_requires!r} in {dist.name}: {exc}"
            ) from exc
        if marker_matches(req.marker, extras):
            activated.add(raw_requires)
            pending.append(req)


def _resolve_dependencies(
    runner: PipRunner,
    python: str,
    staging: Path,
    constraints_path: Path | None,
    core_versions: Mapping[str, Version],
    constraints: Mapping[str, Constraint],
    plugin_dists: Sequence[InstalledDist],
) -> None:
    requested_extras: dict[str, set[str]] = {}
    processed_requires: dict[str, set[str]] = {}
    pending: list[Requirement] = []
    for dist in plugin_dists:
        _activate_requires(dist, frozenset(), processed_requires, pending)

    while True:
        missing: dict[str, list[Requirement]] = {}
        while pending:
            req = pending.pop(0)
            if req.name == CORE_DIST_NAME:
                _check_subshim_requirement(req, core_versions, constraints)
                continue
            if _check_core_requirement(req, core_versions, constraints):
                continue
            dists = _scan_distributions(staging)
            staged = dists.get(req.name)
            if staged is not None:
                if not req.specifier.contains(staged.version):
                    raise PluginSyncError(
                        f"dependency conflict for {req.name}: staged "
                        f"{staged.version_text} does not satisfy {req.raw!r}"
                    )
                extras_set = requested_extras.setdefault(req.name, set())
                extras_set.update(req.extras)
                _activate_requires(staged, extras_set, processed_requires, pending)
                continue
            missing.setdefault(req.name, []).append(req)
            requested_extras.setdefault(req.name, set()).update(req.extras)

        if not missing:
            return

        for name, reqs in missing.items():
            requirement_strings = list(
                dict.fromkeys(_pip_requirement(req) for req in reqs)
            )
            _run_pip(
                runner,
                python,
                _pip_install_args(
                    staging,
                    requirement_strings,
                    constraints_path=constraints_path,
                ),
            )
            dist = _find_dist(staging, name, context="dependency install")
            for req in reqs:
                if not req.specifier.contains(dist.version):
                    raise PluginSyncError(
                        f"pip installed {name}=={dist.version_text}, which does "
                        f"not satisfy {req.raw!r}"
                    )
            _activate_requires(
                dist,
                requested_extras.get(name, set()),
                processed_requires,
                pending,
            )


def _validate_staging(
    staging: Path,
    manifest: Manifest,
    core_names: set[str],
) -> dict[str, InstalledDist]:
    dists = _scan_distributions(staging)
    plugin_names = {pin.name for pin in manifest.plugins}
    for pin in manifest.plugins:
        dist = dists.get(pin.name)
        if dist is None:
            raise PluginSyncError(
                f"plugin {pin.name}=={pin.version_text} is missing from staging"
            )
        if dist.version != pin.version:
            raise PluginSyncError(
                f"plugin {pin.name} version mismatch: expected "
                f"{pin.version_text}, installed {dist.version_text}"
            )
    _assert_no_subshim(staging, dists)
    for name in dists:
        if name in core_names and name not in plugin_names:
            raise PluginSyncError(
                f"staged distribution {name} is already provided by core; "
                "refusing to shadow core packages"
            )
    return dists


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PluginSyncResult:
    """Summary of a sync run."""

    target: Path
    changed: bool
    plugins: dict[str, str]
    shared: dict[str, str]


def resolve_target(target: Path | None) -> Path:
    """Resolve the plugins target from ``--target`` or SUBSHIM_PLUGINS_DIR."""
    if target is not None and str(target).strip():
        return Path(target)
    env_value = os.environ.get(PLUGINS_DIR_ENV, "").strip()
    if env_value:
        return Path(env_value)
    raise PluginSyncError(
        f"plugin target directory is not set: pass --target or set {PLUGINS_DIR_ENV}"
    )


def sync_plugins(
    manifest_path: Path,
    target: Path,
    *,
    constraints_path: Path | None = None,
    core_versions: Mapping[str, str] | None = None,
    runner: PipRunner | None = None,
    python_executable: str | None = None,
) -> PluginSyncResult:
    """Synchronise plugins from ``manifest_path`` into ``target``."""
    manifest = parse_manifest(Path(manifest_path))
    target = Path(target)

    if target.exists() and not target.is_dir():
        raise PluginSyncError(f"plugin target {target} is not a directory")

    if core_versions is None:
        installed_core = _installed_core_versions(target)
    else:
        installed_core = _injected_core_versions(core_versions)

    if constraints_path is None:
        effective_constraints_path: Path | None = (
            DEFAULT_CONSTRAINTS_PATH if DEFAULT_CONSTRAINTS_PATH.is_file() else None
        )
    else:
        effective_constraints_path = constraints_path
    constraints = _load_constraints(effective_constraints_path)

    shared_noop = _check_noop(target, manifest)
    if shared_noop is not None:
        return PluginSyncResult(
            target=target,
            changed=False,
            plugins={pin.name: pin.version_text for pin in manifest.plugins},
            shared=shared_noop,
        )

    resolved_python = (
        python_executable if python_executable is not None else resolve_pip_python()
    )
    resolved_runner: PipRunner = runner if runner is not None else _default_runner

    staging = _create_staging(target)
    try:
        plugin_dists: list[InstalledDist] = []
        for pin in manifest.plugins:
            _run_pip(
                resolved_runner,
                resolved_python,
                _pip_install_args(
                    staging,
                    [pin.raw],
                    constraints_path=effective_constraints_path,
                ),
            )
            dist = _find_dist(staging, pin.name, context="plugin install")
            if dist.version != pin.version:
                raise PluginSyncError(
                    f"pip installed {pin.name}=={dist.version_text}, expected "
                    f"{pin.version_text}"
                )
            plugin_dists.append(dist)

        _resolve_dependencies(
            resolved_runner,
            resolved_python,
            staging,
            effective_constraints_path,
            installed_core,
            constraints,
            plugin_dists,
        )

        core_names = set(installed_core) | set(constraints)
        dists = _validate_staging(staging, manifest, core_names)
        state = _build_state(manifest, dists)
        _state_path(staging).write_text(
            json.dumps(state, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        _commit_staging(staging, target)
    except BaseException:
        if staging.exists():
            shutil.rmtree(staging)
        raise

    plugin_names = {pin.name for pin in manifest.plugins}
    shared_versions = {
        name: dist.version_text
        for name, dist in sorted(dists.items())
        if name not in plugin_names
    }
    return PluginSyncResult(
        target=target,
        changed=True,
        plugins={pin.name: dists[pin.name].version_text for pin in manifest.plugins},
        shared=shared_versions,
    )
