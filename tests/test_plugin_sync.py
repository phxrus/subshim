"""Tests for core.plugin_sync and the `subshim plugins sync` CLI command."""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from typer.testing import CliRunner

from subshim.cli.main import app
from subshim.core import plugin_sync
from subshim.core.plugin_sync import (
    PipRunner,
    PluginSyncError,
    Requirement,
    Specifier,
    Version,
    marker_matches,
    normalize_name,
    parse_manifest,
    parse_requirement,
    resolve_target,
    sync_plugins,
)

runner = CliRunner()
CORE = {"subshim": "1.4.1"}


# ---------------------------------------------------------------------------
# Helpers / fake pip
# ---------------------------------------------------------------------------


@dataclass
class FakePackage:
    name: str
    version: str
    requires: tuple[str, ...] = ()


class FakePipRunner:
    """Offline pip stand-in that writes .dist-info directories."""

    def __init__(
        self,
        packages: list[FakePackage],
        *,
        enforce_specs: bool = True,
        on_install: Any = None,
    ) -> None:
        self.packages = packages
        self.enforce_specs = enforce_specs
        self.on_install = on_install
        self.calls: list[list[str]] = []
        self.requests: list[list[str]] = []
        self.targets: list[Path] = []
        self.constraints: list[Path | None] = []

    def __call__(self, command: list[str]) -> None:
        self.calls.append(list(command))
        target: Path | None = None
        constraint: Path | None = None
        requirements: list[str] = []
        index = command.index("install") + 1
        while index < len(command):
            arg = command[index]
            if arg == "--target":
                target = Path(command[index + 1])
                index += 2
                continue
            if arg == "--constraint":
                constraint = Path(command[index + 1])
                index += 2
                continue
            if arg.startswith("-"):
                index += 1
                continue
            requirements.append(arg)
            index += 1
        if target is None:
            raise AssertionError("fake pip call without --target")
        self.targets.append(target)
        self.constraints.append(constraint)
        self.requests.append(requirements)
        parsed = [parse_requirement(req) for req in requirements]
        if self.on_install is not None:
            self.on_install(target, parsed, self)
        grouped: dict[str, list[Requirement]] = {}
        for req in parsed:
            if req.name == "subshim":
                raise AssertionError("subshim must never be passed to pip")
            grouped.setdefault(req.name, []).append(req)
        for name, reqs in grouped.items():
            candidates = [
                pkg for pkg in self.packages if normalize_name(pkg.name) == name
            ]
            if not candidates:
                raise PluginSyncError(f"fake pip: package {name!r} not found")
            if self.enforce_specs:
                candidates = [
                    pkg
                    for pkg in candidates
                    if all(req.specifier.contains(Version(pkg.version)) for req in reqs)
                ]
                if not candidates:
                    raise PluginSyncError(
                        f"fake pip: no version of {name} satisfies "
                        f"{[req.raw for req in reqs]}"
                    )
            chosen = max(candidates, key=lambda pkg: Version(pkg.version))
            self._write_dist(target, chosen)

    @staticmethod
    def _write_dist(target: Path, pkg: FakePackage) -> None:
        dist_name = normalize_name(pkg.name).replace("-", "_")
        dist_info = target / f"{dist_name}-{pkg.version}.dist-info"
        dist_info.mkdir(parents=True, exist_ok=True)
        lines = [
            "Metadata-Version: 2.1",
            f"Name: {pkg.name}",
            f"Version: {pkg.version}",
        ]
        for req in pkg.requires:
            lines.append(f"Requires-Dist: {req}")
        (dist_info / "METADATA").write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_manifest(path: Path, entries: list[str]) -> Path:
    if entries:
        body = "plugins:\n" + "".join(f"  - {json.dumps(entry)}\n" for entry in entries)
    else:
        body = "plugins: []\n"
    path.write_text(body, encoding="utf-8")
    return path


def snapshot(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def staging_siblings(parent: Path, target_name: str) -> list[Path]:
    return [
        entry
        for entry in parent.iterdir()
        if entry.name.startswith(f".{target_name}.staging-")
        or entry.name.startswith(f".{target_name}.backup-")
    ]


def run_sync(
    tmp_path: Path,
    manifest: Path,
    target: Path,
    fake: PipRunner,
    *,
    constraints: Path | None = None,
    core: dict[str, str] | None = None,
) -> Any:
    return sync_plugins(
        manifest,
        target,
        constraints_path=(
            constraints if constraints is not None else tmp_path / "no-constraints.txt"
        ),
        core_versions=CORE if core is None else core,
        runner=fake,
        python_executable="/usr/bin/python3",
    )


def read_state(target: Path) -> dict[str, Any]:
    return cast(
        dict[str, Any],
        json.loads((target / ".plugins-state.json").read_text(encoding="utf-8")),
    )


def write_state(target: Path, state: dict[str, Any]) -> None:
    (target / ".plugins-state.json").write_text(json.dumps(state), encoding="utf-8")


def plugin_pkg(
    version: str = "1.0.0",
    *,
    name: str = "fake",
    requires: tuple[str, ...] = ("subshim>=1.4.0",),
) -> FakePackage:
    return FakePackage(name=name, version=version, requires=requires)


# ---------------------------------------------------------------------------
# Version / specifier / requirement / marker parsing primitives
# ---------------------------------------------------------------------------


def test_version_ordering_and_equality() -> None:
    assert Version("1.0") == Version("1.0.0")
    assert hash(Version("1.0")) == hash(Version("1.0.0"))
    assert Version("1.0") != "1.0"
    assert Version("1.0") < Version("1.0.post1")
    chain = [
        "1.0.dev1",
        "1.0a1",
        "1.0b1",
        "1.0rc1",
        "1.0",
        "1.0.post1",
    ]
    versions = [Version(part) for part in chain]
    for left, right in zip(versions, versions[1:], strict=False):
        assert left < right
        assert left <= right
        assert right > left
        assert right >= left
    assert Version("1!1.0") > Version("2.0")
    assert Version("v1.0") == Version("1.0")
    assert Version("1.0-1") == Version("1.0.post1")
    assert Version("1.0alpha1") == Version("1.0a1")
    assert Version("1.0preview1") == Version("1.0rc1")
    assert Version("1.0+abc") > Version("1.0")
    assert Version("1.0+2") > Version("1.0+abc")
    assert str(Version(" 1.2.3 ")) == "1.2.3"
    assert repr(Version("1.2")) == "Version('1.2')"


@pytest.mark.parametrize("bad", ["", "abc", "1.0.*", "1..0", ">=1.0"])
def test_version_rejects_invalid(bad: str) -> None:
    with pytest.raises(ValueError):
        Version(bad)


@pytest.mark.parametrize(
    ("spec", "good", "bad"),
    [
        ("==1.0", ["1.0", "1.0.0", "1.0+local"], ["1.1"]),
        ("!=1.0", ["1.1"], ["1.0", "1.0.0", "1.0+local"]),
        ("==1.4.*", ["1.4", "1.4.0", "1.4.9rc1"], ["1.5", "1"]),
        ("!=1.4.*", ["1.5"], ["1.4", "1.4.9"]),
        (">=1.0,<2", ["1.0", "1.9.9"], ["0.9", "2.0"]),
        ("<=1.0", ["1.0", "0.9"], ["1.0.1"]),
        (">1.0", ["1.0.1"], ["1.0"]),
        ("<1.0", ["0.9"], ["1.0"]),
        ("~=1.4.5", ["1.4.5", "1.4.9"], ["1.5", "1.4.4"]),
        ("~=1.4", ["1.4", "1.9"], ["2.0"]),
        ("===1.0", ["1.0"], ["1.0.0"]),
    ],
)
def test_specifier_contains(spec: str, good: list[str], bad: list[str]) -> None:
    parsed = Specifier.parse(spec)
    for item in good:
        assert parsed.contains(Version(item)), (spec, item)
    for item in bad:
        assert not parsed.contains(Version(item)), (spec, item)


def test_specifier_empty_and_str() -> None:
    empty = Specifier.parse("   ")
    assert empty.contains(Version("99"))
    assert str(empty) == ""
    parsed = Specifier.parse(">=1.0, <2")
    assert str(parsed) == ">=1.0,<2"


@pytest.mark.parametrize(
    "bad",
    [
        ">=1.0,",
        ">=1.0,,<2",
        "foo",
        ">=1.0.*",
        "~=1",
        "==1.*.*",
        "==1.0*",
        ">=abc",
        ">=1.0 2",
        ">=",
    ],
)
def test_specifier_rejects_invalid(bad: str) -> None:
    with pytest.raises(ValueError):
        Specifier.parse(bad)


def test_requirement_parser_full() -> None:
    req = parse_requirement(
        "Foo_Bar[Extra-One, two] (>=1.0, <2) ; "
        "python_version >= '3' and os_name == 'posix'"
    )
    assert req.name == "foo-bar"
    assert req.original_name == "Foo_Bar"
    assert req.extras == frozenset({"extra-one", "two"})
    assert str(req.specifier) == ">=1.0,<2"
    assert req.marker is not None
    assert req.raw.startswith("Foo_Bar")


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        ("", "empty requirement"),
        ("pkg @ https://example.invalid/pkg.whl", "direct reference"),
        ("pkg[]", "empty extras"),
        ("pkg[bad!]", "invalid extra"),
        ("pkg (>=1.0", "invalid requirement"),
        ("pkg >=1.0)", "invalid requirement"),
        ("not a requirement ???", "invalid requirement"),
        ("pkg>=notaversion", "invalid requirement"),
        ("pkg; python_version @ '3'", "invalid environment marker"),
    ],
)
def test_requirement_parser_rejects_invalid(text: str, fragment: str) -> None:
    with pytest.raises(PluginSyncError, match=fragment):
        parse_requirement(text)


