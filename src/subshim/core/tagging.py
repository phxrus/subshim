"""Write tags to audio files via the mutagen tagging adapter.

The implementation lives in ``subshim.adapters.tagging`` - the one module
allowed to import ``mutagen`` - so that ``core/`` stays free of third-party
imports (AGENTS.md §1). Public callers keep using ``subshim.core.tagging``.

Supported formats: .mp3 (ID3v2.4), .ogg/.opus (Vorbis comment),
.flac (Vorbis comment + Picture), .m4a/.m4b/.mp4 (MP4 atoms).

Function apply_tags() appends tags from TrackMetadata without
overwriting existing ones. Cover art is embedded only when
embed_cover=True and is not written if the cover exceeds
cover_max_size bytes (not truncated, to avoid saving corrupted images).
For MP4, ISRC is written in the non-standard atom
``----:com.apple.iTunes:ISRC`` (readers without free-form atom support
won't see it — documented as a conscious limitation, not a silent skip).

Errors (no file, unreadable file, unknown format) propagate upwards —
the caller logs them.
"""

from __future__ import annotations

from pathlib import Path

from subshim.adapters.tagging import SUPPORTED_SUFFIXES, AudioFileInfo
from subshim.adapters.tagging import apply_tags as _apply_tags
from subshim.adapters.tagging import read_audio_info as _read_audio_info
from subshim.core.models import TrackMetadata

__all__ = ["SUPPORTED_SUFFIXES", "AudioFileInfo", "apply_tags", "read_audio_info"]


def apply_tags(
    path: Path,
    metadata: TrackMetadata,
    *,
    embed_cover: bool = True,
    cover_bytes: bytes | None = None,
    cover_max_size: int = 1048576,
    r128: float | None = None,
    lyrics: str | None = None,
) -> None:
    """Write/append tags to a file from metadata (format by extension).

    r128 is the integrated loudness (LUFS). TrackMetadata does not store
    r128, so the value is passed in explicitly (epic 2.5 / the MusicBrainz
    enricher will supply it); when None, no tag is written.

    When ``lyrics`` is a non-empty string, the format's lyrics field is
    written and any previous value is replaced; None or an empty string
    leaves the lyrics field untouched.
    """
    _apply_tags(
        path,
        metadata,
        embed_cover=embed_cover,
        cover_bytes=cover_bytes,
        cover_max_size=cover_max_size,
        r128=r128,
        lyrics=lyrics,
    )


def read_audio_info(path: Path) -> AudioFileInfo | None:
    """Read the real bitrate/codec of an audio file; None if unreadable."""
    return _read_audio_info(path)
