"""Extended-M3U8 rendering, parsing and atomic writes (ADR-0021).

Pure helpers with no provider, storage or configuration dependencies.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Sequence
from pathlib import Path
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


def path_line(local_path: Path, base_dir: Path | None = None) -> str:
    """Render one local path as an M3U8 path line.

    A relative path is already an M3U8 path line and is returned as POSIX
    separators. An absolute path is rendered relative to ``base_dir`` (the
    m3u8 file's parent directory) with ``os.path.relpath``; when that is not
    computable (for example paths on different Windows drives, or a missing
    ``base_dir``) only the file name is used.
    """
    if not local_path.is_absolute():
        return local_path.as_posix()
    if base_dir is None:
        return local_path.name
    try:
        relative = os.path.relpath(local_path, start=base_dir)
    except ValueError:
        return local_path.name
    return Path(relative).as_posix()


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
