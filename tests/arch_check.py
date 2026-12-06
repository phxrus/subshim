"""Architecture boundary checks - run in CI to enforce layer separation."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

FORBIDDEN_IN_SERVICE = {
    "fastapi",
    "starlette",
    "pydantic_settings",
    "structlog",
    "uvicorn",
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
}

ALLOWED_IN_CORE = {
    "pydantic",
    "pydantic_settings",
    "structlog",  # only in config.py
}


def check_file(
    filepath: Path, forbidden: set[str], allowed: set[str] | None = None
) -> list[str]:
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


def check_layer(layer_path: Path, forbidden: set[str], layer_name: str) -> list[str]:
    """Check all Python files in a layer."""
    violations = []
    for py_file in layer_path.rglob("*.py"):
        if "__pycache__" in str(py_file):
            continue
        violations.extend(check_file(py_file, forbidden))
    return violations


def main() -> int:
    base = Path("src/subshim")

    all_violations = []

    # Check core/
    core_violations = check_layer(base / "core", FORBIDDEN_IN_CORE, "core")
    all_violations.extend(core_violations)

    # Check services/
    services_violations = check_layer(
        base / "services", FORBIDDEN_IN_SERVICE, "services"
    )
    all_violations.extend(services_violations)

    # Check providers/
    providers_violations = check_layer(
        base / "providers", FORBIDDEN_IN_PROVIDER, "providers"
    )
    all_violations.extend(providers_violations)

    # Check storage/
    storage_violations = check_layer(base / "storage", FORBIDDEN_IN_STORAGE, "storage")
    all_violations.extend(storage_violations)

    # Check api/ - should NOT import from providers, storage directly
    api_forbidden = {
        "subshim.providers",
        "subshim.storage",
        "subshim.core.tagger",
        "subshim.core.path_template",
    }
    api_violations = check_layer(base / "api", api_forbidden, "api")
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
