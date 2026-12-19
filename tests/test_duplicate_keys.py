"""Duplicate-key detection for library tracks (epic 4.6, task 4.6.1).

Proves: exact ISRC match; content_hash catches re-tagged copies; fuzzy is
off unless explicitly asked.
"""

from __future__ import annotations

from subshim.core.models import Track
from subshim.services.duplicate_keys import find_duplicate_keys


def _track(
    *,
    title: str = "Song",
    artist: str = "Artist",
    album: str | None = "Album",
    isrc: str | None = None,
    content_hash: str | None = None,
) -> Track:
    return Track(
        id="lib:1",
        provider="lib",
        title=title,
        artist=artist,
        album=album,
        duration_seconds=200,
        isrc=isrc,
        content_hash=content_hash,
    )


def test_empty_input_returns_empty() -> None:
    assert find_duplicate_keys([]) == []


def test_distinct_tracks_are_not_grouped() -> None:
    a = _track(isrc="USABC1234567", content_hash="sha256:aaa")
    b = _track(isrc="USABC7654321", content_hash="sha256:bbb")

    assert find_duplicate_keys([a, b]) == []


def test_isrc_duplicates_survive_re_encoding() -> None:
    # Same ISRC, different content hash (re-encoded): still duplicates.
    high = _track(isrc="USABC1234567", content_hash="sha256:aaa")
    low = _track(isrc="USABC1234567", content_hash="sha256:bbb")

    assert find_duplicate_keys([high, low]) == [[0, 1]]


def test_isrc_case_and_whitespace_are_normalized() -> None:
    high = _track(isrc=" usabc1234567 ", content_hash="sha256:aaa")
    low = _track(isrc="USABC1234567", content_hash="sha256:bbb")

    assert find_duplicate_keys([high, low]) == [[0, 1]]


def test_content_hash_catches_re_tagged_copies() -> None:
    # Same bytes (same hash), different ISRC: duplicates via content_hash.
    high = _track(isrc="USABC1234567", content_hash="sha256:same")
    low = _track(isrc="USABC7654321", content_hash="sha256:same")

    assert find_duplicate_keys([high, low]) == [[0, 1]]


def test_content_hash_without_isrc_still_matches() -> None:
    high = _track(isrc=None, content_hash="sha256:same")
    low = _track(isrc=None, content_hash="sha256:same")

    assert find_duplicate_keys([high, low]) == [[0, 1]]


def test_missing_hash_is_not_a_duplicate() -> None:
    high = _track(isrc=None, content_hash=None)
    low = _track(isrc=None, content_hash=None)

    assert find_duplicate_keys([high, low]) == []


def test_fuzzy_off_by_default() -> None:
    # Same normalized title/artist/album but no ISRC and no hash: not duplicates.
    high = _track(title="Song", artist="Artist", album="Album")
    low = _track(title="Song", artist="Artist", album="Album")

    assert find_duplicate_keys([high, low]) == []


def test_fuzzy_on_matches_normalized_metadata() -> None:
    high = _track(title="  Song  ", artist=" ARTIST ", album="Album")
    low = _track(title="song", artist="artist", album="ALBUM ")

    assert find_duplicate_keys([high, low], fuzzy=True) == [[0, 1]]


def test_fuzzy_flag_is_required_even_for_similar_tracks() -> None:
    high = _track(title="Song", artist="Artist", album="Album")
    low = _track(title="Song", artist="Artist", album="Album")

    assert find_duplicate_keys([high, low], fuzzy=False) == []
    assert find_duplicate_keys([high, low], fuzzy=True) == [[0, 1]]


def test_isrc_priority_over_hash_merge() -> None:
    # A and B share ISRC; B and C share hash: all three form one group.
    a = _track(isrc="USABC1234567", content_hash="sha256:aaa")
    b = _track(isrc="USABC1234567", content_hash="sha256:shared")
    c = _track(isrc="USABC7654321", content_hash="sha256:shared")

    assert find_duplicate_keys([a, b, c]) == [[0, 1, 2]]


def test_config_duplicate_fuzzy_defaults_false() -> None:
    from subshim.core.config import LibraryConfig

    assert LibraryConfig().duplicate_fuzzy is False


def test_keys_isrc_only_groups_by_isrc() -> None:
    # Same content hash but different ISRC: not duplicates when keys="isrc".
    a = _track(isrc="USABC1234567", content_hash="sha256:same")
    b = _track(isrc="USABC7654321", content_hash="sha256:same")

    assert find_duplicate_keys([a, b], keys="isrc") == []


def test_keys_hash_only_groups_by_hash() -> None:
    # Same content hash but different ISRC: duplicates when keys="hash".
    a = _track(isrc="USABC1234567", content_hash="sha256:same")
    b = _track(isrc="USABC7654321", content_hash="sha256:same")

    assert find_duplicate_keys([a, b], keys="hash") == [[0, 1]]


def test_keys_isrc_excludes_hash_merge() -> None:
    # A and B share ISRC; B and C share hash: with keys="isrc" only A,B group.
    a = _track(isrc="USABC1234567", content_hash="sha256:aaa")
    b = _track(isrc="USABC1234567", content_hash="sha256:shared")
    c = _track(isrc="USABC7654321", content_hash="sha256:shared")

    assert find_duplicate_keys([a, b, c], keys="isrc") == [[0, 1]]


def test_keys_hash_excludes_isrc_merge() -> None:
    # A and B share hash; B and C share ISRC: with keys="hash" only A,B group.
    a = _track(isrc="USABC1234567", content_hash="sha256:same")
    b = _track(isrc="USABC7654321", content_hash="sha256:same")
    c = _track(isrc="USABC7654321", content_hash="sha256:other")

    assert find_duplicate_keys([a, b, c], keys="hash") == [[0, 1]]


def test_keys_none_matches_default_behavior() -> None:
    a = _track(isrc="USABC1234567", content_hash="sha256:same")
    b = _track(isrc="USABC7654321", content_hash="sha256:same")

    assert find_duplicate_keys([a, b], keys=None) == [[0, 1]]


def test_keys_invalid_raises_value_error() -> None:
    a = _track(isrc="USABC1234567", content_hash="sha256:aaa")
    b = _track(isrc="USABC7654321", content_hash="sha256:bbb")

    try:
        find_duplicate_keys([a, b], keys="fuzzy")  # type: ignore[arg-type]
    except ValueError as exc:
        assert "fuzzy" in str(exc)
    else:
        raise AssertionError("expected ValueError for invalid keys value")
