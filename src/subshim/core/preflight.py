"""Startup preflight for writable runtime directories (1.5.0 B1a)."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from subshim.core.config import Settings

_UID_HINT = (
    "mounted volumes/dirs must be writable by uid 1000 (container runs as uid 1000)"
)


class PreflightError(RuntimeError):
    """A required runtime directory cannot be created or is not writable."""


def runtime_dirs(
    settings: Settings, env: Mapping[str, str] | None = None
) -> list[Path]:
    """Return the effective runtime directories from config and environment."""
    env = os.environ if env is None else env
    dirs: list[Path] = []
    if settings.storage.sqlite_path:
        dirs.append(Path(settings.storage.sqlite_path).parent)
    dirs.append(Path(settings.download.downloads_dir))
    dirs.append(Path(settings.download.persisted_dir))
    if settings.storage.cover_cache_dir:
        dirs.append(Path(settings.storage.cover_cache_dir))
    plugins_dir = env.get("SUBSHIM_PLUGINS_DIR", "").strip()
    if plugins_dir:
        dirs.append(Path(plugins_dir))
    return dirs


def ensure_writable_dir(path: Path) -> None:
    """Create ``path`` if missing and verify that it is a writable directory."""
    if path.exists() and not path.is_dir():
        raise PreflightError(
            f"Startup preflight failed: runtime path {path} exists and is not a "
            f"directory; {_UID_HINT}"
        )
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise PreflightError(
            f"Startup preflight failed: cannot create runtime directory {path}: "
            f"{exc}; {_UID_HINT}"
        ) from exc
    if not path.is_dir():
        raise PreflightError(
            f"Startup preflight failed: runtime path {path} is not a directory; "
            f"{_UID_HINT}"
        )
    try:
        fd, probe = tempfile.mkstemp(dir=path, prefix=".subshim-preflight-")
        try:
            os.close(fd)
        finally:
            Path(probe).unlink(missing_ok=True)
    except OSError as exc:
        raise PreflightError(
            f"Startup preflight failed: runtime directory {path} is not writable: "
            f"{exc}; {_UID_HINT}"
        ) from exc


def preflight_runtime_dirs(
    settings: Settings, env: Mapping[str, str] | None = None
) -> None:
    """Create and verify every effective runtime directory before serving."""
    for path in runtime_dirs(settings, env):
        ensure_writable_dir(path)