def test_marker_evaluation_true_and_false() -> None:
    current = json.dumps(sys.platform)
    assert marker_matches(
        parse_requirement(f"x; sys_platform == {current}").marker, frozenset()
    )
    assert not marker_matches(
        parse_requirement(f"x; sys_platform != {current}").marker, frozenset()
    )
    assert marker_matches(
        parse_requirement(f"x; sys_platform <= {current}").marker, frozenset()
    )
    assert marker_matches(
        parse_requirement(f"x; sys_platform >= {current}").marker, frozenset()
    )
    assert not marker_matches(
        parse_requirement(f"x; sys_platform < {current}").marker, frozenset()
    )
    assert not marker_matches(
        parse_requirement(f"x; sys_platform > {current}").marker, frozenset()
    )
    assert marker_matches(
        parse_requirement('x; python_version >= "3.0"').marker, frozenset()
    )
    assert not marker_matches(
        parse_requirement('x; python_version < "3.0"').marker, frozenset()
    )
    assert marker_matches(
        parse_requirement(
            'x; (python_version >= "3") and (python_version < "99")'
        ).marker,
        frozenset(),
    )
    assert marker_matches(
        parse_requirement('x; python_version < "3" or python_version >= "3.0"').marker,
        frozenset(),
    )
    assert marker_matches(
        parse_requirement('x; "3" in python_version').marker, frozenset()
    )
    assert marker_matches(
        parse_requirement('x; python_version not in "2.7"').marker,
        frozenset(),
    )
    assert marker_matches(
        parse_requirement('x; python_version ~= "3.0"').marker, frozenset()
    )
    assert marker_matches(
        parse_requirement(
            f"x; {json.dumps(platform.python_version())} === python_full_version"
        ).marker,
        frozenset(),
    )
    assert marker_matches(
        parse_requirement("x; os_name != 'nonexistent'").marker, frozenset()
    )
    assert marker_matches(
        parse_requirement('x; extra == "Foo_Bar"').marker, frozenset({"foo-bar"})
    )
    assert not marker_matches(
        parse_requirement('x; extra == "Foo_Bar"').marker, frozenset()
    )
    assert marker_matches(parse_requirement('x; extra != "other"').marker, frozenset())
    assert marker_matches(
        parse_requirement("x; os_name == os_name").marker, frozenset()
    )


@pytest.mark.parametrize(
    ("marker", "fragment"),
    [
        ("", "empty environment marker"),
        ("python_version @ '3'", "invalid environment marker"),
        ("bogus == '1'", "unknown variable"),
        ("== '3'", "expected operand"),
        ("python_version '3'", "expected operator"),
        ("python_version not '3'", "expected 'in'"),
        ("(python_version >= '3'", "unexpected end"),
        ("(python_version >= '3' > '1')", r"expected '\)'"),
        ("python_version >= '3' sys_platform", "unexpected token"),
        ("python_version >= 'notaversion'", "invalid version"),
        ("python_version ~= '3'", "two release segments"),
        ("sys_platform ~= 'linux'", "unsupported marker operator"),
    ],
)
def test_marker_rejects_invalid(marker: str, fragment: str) -> None:
    with pytest.raises(PluginSyncError, match=fragment):
        req = parse_requirement(f"x; {marker}")
        marker_matches(req.marker, frozenset())


def test_normalize_name() -> None:
    assert normalize_name(" Foo__Bar.baz ") == "foo-bar-baz"


# ---------------------------------------------------------------------------
# Manifest parsing
# ---------------------------------------------------------------------------


def test_manifest_parses_and_hashes(tmp_path: Path) -> None:
    path = tmp_path / "plugins.yaml"
    path.write_text(
        "# comment\nplugins:\n  - subshim-provider-fake==1.2.3\n",
        encoding="utf-8",
    )
    manifest = parse_manifest(path)
    assert manifest.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
    assert len(manifest.plugins) == 1
    pin = manifest.plugins[0]
    assert (pin.name, pin.version_text, pin.raw) == (
        "subshim-provider-fake",
        "1.2.3",
        "subshim-provider-fake==1.2.3",
    )
    empty = tmp_path / "empty.yaml"
    empty.write_text("plugins: []\n", encoding="utf-8")
    assert parse_manifest(empty).plugins == ()


