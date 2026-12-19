"""Duplicate-key detection for library tracks (epic 4.6, task 4.6.1).

Three keys, in priority order:

1. ``isrc`` — exact match of a non-empty ISRC. Survives re-encoding because
   the ISRC lives in the file metadata, not in the bytes.
2. ``content_hash`` — exact match of a non-empty content hash. Catches
   re-tagged copies: same bytes, different tags.
3. ``fuzzy`` — normalized ``(title, artist, album)`` match. The only key that
   can be wrong, so it is opt-in: disabled unless ``fuzzy=True``.

Tracks are grouped with union-find: any two tracks sharing a key are
duplicates, and groups merge transitively across keys. Singletons are omitted
from the result.
"""

from __future__ import annotations

from subshim.core.models import Track


def find_duplicate_keys(
    tracks: list[Track],
    *,
    fuzzy: bool = False,
    keys: str | None = None,
) -> list[list[int]]:
    """Return groups of duplicate track indices.

    Each group is a list of indices into ``tracks``; singletons are omitted.
    Groups are ordered by their first member's index. Members within a group
    keep index order (ascending), so the output is deterministic for a given
    input order.

    Parameters
    ----------
    tracks:
        Library tracks to scan for duplicates.
    fuzzy:
        Enable the fuzzy key (normalized title/artist/album). Off by default
        because it can match different recordings.
    keys:
        Restrict which keys participate. ``"isrc"`` enables only the ISRC key,
        ``"hash"`` enables only the content-hash key, ``None`` enables all
        keys (ISRC, content hash, and fuzzy when ``fuzzy=True``). The CLI's
        ``library duplicates`` passes ``"isrc"`` or ``"hash"``; ``fuzzy`` is
        not exposed by that command.
    """
    if keys not in (None, "isrc", "hash"):
        raise ValueError(f"Invalid keys value: {keys!r}. Use 'isrc', 'hash', or None.")

    if not tracks:
        return []

    parent = list(range(len(tracks)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(left: int, right: int) -> None:
        root_left, root_right = find(left), find(right)
        if root_left == root_right:
            return
        kept, dropped = min(root_left, root_right), max(root_left, root_right)
        parent[dropped] = kept

    def _isrc(track: Track) -> str | None:
        if track.isrc is None:
            return None
        isrc = track.isrc.strip().upper()
        return isrc or None

    def _normalize(value: str) -> str:
        return " ".join(value.split()).casefold()

    def _normalize_album(value: str | None) -> str | None:
        if value is None:
            return None
        normalized = _normalize(value)
        return normalized or None

    def _same_isrc(left: Track, right: Track) -> bool:
        left_isrc = _isrc(left)
        right_isrc = _isrc(right)
        return bool(left_isrc) and left_isrc == right_isrc

    def _same_hash(left: Track, right: Track) -> bool:
        return left.content_hash is not None and left.content_hash == right.content_hash

    def _fuzzy_match(left: Track, right: Track) -> bool:
        return (
            _normalize(left.title) == _normalize(right.title)
            and _normalize(left.artist) == _normalize(right.artist)
            and _normalize_album(left.album) == _normalize_album(right.album)
        )

    def is_duplicate(left: Track, right: Track) -> bool:
        if keys in (None, "isrc") and _same_isrc(left, right):
            return True
        if keys in (None, "hash") and _same_hash(left, right):
            return True
        if keys is None and fuzzy and _fuzzy_match(left, right):
            return True
        return False

    for i in range(len(tracks)):
        for j in range(i + 1, len(tracks)):
            if find(i) == find(j):
                continue
            if is_duplicate(tracks[i], tracks[j]):
                union(i, j)

    groups: dict[int, list[int]] = {}
    for index in range(len(tracks)):
        groups.setdefault(find(index), []).append(index)

    return [group for group in groups.values() if len(group) > 1]
