"""Orphan sweep for stale ``.part``/``.tagging`` temp files in the downloads dir."""

from __future__ import annotations

import os
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import structlog

from subshim.core.metrics import get_metrics

logger = structlog.get_logger()


def _is_temp_name(name: str) -> bool:
    """Return whether ``name`` is a download temp file (``.part`` or ``.tagging``)."""
    return name.endswith(".part") or ".tagging." in name or name.endswith(".tagging")


def _temp_kind(name: str) -> str:
    """Return the bounded metric kind for a temp filename."""
    if name.endswith(".part"):
        return ".part"
    return ".tagging"


class OrphanSweeper:
    """Deletes orphaned ``.part``/``.tagging`` temp files older than a threshold.

    Only regular files under ``downloads_dir`` are considered; symlinks,
    directories and anything outside ``downloads_dir`` are ignored. A temp path
    belonging to an active/in-flight download (via ``is_active_temp``) is never
    deleted, even if it is older than the threshold. A missing file or a failed
    unlink never crashes the sweep.
    """

    def __init__(
        self,
        downloads_dir: Path,
        max_age_seconds: int,
        is_active_temp: Callable[[Path], bool] | None = None,
    ) -> None:
        self._downloads_dir = downloads_dir
        self._max_age_seconds = max_age_seconds
        self._is_active_temp = is_active_temp or (lambda path: False)

    async def sweep(self) -> dict[str, list[str]]:
        """Remove orphan temp files older than ``max_age_seconds``.

        Returns:
            ``{"removed": [...], "failed": [...]}`` lists of local paths.
        """
        if self._max_age_seconds <= 0:
            return {"removed": [], "failed": []}

        now = datetime.now(UTC)
        removed: list[str] = []
        failed: list[str] = []

        for root, dirs, files in os.walk(self._downloads_dir, followlinks=False):
            # Do not descend into symlinked directories (never follow symlinks).
            dirs[:] = [d for d in dirs if not (Path(root) / d).is_symlink()]
            for name in files:
                if not _is_temp_name(name):
                    continue
                path = Path(root) / name
                try:
                    if not path.is_file() or path.is_symlink():
                        continue
                    if self._is_active_temp(path):
                        continue
                    mtime = path.stat().st_mtime
                    age = (now - datetime.fromtimestamp(mtime, tz=UTC)).total_seconds()
                    if age < self._max_age_seconds:
                        continue
                    path.unlink()
                    try:
                        get_metrics().download_swept(_temp_kind(name))
                    except Exception:
                        logger.warning(
                            "download_orphan_sweep_metrics_failed",
                            path=str(path),
                            exc_info=True,
                        )
                    removed.append(str(path))
                    logger.info(
                        "download_orphan_swept",
                        path=str(path),
                        age_seconds=round(age),
                    )
                except FileNotFoundError:
                    # Race: the file disappeared before deletion — not an error.
                    continue
                except OSError as exc:
                    failed.append(str(path))
                    logger.warning(
                        "download_orphan_sweep_failed",
                        path=str(path),
                        error=str(exc),
                    )

        return {
            "removed": sorted(removed),
            "failed": sorted(failed),
        }
