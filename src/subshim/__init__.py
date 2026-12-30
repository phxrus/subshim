"""Subshim — a thin Subsonic to external music sources shim."""

__all__ = ["__version__", "__commit_id__", "build_commit"]

import os
import shutil
import subprocess
from contextlib import suppress
from importlib.metadata import version
from pathlib import Path

__version__: str = version("subshim")


def _packaged_commit_id() -> str | None:
    """Return the commit id baked into the distribution, if present.

    setuptools-scm writes the full commit node into ``_version.py`` at build
    time. Source trees without a generated ``_version.py`` return ``None``;
    ``build_commit()`` then falls back to the environment or git.
    """
    try:
        from subshim import _version
    except ImportError:
        return None
    return _version.__commit_id__


__commit_id__: str | None = _packaged_commit_id()


def build_commit() -> str:
    """Return the short commit hash for the startup banner (R6).

    Prefers ``SUBSHIM_COMMIT`` (baked into container images at build time),
    then the commit id baked into the built distribution by setuptools-scm,
    then falls back to the checked-out git repository for source runs.
    Returns ``"unknown"`` when none is available.
    """
    env = os.environ.get("SUBSHIM_COMMIT", "").strip()
    if env:
        return env
    if __commit_id__:
        return __commit_id__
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