@pytest.mark.parametrize(
    ("content", "fragment"),
    [
        ("plugins:\n  - fake>=1.0\n", "exact pin"),
        ("plugins:\n  - fake\n", "exact pin"),
        ("plugins:\n  - fake~=1.0\n", "exact pin"),
        ("plugins:\n  - fake==1.*\n", "exact pin"),
        ("plugins:\n  - fake==1.0,<2\n", "exact pin"),
        ("plugins:\n  - fake===1.0\n", "exact pin"),
        ("plugins:\n  - fake[extra]==1.0\n", "extras or markers"),
        (
            "plugins:\n  - fake==1.0; python_version >= '3'\n",
            "extras or markers",
        ),
        ("plugins:\n  - subshim==1.4.1\n", "core 'subshim'"),
        (
            "plugins:\n  - fake==1.0\n  - Fake==1.0\n",
            "duplicate plugin",
        ),
        ("plugins:\n  - ''\n", "non-empty requirement"),
        ("plugins:\n  - 1\n", "non-empty requirement"),
        ("plugins: 'fake==1.0'\n", "must be a list"),
        ("plugins:\n", "must be a list"),
        ("plugins: {a: 1}\n", "must be a list"),
        ("{}\n", "missing required 'plugins'"),
        ("plugins: []\nextra: 1\n", "unknown key"),
        ("1: []\n", "unknown key"),
        ("- just-a-list\n", "expected a mapping"),
        ("plugins: [unterminated\n", "invalid manifest"),
        ("plugins:\n  - fake==notaversion\n", r"plugins\[0\]"),
    ],
)
def test_manifest_rejects_invalid(tmp_path: Path, content: str, fragment: str) -> None:
    path = tmp_path / "plugins.yaml"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(PluginSyncError, match=fragment):
        parse_manifest(path)


def test_manifest_missing_and_invalid_utf8(tmp_path: Path) -> None:
    with pytest.raises(PluginSyncError, match="cannot read manifest"):
        parse_manifest(tmp_path / "missing.yaml")
    bad = tmp_path / "bad.yaml"
    bad.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(PluginSyncError, match="invalid manifest"):
        parse_manifest(bad)


def test_manifest_error_leaves_target_untouched(tmp_path: Path) -> None:
    manifest = tmp_path / "plugins.yaml"
    manifest.write_text("plugins:\n  - fake>=1.0\n", encoding="utf-8")
    target = tmp_path / "plugins"
    target.mkdir()
    (target / "keep.txt").write_text("keep", encoding="utf-8")
    before = snapshot(target)
    fake = FakePipRunner([plugin_pkg()])
    with pytest.raises(PluginSyncError):
        run_sync(tmp_path, manifest, target, fake)
    assert snapshot(target) == before
    assert fake.calls == []


# ---------------------------------------------------------------------------
# Install / no-op / update / rollback
# ---------------------------------------------------------------------------


def test_sync_installs_plugin_with_no_deps_and_writes_state(
    tmp_path: Path,
) -> None:
    manifest = write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0"])
    target = tmp_path / "plugins"
    fake = FakePipRunner([plugin_pkg()])
    result = run_sync(tmp_path, manifest, target, fake)
    assert result.changed is True
    assert result.plugins == {"fake": "1.0.0"}
    assert result.shared == {}
    assert len(fake.calls) == 1
    command = fake.calls[0]
    assert command[1:4] == ["-m", "pip", "install"]
    assert "--no-deps" in command
    assert "fake==1.0.0" in fake.requests[0]
    assert "subshim" not in fake.requests[0]
    state = read_state(target)
    assert state["schema_version"] == 1
    assert state["manifest_sha256"] == hashlib.sha256(manifest.read_bytes()).hexdigest()
    assert state["plugins"] == {"fake": {"pin": "1.0.0", "version": "1.0.0"}}
    assert state["shared"] == {}
    assert staging_siblings(tmp_path, "plugins") == []
    assert (target / "fake-1.0.0.dist-info" / "METADATA").is_file()


def test_sync_noop_is_offline_and_byte_identical(tmp_path: Path) -> None:
    manifest = write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0"])
    target = tmp_path / "plugins"
    run_sync(tmp_path, manifest, target, FakePipRunner([plugin_pkg()]))
    before = snapshot(target)

    def boom(command: list[str]) -> None:
        raise AssertionError(f"pip must not run on no-op: {command}")

    result = sync_plugins(
        manifest,
        target,
        constraints_path=tmp_path / "none.txt",
        core_versions=CORE,
        runner=boom,
        python_executable="/usr/bin/python3",
    )
    assert result.changed is False
    assert result.plugins == {"fake": "1.0.0"}
    assert snapshot(target) == before
    assert staging_siblings(tmp_path, "plugins") == []


def test_sync_pin_change_add_remove_and_empty(tmp_path: Path) -> None:
    manifest = tmp_path / "plugins.yaml"
    target = tmp_path / "plugins"
    catalog = [
        plugin_pkg("1.0.0", name="alpha"),
        plugin_pkg("1.1.0", name="alpha"),
        plugin_pkg("2.0.0", name="beta"),
    ]
    fake = FakePipRunner(catalog)

    write_manifest(manifest, ["alpha==1.0.0"])
    run_sync(tmp_path, manifest, target, fake)
    assert (target / "alpha-1.0.0.dist-info").is_dir()

    write_manifest(manifest, ["alpha==1.1.0"])
    result = run_sync(tmp_path, manifest, target, fake)
    assert result.changed is True
    assert (target / "alpha-1.1.0.dist-info").is_dir()
    assert not (target / "alpha-1.0.0.dist-info").exists()

    write_manifest(manifest, ["alpha==1.1.0", "beta==2.0.0"])
    run_sync(tmp_path, manifest, target, fake)
    assert (target / "beta-2.0.0.dist-info").is_dir()

    write_manifest(manifest, ["beta==2.0.0"])
    run_sync(tmp_path, manifest, target, fake)
    assert not (target / "alpha-1.1.0.dist-info").exists()
    assert (target / "beta-2.0.0.dist-info").is_dir()

    write_manifest(manifest, [])
    result = run_sync(tmp_path, manifest, target, fake)
    assert result.changed is True
    assert result.plugins == {}
    assert result.shared == {}
    state_bytes = (target / ".plugins-state.json").read_bytes()
    assert snapshot(target) == {".plugins-state.json": state_bytes}
    assert read_state(target)["plugins"] == {}


