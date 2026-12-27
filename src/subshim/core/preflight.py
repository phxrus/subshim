"""Startup preflight for runtime directories (1.5.0 B1a)."""

from __future__ import annotations

import errno
import os
import shutil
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


def _plugins_dir_path(env: Mapping[str, str]) -> Path | None:
    value = env.get("SUBSHIM_PLUGINS_DIR", "").strip()
    return Path(value) if value else None


def _errno_code(exc: OSError) -> int:
    return exc.errno if exc.errno is not None else errno.EIO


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
    plugins_dir = _plugins_dir_path(env)
    if plugins_dir is not None:
        dirs.append(plugins_dir)
    return dirs


def ensure_writable_dir(path: Path) -> None:
    """Create ``path`` if missing and verify that it is a writable directory."""
    if path.exists() and not path.is_dir():
        raise PreflightError(
            f"Startup preflight failed: runtime path {path} exists and is not a "
            f"directory (errno={errno.ENOTDIR}); {_UID_HINT}"
        )
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise PreflightError(
            f"Startup preflight failed: cannot create runtime directory {path}: "
            f"{exc} (errno={_errno_code(exc)}); {_UID_HINT}"
        ) from exc
    if not path.is_dir():
        raise PreflightError(
            f"Startup preflight failed: runtime path {path} is not a directory "
            f"(errno={errno.ENOTDIR}); {_UID_HINT}"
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
            f"{exc} (errno={_errno_code(exc)}); {_UID_HINT}"
        ) from exc


def ensure_plugins_dir(path: Path) -> None:
    """Create ``path`` if missing; an existing directory may be read-only.

    The plugins directory is an input at serve time: compose mounts it as
    ``./plugins:/plugins:ro``. Only ``subshim plugins sync`` writes to it, so a
    read-only directory must pass preflight instead of failing with a write
    probe. A missing directory is still created when possible.
    """
    if path.exists() and not path.is_dir():
        raise PreflightError(
            f"Startup preflight failed: plugins path {path} exists and is not a "
            f"directory (errno={errno.ENOTDIR}); {_UID_HINT}"
        )
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise PreflightError(
            f"Startup preflight failed: cannot create plugins directory {path}: "
            f"{exc} (errno={_errno_code(exc)}); {_UID_HINT}"
        ) from exc
    if not path.is_dir():
        raise PreflightError(
            f"Startup preflight failed: plugins path {path} is not a directory "
            f"(errno={errno.ENOTDIR}); {_UID_HINT}"
        )


def preflight_runtime_dirs(
    settings: Settings, env: Mapping[str, str] | None = None
) -> None:
    """Create and verify every effective runtime directory before serving."""
    env = os.environ if env is None else env
    plugins_dir = _plugins_dir_path(env)
    dirs = runtime_dirs(settings, env)
    for path in dirs:
        if path != plugins_dir:
            ensure_writable_dir(path)
    if plugins_dir is not None:
        ensure_plugins_dir(plugins_dir)

    min_free_bytes = settings.download.min_free_bytes
    if min_free_bytes <= 0:
        return
    for path in dirs:
        if path == plugins_dir:
            continue
        try:
            usage = shutil.disk_usage(path)
        except OSError as exc:
            raise PreflightError(
                f"Startup preflight failed: cannot check free space for {path}: "
                f"{exc} (errno={_errno_code(exc)}); {_UID_HINT}"
            ) from exc
        if usage.free < min_free_bytes:
            raise PreflightError(
                f"Startup preflight failed: insufficient free space on {path}: "
                f"{usage.free} bytes available, download.min_free_bytes requires "
                f"{min_free_bytes} (errno={errno.ENOSPC}); {_UID_HINT}"
            )
