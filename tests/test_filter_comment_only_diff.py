"""Self-test for scripts/filter_comment_only_diff.py proving both directions:

1. Comment-only changed lines are filtered out (pass the gate).
2. Real code changed lines are retained (do not silently weaken the gate).
"""

from __future__ import annotations

import sys

sys.path.insert(0, "scripts")

from filter_comment_only_diff import filter_comment_only  # noqa: E402


def test_comment_only_change_passes_gate() -> None:
    """A diff touching only comments produces an empty filtered diff."""
    diff = (
        "diff --git a/foo.py b/foo.py\n"
        "index 1111111..2222222 100644\n"
        "--- a/foo.py\n"
        "+++ b/foo.py\n"
        "@@ -1,3 +1,4 @@\n"
        " def foo():\n"
        "+    # noqa: S101  (comment-only change)\n"
        " return 1\n"
    )
    assert filter_comment_only(diff) == ""


def test_comment_only_hunk_among_others_is_dropped() -> None:
    """A file block whose only hunk is comment-only is dropped entirely."""
    diff = (
        "diff --git a/foo.py b/foo.py\n"
        "index 1111111..2222222 100644\n"
        "--- a/foo.py\n"
        "+++ b/foo.py\n"
        "@@ -1,2 +1,3 @@\n"
        " def foo():\n"
        "+    # docstring reason\n"
        " return 1\n"
    )
    assert filter_comment_only(diff) == ""


def test_real_code_change_is_retained() -> None:
    """A diff adding real code is retained (gate is not silently weakened)."""
    diff = (
        "diff --git a/foo.py b/foo.py\n"
        "index 1111111..2222222 100644\n"
        "--- a/foo.py\n"
        "+++ b/foo.py\n"
        "@@ -1,3 +1,4 @@\n"
        " def foo():\n"
        "     return 1\n"
        "+    x = 2\n"
    )
    result = filter_comment_only(diff)
    assert "diff --git a/foo.py b/foo.py" in result
    assert "+    x = 2" in result


def test_mixed_hunk_retains_code_and_comment() -> None:
    """A hunk with both comment and code is retained with correct counts."""
    diff = (
        "diff --git a/foo.py b/foo.py\n"
        "index 1111111..2222222 100644\n"
        "--- a/foo.py\n"
        "+++ b/foo.py\n"
        "@@ -1,4 +1,6 @@\n"
        " def foo():\n"
        "     return 1\n"
        "+    # comment\n"
        "+    x = 2\n"
    )
    result = filter_comment_only(diff)
    assert "+    x = 2" in result
    # Context lines (def foo():, return 1) = 2; added = 2.
    assert "@@ -1,2 +1,4 @@" in result
