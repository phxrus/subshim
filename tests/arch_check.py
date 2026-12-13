"""Architecture boundary checks - run in CI to enforce layer separation."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

FORBIDDEN_IN_SERVICE = {
    "fastapi",
    "starlette",
    "pydantic_settings",
    "uvicorn",
    "httpx",
}

FORBIDDEN_IN_PROVIDER = {
    "fastapi",
    "starlette",
    "pydantic_settings",
    "structlog",
    "uvicorn",
}

FORBIDDEN_IN_STORAGE = {
    "fastapi",
    "starlette",
    "pydantic_settings",
    "structlog",
    "uvicorn",
    "httpx",
}

FORBIDDEN_IN_CORE = {
    "fastapi",
    "starlette",
    "uvicorn",
    "httpx",
    "mutagen",
    "structlog",
}

# Exact legacy exemptions for the follow-up item "remove-structlog-from-core".
# Each entry is a full path relative to src/subshim; no directories or globs.
# If an exempted file stops importing structlog, the check fails as stale so
# the ratchet cannot rot.
STRUCTLOG_EXEMPT_IN_CORE = {
    # remove-structlog-from-core: move plugin discovery logging off structlog.
    "core/plugin_discovery.py": "remove-structlog-from-core",
    # remove-structlog-from-core: move provider registry logging off structlog.
    "core/provider_registry.py": "remove-structlog-from-core",
}

# Exact legacy exemptions for the follow-up item "remove-httpx-from-services-and-api".
# Each entry is a full path relative to src/subshim; no directories or globs.
# If an exempted file stops importing httpx, the check fails as stale so
# the ratchet cannot rot.
HTTPX_EXEMPT_IN_SERVICE = {
    # remove-httpx-from-services-and-api: move MusicBrainz HTTP off httpx.
    "services/enrichment.py": "remove-httpx-from-services-and-api",
}
HTTPX_EXEMPT_IN_API = {
    # remove-httpx-from-services-and-api: move the relay client off httpx.
    "api/routers/relay.py": "remove-httpx-from-services-and-api",
}


def check_file(filepath: Path, forbidden: set[str]) -> list[str]:
    """Check a Python file for forbidden imports."""
    violations = []
    try:
        tree = ast.parse(filepath.read_text(encoding="utf-8"))
    except SyntaxError as e:
        violations.append(f"{filepath}: Syntax error - {e}")
        return violations

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                module = alias.name.split(".")[0]
                if module in forbidden:
                    violations.append(
                        f"{filepath}: imports forbidden module '{alias.name}'"
                    )
        elif isinstance(node, ast.ImportFrom) and node.module:
            module = node.module.split(".")[0]
            if module in forbidden:
                violations.append(
                    f"{filepath}: imports from forbidden module '{node.module}'"
                )

    return violations


def check_layer(
    base: Path,
    layer_path: Path,
    forbidden: set[str],
    layer_name: str,
    exemptions: dict[str, str] | None = None,
) -> list[str]:
    """Check all Python files in a layer.

    ``exemptions`` maps a relative file path (relative to ``src/subshim``) to a
    follow-up ticket. Exempted files still fail the check if they no longer
    import the forbidden module (stale-guard ratchet); otherwise they are
    checked with the forbidden module removed from the set.
    """
    violations = []
    exemptions = exemptions or {}
    for py_file in layer_path.rglob("*.py"):
        if "__pycache__" in str(py_file):
            continue
        relative = py_file.relative_to(base).as_posix()
        follow_up = exemptions.get(relative)
        if follow_up is None:
            violations.extend(check_file(py_file, forbidden))
            continue
        if not imports_module(py_file, "httpx"):
            violations.append(
                f"{py_file}: stale httpx exemption for '{follow_up}'; "
                "the import is gone, delete this exemption"
            )
        violations.extend(check_file(py_file, forbidden - {"httpx"}))
    return violations


def imports_module(filepath: Path, module: str) -> bool:
    """Return True when the file imports the given top-level module."""
    try:
        tree = ast.parse(filepath.read_text(encoding="utf-8"))
    except SyntaxError:
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(alias.name.split(".")[0] == module for alias in node.names):
                return True
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module.split(".")[0] == module:
                return True
    return False


def check_core(base: Path) -> list[str]:
    """Check core/ with exact-file structlog exemptions and a stale guard."""
    violations = []
    for py_file in (base / "core").rglob("*.py"):
        if "__pycache__" in str(py_file):
            continue
        relative = py_file.relative_to(base).as_posix()
        follow_up = STRUCTLOG_EXEMPT_IN_CORE.get(relative)
        if follow_up is None:
            violations.extend(check_file(py_file, FORBIDDEN_IN_CORE))
            continue
        if not imports_module(py_file, "structlog"):
            violations.append(
                f"{py_file}: stale structlog exemption for '{follow_up}'; "
                "the import is gone, delete this exemption"
            )
        violations.extend(check_file(py_file, FORBIDDEN_IN_CORE - {"structlog"}))
    return violations


def main() -> int:
    base = Path("src/subshim")

    all_violations = []

    # Check core/
    core_violations = check_core(base)
    all_violations.extend(core_violations)

    # Check services/ - httpx allowed only via ratchet exemptions
    services_violations = check_layer(
        base,
        base / "services",
        FORBIDDEN_IN_SERVICE,
        "services",
        exemptions=HTTPX_EXEMPT_IN_SERVICE,
    )
    all_violations.extend(services_violations)

    # Check providers/
    providers_violations = check_layer(
        base, base / "providers", FORBIDDEN_IN_PROVIDER, "providers"
    )
    all_violations.extend(providers_violations)

    # Check storage/
    storage_violations = check_layer(
        base, base / "storage", FORBIDDEN_IN_STORAGE, "storage"
    )
    all_violations.extend(storage_violations)

    # Check api/ - should NOT import from providers, storage directly
    api_forbidden = {
        "subshim.providers",
        "subshim.storage",
        "subshim.core.tagger",
        "subshim.core.path_template",
        "httpx",
    }
    api_violations = check_layer(
        base, base / "api", api_forbidden, "api", exemptions=HTTPX_EXEMPT_IN_API
    )
    all_violations.extend(api_violations)

    if all_violations:
        print("ERROR: Architecture violations found:")
        for v in all_violations:
            print(f"  {v}")
        return 1

    print("OK: Architecture check passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
