"""Subshim — a thin Subsonic to external music sources shim."""

__all__ = ["__version__", "build_commit"]

import os
import shutil
import subprocess
from contextlib import suppress
from importlib.metadata import version
from pathlib import Path

__version__: str = version("subshim")


def build_commit() -> str:
    """Return the short commit hash for the startup banner (R6).

    Prefers ``SUBSHIM_COMMIT`` (baked into container images at build time),
    then falls back to the checked-out git repository for source runs.
    Returns ``"unknown"`` when neither is available.
    """
    env = os.environ.get("SUBSHIM_COMMIT", "").strip()
    if env:
        return env
    repo_root = Path(__file__).resolve().parent.parent.parent
    if not (repo_root / ".git").exists():
        return "unknown"
    git = shutil.which("git")
    if git is None:
        return "unknown"
    with suppress(OSError, subprocess.SubprocessError):
        completed = subprocess.run(  # noqa: S603 - fixed argv list, no shell
            [git, "-C", str(repo_root), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        sha = completed.stdout.strip()
        if completed.returncode == 0 and sha:
            return sha
    return "unknown"