def test_sync_shared_dependencies_and_core_satisfied_skip(
    tmp_path: Path,
) -> None:
    manifest = write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0"])
    target = tmp_path / "plugins"
    fake = FakePipRunner(
        [
            plugin_pkg(
                requires=(
                    "subshim>=1.4.0,<2",
                    "sharedlib>=1.0",
                    "newdep>=2.0",
                )
            ),
            FakePackage("sharedlib", "9.0.0"),
            FakePackage("newdep", "2.1.0", ("subdep>=1.0",)),
            FakePackage("subdep", "1.2.0"),
        ]
    )
    result = run_sync(
        tmp_path,
        manifest,
        target,
        fake,
        core={"subshim": "1.4.1", "sharedlib": "1.5.0"},
    )
    assert result.shared == {"newdep": "2.1.0", "subdep": "1.2.0"}
    assert not (target / "sharedlib-9.0.0.dist-info").exists()
    installed_requests = [req for reqs in fake.requests for req in reqs]
    assert not any("sharedlib" in req for req in installed_requests)
    assert all("subshim" not in req for req in installed_requests)
    assert len(fake.calls) == 3


def test_sync_dependency_extras_and_duplicate_requires(tmp_path: Path) -> None:
    manifest = write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0"])
    target = tmp_path / "plugins"
    fake = FakePipRunner(
        [
            plugin_pkg(
                requires=(
                    "dep>=1.0",
                    "dep[extra-one]>=1.0",
                    "dep>=1.0",
                )
            ),
            FakePackage(
                "dep",
                "1.5.0",
                (
                    "extradep>=1.0; extra == 'extra-one'",
                    "otherdep>=1.0; extra == 'missing'",
                ),
            ),
            FakePackage("extradep", "1.0.0"),
        ]
    )
    result = run_sync(tmp_path, manifest, target, fake)
    assert result.shared == {"dep": "1.5.0", "extradep": "1.0.0"}
    assert not (target / "otherdep-1.0.0.dist-info").exists()
    assert fake.requests[1] == ["dep>=1.0"]


def test_sync_already_staged_dependency_extras_activated(
    tmp_path: Path,
) -> None:
    manifest = write_manifest(tmp_path / "plugins.yaml", ["dep==1.0.0", "fake==1.0.0"])
    target = tmp_path / "plugins"
    fake = FakePipRunner(
        [
            FakePackage(
                "dep",
                "1.0.0",
                (
                    "subshim>=0.1",
                    "extradep>=1.0; extra == 'extra-one'",
                ),
            ),
            plugin_pkg(requires=("dep[extra-one]>=1.0",)),
            FakePackage("extradep", "1.0.0"),
        ]
    )
    result = run_sync(tmp_path, manifest, target, fake)
    assert result.plugins == {"dep": "1.0.0", "fake": "1.0.0"}
    assert result.shared == {"extradep": "1.0.0"}
    assert fake.requests == [
        ["dep==1.0.0"],
        ["fake==1.0.0"],
        ["extradep>=1.0"],
    ]


def test_sync_combined_missing_dependency_requirements(tmp_path: Path) -> None:
    manifest = write_manifest(
        tmp_path / "plugins.yaml", ["first==1.0.0", "second==1.0.0"]
    )
    target = tmp_path / "plugins"
    fake = FakePipRunner(
        [
            plugin_pkg("1.0.0", name="first", requires=("dep>=1.0",)),
            plugin_pkg("1.0.0", name="second", requires=("dep<2.0",)),
            FakePackage("dep", "1.5.0"),
            FakePackage("dep", "2.5.0"),
        ]
    )
    result = run_sync(tmp_path, manifest, target, fake)
    assert result.shared == {"dep": "1.5.0"}
    assert fake.requests[2] == ["dep>=1.0", "dep<2.0"]


def test_sync_constraints_file_used_for_dependency_installs(
    tmp_path: Path,
) -> None:
    manifest = write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0"])
    constraints = tmp_path / "constraints.txt"
    constraints.write_text(
        "# core pins\n"
        "-e .\n"
        "sharedlib==2.0 \\\n"
        "    --hash=sha256:abc\n"
        "hashpin==1.0 --hash=sha256:def # inline\n",
        encoding="utf-8",
    )
    target = tmp_path / "plugins"
    fake = FakePipRunner(
        [
            plugin_pkg(requires=("sharedlib>=1.0", "newdep>=1.0")),
            FakePackage("sharedlib", "2.0.0"),
            FakePackage("newdep", "1.0.0"),
        ]
    )
    result = run_sync(tmp_path, manifest, target, fake, constraints=constraints)
    assert result.shared == {"newdep": "1.0.0"}
    assert all(path == constraints for path in fake.constraints)


