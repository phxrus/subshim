"""Extended-M3U8 rendering, parsing and atomic writes (ADR-0021).

Pure helpers with no provider, storage or configuration dependencies.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Sequence
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Protocol


class M3U8Entry(Protocol):
    """The entry fields needed to render one M3U8 item."""

    @property
    def artist(self) -> str: ...

    @property
    def title(self) -> str: ...

    @property
    def duration_seconds(self) -> int | None: ...

    @property
    def local_path(self) -> Path | None: ...


def _sanitize(value: str) -> str:
    """Replace line breaks in a text field with a single space."""
    return value.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")


def _is_posix_style(raw: str) -> bool:
    """Whether a path string uses a POSIX root."""
    return raw.startswith("/")


def _is_windows_style(raw: str) -> bool:
    """Whether a path string uses a Windows drive or root."""
    return raw.startswith("\\") or bool(PureWindowsPath(raw).drive)


def _absolute_base(base_dir: Path) -> str:
    """Return ``base_dir`` as an absolute path string.

    ``base_dir`` is documented as the m3u8 file's parent directory and is
    passed absolute by callers (see ``playlist_sync.py``). It is used as-is:
    a relative ``base_dir`` is never resolved against ``Path.cwd()``, which
    would be host-dependent and is a known Windows CI failure mode
    (see #277). Only absolute base_dir strings participate in relative-path
    computation; anything else falls back to the file name in
    :func:`path_line`.
    """
    return str(base_dir)


def _relative_parts(
    start: tuple[str, ...],
    target: tuple[str, ...],
    *,
    casefold: bool,
) -> str:
    """Build a POSIX relative path from two component sequences."""

    def same(left: str, right: str) -> bool:
        return left.casefold() == right.casefold() if casefold else left == right

    common = 0
    while (
        common < len(start)
        and common < len(target)
        and same(start[common], target[common])
    ):
        common += 1
    parts = [".."] * (len(start) - common)
    parts.extend(target[common:])
    return "/".join(parts) if parts else "."


def _windows_relpath(local: PureWindowsPath, base: PureWindowsPath) -> str | None:
    """POSIX relative path between two Windows paths, or None if impossible."""
    if local.drive.casefold() != base.drive.casefold() or local.root != base.root:
        return None
    return _relative_parts(base.parts[1:], local.parts[1:], casefold=True)


def path_line(local_path: Path, base_dir: Path | None = None) -> str:
    """Render one local path as an M3U8 path line.

    The logic is pure path handling and works the same on POSIX and Windows:
    POSIX-style and Windows-style path strings are both recognized, and the
    output always uses forward slashes. A relative path is already an M3U8
    path line and is returned with POSIX separators. An absolute path (POSIX
    root, Windows drive, or UNC share) is rendered relative to ``base_dir``
    (the m3u8 file's parent directory); when that is not computable (for
    example different Windows drives, or a missing ``base_dir``) only the
    file name is used. ``base_dir`` is used as-is: a relative ``base_dir``
    is never resolved against the process working directory, so output does
    not depend on host cwd.
    """
    raw = str(local_path)
    if _is_posix_style(raw):
        local_posix = PurePosixPath(raw)
        if base_dir is not None:
            base_raw = _absolute_base(base_dir)
            if _is_posix_style(base_raw):
                return _relative_parts(
                    PurePosixPath(base_raw).parts,
                    local_posix.parts,
                    casefold=False,
                )
        return local_posix.name
    if _is_windows_style(raw):
        local_windows = PureWindowsPath(raw)
        if base_dir is not None:
            base_raw = _absolute_base(base_dir)
            if _is_windows_style(base_raw):
                relative = _windows_relpath(local_windows, PureWindowsPath(base_raw))
                if relative is not None:
                    return relative
        return local_windows.name
    return PurePosixPath(raw.replace("\\", "/")).as_posix()


def render_m3u8(entries: Sequence[M3U8Entry], base_dir: Path | None = None) -> str:
    """Render extended M3U8 text from entries that have a local path.

    Entries with ``local_path is None`` are skipped: a missing local file is
    never written. Output is deterministic: ``#EXTM3U`` first, then one
    ``#EXTINF:<duration or -1>,<artist> - <title>`` line and one path line per
    entry, ending with a newline. Newlines in artist and title are replaced
    with a space.
    """
    lines = ["#EXTM3U"]
    for entry in entries:
        if entry.local_path is None:
            continue
        duration = -1 if entry.duration_seconds is None else entry.duration_seconds
        artist = _sanitize(entry.artist)
        title = _sanitize(entry.title)
        lines.append(f"#EXTINF:{duration},{artist} - {title}")
        lines.append(path_line(entry.local_path, base_dir))
    return "\n".join(lines) + "\n"


def parse_m3u8(text: str) -> list[str]:
    """Return the ordered path lines from M3U8 text.

    Blank lines and lines starting with ``#`` (directives such as ``#EXTM3U``
    and ``#EXTINF``) are ignored.
    """
    paths: list[str] = []
    for raw in text.removeprefix("\ufeff").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        paths.append(line)
    return paths


def write_m3u8_atomic(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` atomically, creating parent directories.

    The content is written to a temporary file in the destination directory
    and moved into place with ``os.replace``. On failure the temporary file is
    removed and the destination is left untouched.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