def test_sync_constraints_non_exact_and_markers(tmp_path: Path) -> None:
    manifest = write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0"])
    constraints = tmp_path / "constraints.txt"
    constraints.write_text(
        "\n".join(
            [
                "sharedlib>=1.0",
                "skipped==1.0; python_version < '3'",
                "other==1.0; python_version >= '3'",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    target = tmp_path / "plugins"
    fake = FakePipRunner(
        [
            plugin_pkg(requires=("sharedlib>=1.0", "other>=1.0")),
            FakePackage("sharedlib", "1.5.0"),
            FakePackage("other", "1.0.0"),
            FakePackage("skipped", "1.0.0"),
        ]
    )
    result = run_sync(
        tmp_path,
        manifest,
        target,
        fake,
        constraints=constraints,
        core={"subshim": "1.4.1", "sharedlib": "1.5.0"},
    )
    assert result.shared == {}
    assert fake.requests == [["fake==1.0.0"]]


def test_sync_constraints_injection_satisfies_absent_from_metadata(
    tmp_path: Path,
) -> None:
    manifest = write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0"])
    constraints = tmp_path / "constraints.txt"
    constraints.write_text("sharedlib==2.0\n", encoding="utf-8")
    target = tmp_path / "plugins"
    fake = FakePipRunner(
        [
            plugin_pkg(requires=("sharedlib>=1.0",)),
            FakePackage("sharedlib", "2.0.0"),
        ]
    )
    result = run_sync(tmp_path, manifest, target, fake, constraints=constraints)
    assert result.shared == {}
    assert fake.requests == [["fake==1.0.0"]]


def test_sync_invalid_constraints_file(tmp_path: Path) -> None:
    manifest = write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0"])
    constraints = tmp_path / "constraints.txt"
    constraints.write_text(">=not-a-requirement\n", encoding="utf-8")
    fake = FakePipRunner([plugin_pkg()])
    with pytest.raises(PluginSyncError, match="invalid constraints line 1"):
        run_sync(
            tmp_path, manifest, tmp_path / "plugins", fake, constraints=constraints
        )
    assert fake.calls == []


def test_sync_core_shadowing_conflict_leaves_target_unchanged(
    tmp_path: Path,
) -> None:
    manifest = write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0"])
    target = tmp_path / "plugins"
    target.mkdir()
    (target / "keep.txt").write_text("keep", encoding="utf-8")
    before = snapshot(target)
    fake = FakePipRunner(
        [plugin_pkg(requires=("sharedlib>=2.0",)), FakePackage("sharedlib", "2.0.0")]
    )
    with pytest.raises(PluginSyncError, match="cannot shadow core packages"):
        run_sync(
            tmp_path,
            manifest,
            target,
            fake,
            core={"subshim": "1.4.1", "sharedlib": "1.0.0"},
        )
    assert snapshot(target) == before
    assert staging_siblings(tmp_path, "plugins") == []


@pytest.mark.parametrize(
    ("constraints_text", "core", "requires", "fragment"),
    [
        (
            "sharedlib==1.0\n",
            {"subshim": "1.4.1", "sharedlib": "2.0"},
            ("sharedlib>=1.0",),
            "core constraints conflict for sharedlib: constraints pin 1.0",
        ),
        (
            "sharedlib<1.0\n",
            {"subshim": "1.4.1", "sharedlib": "1.5"},
            ("sharedlib>=1.0",),
            "core constraints conflict for sharedlib: core has 1.5",
        ),
        (
            "sharedlib<1.0\n",
            {"subshim": "1.4.1"},
            ("sharedlib>=1.0",),
            "not an exact pin",
        ),
        (
            "sharedlib==1.0\n",
            {"subshim": "1.4.1", "sharedlib": "1.0"},
            ("sharedlib>=2.0",),
            "cannot shadow core packages",
        ),
        (
            "subshim==1.4.0\n",
            {"subshim": "1.4.1"},
            ("subshim>=1.0",),
            "core constraints conflict for subshim",
        ),
        (
            "subshim<1.0\n",
            {"subshim": "1.4.1"},
            ("subshim>=1.0",),
            "core constraints conflict for subshim",
        ),
        (
            None,
            {"subshim": "1.4.1"},
            ("subshim>=9.0",),
            "plugin requires subshim",
        ),
        (
            None,
            {},
            ("subshim>=1.0",),
            "distribution metadata is not available",
        ),
    ],
)
def test_sync_core_and_constraints_conflicts(
    tmp_path: Path,
    constraints_text: str | None,
    core: dict[str, str],
    requires: tuple[str, ...],
    fragment: str,
) -> None:
    manifest = write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0"])
    target = tmp_path / "plugins"
    constraints = None
    if constraints_text is not None:
        constraints = tmp_path / "constraints.txt"
        constraints.write_text(constraints_text, encoding="utf-8")
    fake = FakePipRunner([plugin_pkg(requires=requires)])
    with pytest.raises(PluginSyncError, match=fragment):
        run_sync(
            tmp_path,
            manifest,
            target,
            fake,
            constraints=constraints,
            core=core,
        )
    assert not target.exists()
    assert staging_siblings(tmp_path, "plugins") == []


def test_sync_never_installs_subshim_even_if_requires(tmp_path: Path) -> None:
    manifest = write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0"])
    target = tmp_path / "plugins"
    fake = FakePipRunner([plugin_pkg(requires=("subshim>=1.4.0,<2",))])
    result = run_sync(tmp_path, manifest, target, fake)
    assert result.plugins == {"fake": "1.0.0"}
    assert all("subshim" not in req for reqs in fake.requests for req in reqs)
    assert not (target / "subshim").exists()


def test_sync_rejects_subshim_staged_by_pip(tmp_path: Path) -> None:
    manifest = write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0"])
    target = tmp_path / "plugins"

    def mischief(staging: Path, parsed: list[Requirement], fake: FakePipRunner) -> None:
        if parsed[0].name == "fake":
            dist_info = staging / "subshim-1.0.0.dist-info"
            dist_info.mkdir(parents=True, exist_ok=True)
            (dist_info / "METADATA").write_text(
                "Name: subshim\nVersion: 1.0.0\n", encoding="utf-8"
            )

    fake = FakePipRunner([plugin_pkg()], on_install=mischief)
    with pytest.raises(PluginSyncError, match="must not contain the core 'subshim'"):
        run_sync(tmp_path, manifest, target, fake)
    assert not target.exists()
    assert staging_siblings(tmp_path, "plugins") == []


def test_sync_rejects_subshim_package_dir(tmp_path: Path) -> None:
    manifest = write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0"])
    target = tmp_path / "plugins"

    def mischief(staging: Path, parsed: list[Requirement], fake: FakePipRunner) -> None:
        if parsed[0].name == "fake":
            pkg = staging / "subshim"
            pkg.mkdir()
            (pkg / "__init__.py").write_text("", encoding="utf-8")

    fake = FakePipRunner([plugin_pkg()], on_install=mischief)
    with pytest.raises(PluginSyncError, match="must not contain the core 'subshim'"):
        run_sync(tmp_path, manifest, target, fake)
    assert not target.exists()


def test_sync_shadowing_extra_staged_distribution(tmp_path: Path) -> None:
    manifest = write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0"])
    target = tmp_path / "plugins"

    def mischief(staging: Path, parsed: list[Requirement], fake: FakePipRunner) -> None:
        if parsed[0].name == "fake":
            dist_info = staging / "corelib-1.0.0.dist-info"
            dist_info.mkdir(parents=True, exist_ok=True)
            (dist_info / "METADATA").write_text(
                "Name: corelib\nVersion: 1.0.0\n", encoding="utf-8"
            )

    fake = FakePipRunner([plugin_pkg()], on_install=mischief)
    with pytest.raises(PluginSyncError, match="already provided by core"):
        run_sync(
            tmp_path,
            manifest,
            target,
            fake,
            core={"subshim": "1.4.1", "corelib": "1.0.0"},
        )
    assert not target.exists()


def test_sync_plugin_version_mismatch_from_pip(tmp_path: Path) -> None:
    manifest = write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0"])
    target = tmp_path / "plugins"
    fake = FakePipRunner([plugin_pkg("1.1.0")], enforce_specs=False)
    with pytest.raises(PluginSyncError, match="pip installed fake==1.1.0"):
        run_sync(tmp_path, manifest, target, fake)
    assert not target.exists()
    assert staging_siblings(tmp_path, "plugins") == []


def test_sync_dependency_version_mismatch_after_pip(tmp_path: Path) -> None:
    manifest = write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0"])
    target = tmp_path / "plugins"
    fake = FakePipRunner(
        [
            plugin_pkg(requires=("dep>=2.0",)),
            FakePackage("dep", "1.0.0"),
        ],
        enforce_specs=False,
    )
    with pytest.raises(PluginSyncError, match="does not satisfy"):
        run_sync(tmp_path, manifest, target, fake)
    assert not target.exists()


def test_sync_plugin_dependency_conflict_with_manifest_plugin(
    tmp_path: Path,
) -> None:
    manifest = write_manifest(
        tmp_path / "plugins.yaml", ["alpha==1.0.0", "beta==1.0.0"]
    )
    target = tmp_path / "plugins"
    fake = FakePipRunner(
        [
            plugin_pkg("1.0.0", name="alpha"),
            plugin_pkg("1.0.0", name="beta", requires=("alpha>=2.0",)),
        ]
    )
    with pytest.raises(PluginSyncError, match="dependency conflict for alpha"):
        run_sync(tmp_path, manifest, target, fake)
    assert not target.exists()


def test_sync_pip_missing_distributions(tmp_path: Path) -> None:
    manifest = write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0"])
    target = tmp_path / "plugins"

    def noop(command: list[str]) -> None:
        return None

    with pytest.raises(PluginSyncError, match="distribution 'fake' was not installed"):
        run_sync(tmp_path, manifest, target, noop)
    assert not target.exists()

    # Dependency install that does nothing -> clear missing dependency error.
    fake = FakePipRunner([plugin_pkg(requires=("missingdep>=1.0",))])
    original = fake.__call__

    def drop_dependency(command: list[str]) -> None:
        if any(req.startswith("missingdep") for req in command):
            fake.calls.append(list(command))
            return
        original(command)

    with pytest.raises(
        PluginSyncError, match="distribution 'missingdep' was not installed"
    ):
        sync_plugins(
            manifest,
            target,
            constraints_path=tmp_path / "none",
            core_versions=CORE,
            runner=drop_dependency,
            python_executable="/usr/bin/python3",
        )


def test_sync_invalid_requires_dist(tmp_path: Path) -> None:
    manifest = write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0"])
    target = tmp_path / "plugins"
    fake = FakePipRunner([plugin_pkg(requires=("bad req ???",))])
    with pytest.raises(PluginSyncError, match="invalid Requires-Dist"):
        run_sync(tmp_path, manifest, target, fake)
    assert not target.exists()


def test_sync_noop_resyncs_when_state_or_target_changed(
    tmp_path: Path,
) -> None:
    write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0"])
    catalog = [
        plugin_pkg(requires=("newdep>=1.0",)),
        FakePackage("newdep", "1.0.0"),
    ]

    mutations = [
        "corrupt_json",
        "schema_version",
        "wrong_hash",
        "plugins_not_dict",
        "plugins_keys",
        "entry_not_dict",
        "entry_pin",
        "entry_version_type",
        "entry_version_invalid",
        "entry_version_mismatch",
        "shared_not_dict",
        "shared_value_type",
        "shared_version_mismatch",
        "shared_version_invalid",
        "remove_plugin_dist",
        "remove_shared_dist",
        "extra_dist",
        "subshim_package",
    ]
    for index, mutation in enumerate(mutations):
        case = tmp_path / f"case-{index}"
        case.mkdir()
        case_manifest = write_manifest(case / "plugins.yaml", ["fake==1.0.0"])
        target = case / "plugins"
        fake = FakePipRunner(list(catalog))
        run_sync(case, case_manifest, target, fake)
        state = read_state(target)
        if mutation == "corrupt_json":
            (target / ".plugins-state.json").write_text("{", encoding="utf-8")
        elif mutation == "schema_version":
            state["schema_version"] = 99
            write_state(target, state)
        elif mutation == "wrong_hash":
            state["manifest_sha256"] = "deadbeef"
            write_state(target, state)
        elif mutation == "plugins_not_dict":
            state["plugins"] = []
            write_state(target, state)
        elif mutation == "plugins_keys":
            state["plugins"] = {}
            write_state(target, state)
        elif mutation == "entry_not_dict":
            state["plugins"]["fake"] = "1.0.0"
            write_state(target, state)
        elif mutation == "entry_pin":
            state["plugins"]["fake"]["pin"] = "9.9.9"
            write_state(target, state)
        elif mutation == "entry_version_type":
            state["plugins"]["fake"]["version"] = 1
            write_state(target, state)
        elif mutation == "entry_version_invalid":
            state["plugins"]["fake"]["version"] = "bad"
            write_state(target, state)
        elif mutation == "entry_version_mismatch":
            state["plugins"]["fake"]["version"] = "9.9.9"
            write_state(target, state)
        elif mutation == "shared_not_dict":
            state["shared"] = []
            write_state(target, state)
        elif mutation == "shared_value_type":
            state["shared"]["newdep"] = 1
            write_state(target, state)
        elif mutation == "shared_version_mismatch":
            state["shared"]["newdep"] = "9.9.9"
            write_state(target, state)
        elif mutation == "shared_version_invalid":
            state["shared"]["newdep"] = "not-a-version"
            write_state(target, state)
        elif mutation == "remove_plugin_dist":
            shutil.rmtree(target / "fake-1.0.0.dist-info")
        elif mutation == "remove_shared_dist":
            shutil.rmtree(target / "newdep-1.0.0.dist-info")
        elif mutation == "extra_dist":
            extra = target / "extra-1.0.0.dist-info"
            extra.mkdir()
            (extra / "METADATA").write_text(
                "Name: extra\nVersion: 1.0.0\n", encoding="utf-8"
            )
        elif mutation == "subshim_package":
            (target / "subshim").mkdir()
            (target / "subshim" / "__init__.py").write_text("", encoding="utf-8")
        else:  # pragma: no cover - guard for typo in mutation list
            raise AssertionError(mutation)

        calls_before = len(fake.calls)
        result = run_sync(case, case_manifest, target, fake)
        assert result.changed is True, mutation
        assert len(fake.calls) > calls_before, mutation
        assert not (target / "extra-1.0.0.dist-info").exists()
        assert not (target / "subshim").exists()
        assert (target / "fake-1.0.0.dist-info").is_dir()
        assert (target / "newdep-1.0.0.dist-info").is_dir()


def test_sync_failure_rolls_back_commit_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0"])
    target = tmp_path / "plugins"
    fake = FakePipRunner([plugin_pkg()])
    run_sync(tmp_path, manifest, target, fake)
    before = snapshot(target)
    write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0", "second==1.0.0"])
    fake2 = FakePipRunner([plugin_pkg(), plugin_pkg(name="second")])
    original_rename = Path.rename

    def failing_rename(self: Path, destination: Path) -> Path:
        if self.name.startswith(".plugins.staging-"):
            raise OSError("simulated rename failure")
        return original_rename(self, destination)

    monkeypatch.setattr(Path, "rename", failing_rename)
    with pytest.raises(OSError, match="simulated rename failure"):
        run_sync(tmp_path, manifest, target, fake2)
    assert snapshot(target) == before
    assert staging_siblings(tmp_path, "plugins") == []


def test_sync_mountpoint_target_stages_and_commits_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0"])
    target = tmp_path / "plugins"
    target.mkdir()
    (target / "stale.txt").write_text("stale", encoding="utf-8")
    fake = FakePipRunner([plugin_pkg()])
    inode = target.stat().st_ino
    monkeypatch.setattr(os.path, "ismount", lambda path: Path(path) == target)

    result = run_sync(tmp_path, manifest, target, fake)

    assert result.changed is True
    assert target.stat().st_ino == inode
    assert fake.targets[0].parent == target
    assert not (target / "stale.txt").exists()
    assert (target / "fake-1.0.0.dist-info" / "METADATA").is_file()
    assert staging_siblings(tmp_path, "plugins") == []
    leftovers = [
        entry.name
        for entry in target.iterdir()
        if entry.name.startswith((".plugins.staging-", ".plugins.backup-"))
    ]
    assert leftovers == []


def test_sync_unwritable_target_parent_falls_back_to_staging_inside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0"])
    target = tmp_path / "plugins"
    target.mkdir()
    fake = FakePipRunner([plugin_pkg()])
    real_mkdtemp = tempfile.mkdtemp

    def deny_parent(*args: Any, **kwargs: Any) -> str:
        directory = kwargs.get("dir")
        if directory is not None and Path(directory) == tmp_path:
            raise PermissionError(13, "Permission denied")
        return cast(str, real_mkdtemp(*args, **kwargs))

    monkeypatch.setattr(tempfile, "mkdtemp", deny_parent)

    result = run_sync(tmp_path, manifest, target, fake)

    assert result.changed is True
    assert fake.targets[0].parent == target
    assert (target / "fake-1.0.0.dist-info" / "METADATA").is_file()


def test_sync_in_place_commit_rolls_back_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0"])
    target = tmp_path / "plugins"
    run_sync(tmp_path, manifest, target, FakePipRunner([plugin_pkg()]))
    before = snapshot(target)
    write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0", "second==1.0.0"])
    fake = FakePipRunner([plugin_pkg(), plugin_pkg(name="second")])
    monkeypatch.setattr(os.path, "ismount", lambda path: Path(path) == target)
    original_rename = Path.rename

    def failing_rename(self: Path, destination: Path) -> Path:
        if (
            self.parent.name.startswith(".plugins.staging-")
            and destination.name == ".plugins-state.json"
        ):
            raise OSError("simulated in-place swap failure")
        return original_rename(self, destination)

    monkeypatch.setattr(Path, "rename", failing_rename)

    with pytest.raises(OSError, match="simulated in-place swap failure"):
        run_sync(tmp_path, manifest, target, fake)

    assert snapshot(target) == before
    leftovers = [
        entry.name
        for entry in target.iterdir()
        if entry.name.startswith((".plugins.staging-", ".plugins.backup-"))
    ]
    assert leftovers == []


def test_sync_in_place_commit_rolls_back_files_and_dirs_after_swap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0"])
    target = tmp_path / "plugins"
    run_sync(tmp_path, manifest, target, FakePipRunner([plugin_pkg()]))
    before = snapshot(target)
    write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0", "second==1.0.0"])
    fake = FakePipRunner([plugin_pkg(), plugin_pkg(name="second")])
    monkeypatch.setattr(os.path, "ismount", lambda path: Path(path) == target)
    original_rmdir = Path.rmdir

    def failing_rmdir(self: Path) -> None:
        if self.name.startswith(".plugins.staging-"):
            raise OSError("simulated staging cleanup failure")
        original_rmdir(self)

    monkeypatch.setattr(Path, "rmdir", failing_rmdir)

    with pytest.raises(OSError, match="simulated staging cleanup failure"):
        run_sync(tmp_path, manifest, target, fake)

    assert snapshot(target) == before
    leftovers = [
        entry.name
        for entry in target.iterdir()
        if entry.name.startswith((".plugins.staging-", ".plugins.backup-"))
    ]
    assert leftovers == []


def test_sync_missing_target_does_not_fallback_to_parentless_staging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0"])
    target = tmp_path / "plugins"
    fake = FakePipRunner([plugin_pkg()])

    def deny_all(*args: Any, **kwargs: Any) -> str:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(tempfile, "mkdtemp", deny_all)

    with pytest.raises(PermissionError, match="Permission denied"):
        run_sync(tmp_path, manifest, target, fake)

    assert not target.exists()


def test_sync_target_is_file_and_staging_failure_cleans_up(
    tmp_path: Path,
) -> None:
    manifest = write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0"])
    file_target = tmp_path / "not-a-dir"
    file_target.write_text("x", encoding="utf-8")
    fake = FakePipRunner([plugin_pkg()])
    with pytest.raises(PluginSyncError, match="not a directory"):
        run_sync(tmp_path, manifest, file_target, fake)
    assert file_target.read_text(encoding="utf-8") == "x"

    def failing_pip(command: list[str]) -> None:
        raise PluginSyncError("pip exploded")

    with pytest.raises(PluginSyncError, match="pip exploded"):
        run_sync(tmp_path, manifest, tmp_path / "plugins", failing_pip)
    assert not (tmp_path / "plugins").exists()
    assert staging_siblings(tmp_path, "plugins") == []


# ---------------------------------------------------------------------------
# Core metadata / state / runner internals
# ---------------------------------------------------------------------------


def test_installed_core_versions_scans_and_excludes_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "plugins"
    target.mkdir()

    class FakeDist:
        def __init__(
            self, metadata: dict[str, str] | None, path: Path | None = None
        ) -> None:
            self.metadata = metadata
            self._path = path

    dists = [
        FakeDist({"Name": "Core_Lib", "Version": "1.2.0"}),
        FakeDist({"Name": "hidden", "Version": "9.9"}, target / "hidden.dist-info"),
        FakeDist({"Name": "bad", "Version": "not-a-version"}),
        FakeDist({}),
        FakeDist(None),
    ]
    monkeypatch.setattr(
        importlib.metadata,
        "distributions",
        lambda: iter(dists),
    )
    versions = plugin_sync._installed_core_versions(target)
    assert versions == {"core-lib": Version("1.2.0")}


def test_scan_distributions_branches(tmp_path: Path) -> None:
    assert plugin_sync._scan_distributions(tmp_path / "missing") == {}
    empty = tmp_path / "empty"
    empty.mkdir()
    assert plugin_sync._scan_distributions(empty) == {}
    missing_name = tmp_path / "missing-name.dist-info"
    missing_name.mkdir()
    (missing_name / "METADATA").write_text(
        "Metadata-Version: 2.1\nVersion: 1.0\n", encoding="utf-8"
    )
    assert plugin_sync._scan_distributions(tmp_path) == {}
    bad = tmp_path / "bad-1.0.dist-info"
    bad.mkdir()
    (bad / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: bad\nVersion: nope\n", encoding="utf-8"
    )
    with pytest.raises(PluginSyncError, match="invalid version 'nope'"):
        plugin_sync._scan_distributions(tmp_path)
    shutil.rmtree(bad)
    fresh = tmp_path / "fresh-1.0.dist-info"
    fresh.mkdir()
    (fresh / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: fresh\nVersion: 1.0\n", encoding="utf-8"
    )
    fresh_dists = plugin_sync._scan_distributions(tmp_path)
    assert fresh_dists["fresh"].version_text == "1.0"


def test_resolve_pip_python_candidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path / "base"
    (base / "bin").mkdir(parents=True)
    posix_python = base / "bin" / "python3"
    posix_python.write_text("", encoding="utf-8")
    monkeypatch.setattr(sys, "base_prefix", str(base))
    monkeypatch.setattr(sys, "platform", "linux")
    assert plugin_sync.resolve_pip_python() == str(posix_python)

    nt_base = tmp_path / "nt-base"
    nt_base.mkdir()
    nt_python = nt_base / "python.exe"
    nt_python.write_text("", encoding="utf-8")
    monkeypatch.setattr(sys, "base_prefix", str(nt_base))
    monkeypatch.setattr(sys, "platform", "win32")
    assert plugin_sync.resolve_pip_python() == str(nt_python)

    empty_base = tmp_path / "empty-base"
    empty_base.mkdir()
    monkeypatch.setattr(sys, "base_prefix", str(empty_base))
    monkeypatch.setattr(sys, "executable", "/fake/python")
    assert plugin_sync.resolve_pip_python() == "/fake/python"


def test_default_runner_and_sanitize(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    def fake_run(command: list[str], **kwargs: Any) -> SimpleNamespace:
        calls.append(command)
        assert kwargs["capture_output"] is True
        assert kwargs["text"] is True
        assert kwargs["check"] is False
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    plugin_sync._default_runner(["python", "-m", "pip"])
    assert calls == [["python", "-m", "pip"]]

    def failing_run(command: list[str], **kwargs: Any) -> SimpleNamespace:
        return SimpleNamespace(
            returncode=2,
            stdout="",
            stderr=(
                "\n".join(f"line {i}" for i in range(15))
                + "\nfetch https://user:secret@example.invalid/simple failed"
            ),
        )

    monkeypatch.setattr(subprocess, "run", failing_run)
    with pytest.raises(PluginSyncError) as exc_info:
        plugin_sync._default_runner(["python", "-m", "pip"])
    message = str(exc_info.value)
    assert "exit 2" in message
    assert "secret" not in message
    assert "https://***@example.invalid/simple" in message

    def empty_failure(command: list[str], **kwargs: Any) -> SimpleNamespace:
        return SimpleNamespace(returncode=1, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", empty_failure)
    with pytest.raises(PluginSyncError, match="pip failed \\(exit 1\\)$"):
        plugin_sync._default_runner(["python", "-m", "pip"])


def test_run_pip_wraps_oserror() -> None:
    def broken(command: list[str]) -> None:
        raise OSError("no such interpreter")

    with pytest.raises(PluginSyncError, match="cannot run pip"):
        plugin_sync._run_pip(broken, "/missing/python", ["install"])


def test_sync_rejects_invalid_injected_core_version(tmp_path: Path) -> None:
    manifest = write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0"])
    target = tmp_path / "plugins"
    fake = FakePipRunner([plugin_pkg()])
    with pytest.raises(PluginSyncError, match="invalid core version"):
        run_sync(
            tmp_path,
            manifest,
            target,
            fake,
            core={"subshim": "not-a-version"},
        )
    assert not target.exists()
    assert fake.calls == []


def test_sync_uses_default_core_metadata_and_injected_runner_none(
    tmp_path: Path,
) -> None:
    manifest = write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0"])
    target = tmp_path / "plugins"
    fake = FakePipRunner([plugin_pkg(requires=("subshim>=0.1",))])
    result = sync_plugins(
        manifest,
        target,
        constraints_path=tmp_path / "none",
        runner=fake,
        python_executable="/usr/bin/python3",
    )
    assert result.changed is True
    assert result.plugins == {"fake": "1.0.0"}


def test_resolve_target_variants(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert resolve_target(tmp_path) == tmp_path
    plug_dir = tmp_path / "plug dir"
    monkeypatch.setenv("SUBSHIM_PLUGINS_DIR", f"  {plug_dir}  ")
    assert resolve_target(None) == plug_dir
    monkeypatch.setenv("SUBSHIM_PLUGINS_DIR", "   ")
    with pytest.raises(PluginSyncError, match="SUBSHIM_PLUGINS_DIR"):
        resolve_target(None)
    monkeypatch.delenv("SUBSHIM_PLUGINS_DIR", raising=False)
    with pytest.raises(PluginSyncError, match="--target"):
        resolve_target(None)


# ---------------------------------------------------------------------------
# CLI `subshim plugins sync`
# ---------------------------------------------------------------------------


def _prepare_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: FakePipRunner
) -> tuple[Path, Path]:
    manifest = write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0"])
    target = tmp_path / "plugins"
    monkeypatch.setenv("SUBSHIM_PLUGINS_DIR", str(target))
    monkeypatch.setattr(
        plugin_sync, "DEFAULT_CONSTRAINTS_PATH", tmp_path / "no-constraints"
    )
    monkeypatch.setattr(
        plugin_sync,
        "_installed_core_versions",
        lambda _target: {"subshim": Version("1.4.1")},
    )
    monkeypatch.setattr(plugin_sync, "_default_runner", fake)
    return manifest, target


def test_cli_plugins_sync_success_and_noop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakePipRunner([plugin_pkg()])
    manifest, target = _prepare_cli(tmp_path, monkeypatch, fake)
    result = runner.invoke(app, ["plugins", "sync", "--manifest", str(manifest)])
    assert result.exit_code == 0, result.output
    assert "Synced 1 plugin(s)" in result.output
    assert (target / "fake-1.0.0.dist-info").is_dir()

    result = runner.invoke(app, ["plugins", "sync", "--manifest", str(manifest)])
    assert result.exit_code == 0, result.output
    assert "already up to date" in result.output
    assert len(fake.calls) == 1


def test_cli_plugins_sync_target_overrides_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakePipRunner([plugin_pkg()])
    manifest, _env_target = _prepare_cli(tmp_path, monkeypatch, fake)
    env_target = tmp_path / "env-target"
    busy_target = tmp_path / "busy-target"
    monkeypatch.setenv("SUBSHIM_PLUGINS_DIR", str(env_target))
    result = runner.invoke(
        app,
        [
            "plugins",
            "sync",
            "--manifest",
            str(manifest),
            "--target",
            str(busy_target),
        ],
    )
    assert result.exit_code == 0, result.output
    assert (busy_target / "fake-1.0.0.dist-info").is_dir()
    assert not env_target.exists()


def test_cli_plugins_sync_missing_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = write_manifest(tmp_path / "plugins.yaml", ["fake==1.0.0"])
    monkeypatch.delenv("SUBSHIM_PLUGINS_DIR", raising=False)
    result = runner.invoke(app, ["plugins", "sync", "--manifest", str(manifest)])
    assert result.exit_code != 0
    assert "SUBSHIM_PLUGINS_DIR" in result.output
    assert "Traceback" not in result.output


def test_cli_plugins_sync_error_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakePipRunner([plugin_pkg()])
    bad_manifest = tmp_path / "plugins.yaml"
    bad_manifest.write_text("plugins:\n  - fake>=1.0\n", encoding="utf-8")
    target = tmp_path / "plugins"
    monkeypatch.setenv("SUBSHIM_PLUGINS_DIR", str(target))
    monkeypatch.setattr(
        plugin_sync, "DEFAULT_CONSTRAINTS_PATH", tmp_path / "no-constraints"
    )
    monkeypatch.setattr(plugin_sync, "_default_runner", fake)
    result = runner.invoke(app, ["plugins", "sync", "--manifest", str(bad_manifest)])
    assert result.exit_code != 0
    assert "Error:" in result.output
    assert "exact pin" in result.output
    assert "Traceback" not in result.output
    assert not target.exists()
    assert fake.calls == []
