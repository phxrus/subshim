"""Self-test for scripts/filter_comment_only_diff.py proving both directions:

1. Comment-only changed lines are filtered out (pass the gate).
2. Real code changed lines are retained (do not silently weaken the gate).
"""

from __future__ import annotations

import sys

sys.path.insert(0, "scripts")

from filter_comment_only_diff import filter_comment_only  # noqa: E402


def _added_line_numbers(diff: str) -> list[int]:
    """Return the new-file line numbers of the added lines in a unified diff."""
    numbers: list[int] = []
    new_line = 0
    for line in diff.splitlines():
        if line.startswith("@@"):
            new_line = int(line.split("+")[1].split(",")[0].split(" ")[0])
            continue
        if line.startswith("+") and not line.startswith("+++ "):
            numbers.append(new_line)
            new_line += 1
        elif not line.startswith("-") and not line.startswith("--- "):
            new_line += 1
    return numbers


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


def test_trailing_comment_only_edit_is_dropped() -> None:
    """Extending an inline comment is not new code, so the diff is empty."""
    diff = (
        "diff --git a/foo.py b/foo.py\n"
        "index 1111111..2222222 100644\n"
        "--- a/foo.py\n"
        "+++ b/foo.py\n"
        "@@ -1,1 +1,1 @@\n"
        "-        value = parse(raw)  # noqa: E501\n"
        "+        value = parse(raw)  # noqa: E501 (long line, slice parsing)\n"
    )
    assert filter_comment_only(diff) == ""


def test_code_and_comment_change_is_retained() -> None:
    """A pair whose code differs is kept, even when its comment differs too."""
    diff = (
        "diff --git a/foo.py b/foo.py\n"
        "index 1111111..2222222 100644\n"
        "--- a/foo.py\n"
        "+++ b/foo.py\n"
        "@@ -1,1 +1,1 @@\n"
        "-        value = parse(raw)  # noqa: E501\n"
        "+        value = parse(other)  # noqa: E501 (long line, slice parsing)\n"
    )
    result = filter_comment_only(diff)
    lines = result.splitlines()
    assert "@@ -1,1 +1,1 @@" in lines
    assert "-        value = parse(raw)  # noqa: E501" in lines
    assert (
        "+        value = parse(other)  # noqa: E501 (long line, slice parsing)"
        in lines
    )


def test_whole_line_comment_edit_is_dropped() -> None:
    """Regression: a rewritten whole-line comment is still not new code."""
    diff = (
        "diff --git a/foo.py b/foo.py\n"
        "index 1111111..2222222 100644\n"
        "--- a/foo.py\n"
        "+++ b/foo.py\n"
        "@@ -1,1 +1,1 @@\n"
        "-    # noqa: BLE001\n"
        "+    # noqa: BLE001 - the layer must never crash the request\n"
    )
    assert filter_comment_only(diff) == ""


def test_docstring_edit_is_dropped() -> None:
    """Regression: a docstring line carries no code, so the diff is empty."""
    diff = (
        "diff --git a/foo.py b/foo.py\n"
        "index 1111111..2222222 100644\n"
        "--- a/foo.py\n"
        "+++ b/foo.py\n"
        "@@ -1,1 +1,1 @@\n"
        '-    """Startup / shutdown."""\n'
        '+    """Startup, shutdown and cache sweep."""\n'
    )
    assert filter_comment_only(diff) == ""


def test_hunk_header_ends_with_newline() -> None:
    """The rewritten header is its own line: no content line is glued to it."""
    diff = (
        "diff --git a/foo.py b/foo.py\n"
        "index 1111111..2222222 100644\n"
        "--- a/foo.py\n"
        "+++ b/foo.py\n"
        "@@ -1,2 +1,3 @@\n"
        " def foo():\n"
        "     return 1\n"
        "+    x = 2\n"
    )
    result = filter_comment_only(diff)
    lines = result.splitlines()
    header_index = next(i for i, line in enumerate(lines) if line.startswith("@@"))
    assert lines[header_index] == "@@ -1,2 +1,3 @@"
    assert lines[header_index + 1] == " def foo():"
    assert "+    x = 2" in lines
    assert result.endswith("\n")


def test_comment_only_change_does_not_shift_line_numbers() -> None:
    """The surviving change keeps its real new-file line number."""
    diff = (
        "diff --git a/foo.py b/foo.py\n"
        "index 1111111..2222222 100644\n"
        "--- a/foo.py\n"
        "+++ b/foo.py\n"
        "@@ -1,2 +1,2 @@\n"
        "-first = 1  # noqa: E501\n"
        "+first = 1  # noqa: E501 - a longer reason\n"
        "-second = 2\n"
        "+second = 3\n"
    )
    result = filter_comment_only(diff)
    assert "@@ -1,2 +1,2 @@" in result
    assert "-second = 2" in result
    assert "+second = 3" in result
    # Line 1 is unchanged code, so the only changed line is line 2.
    assert _added_line_numbers(result) == [2]


def test_crlf_comment_only_edit_is_dropped() -> None:
    """CRLF input is filtered exactly like LF input."""
    diff = (
        "diff --git a/foo.py b/foo.py\n"
        "index 1111111..2222222 100644\n"
        "--- a/foo.py\n"
        "+++ b/foo.py\n"
        "@@ -1,1 +1,1 @@\n"
        "-    x = 1  # noqa: E501\n"
        "+    x = 1  # noqa: E501 - long line, slice parsing\n"
    ).replace("\n", "\r\n")
    assert filter_comment_only(diff) == ""


def test_crlf_retained_hunk_keeps_crlf_header() -> None:
    """A retained hunk in CRLF input gets a CRLF-terminated header."""
    diff = (
        "diff --git a/foo.py b/foo.py\n"
        "index 1111111..2222222 100644\n"
        "--- a/foo.py\n"
        "+++ b/foo.py\n"
        "@@ -1,2 +1,3 @@\n"
        " def foo():\n"
        "     return 1\n"
        "+    x = 2\n"
    ).replace("\n", "\r\n")
    result = filter_comment_only(diff)
    assert "@@ -1,2 +1,3 @@\r\n" in result
    assert "+    x = 2\r\n" in result


def test_hash_inside_string_in_non_python_file_is_not_a_comment() -> None:
    """A ``#`` inside a string literal is code, so the pair is retained."""
    diff = (
        "diff --git a/config.yaml b/config.yaml\n"
        "index 1111111..2222222 100644\n"
        "--- a/config.yaml\n"
        "+++ b/config.yaml\n"
        "@@ -1,1 +1,1 @@\n"
        '-name: "hash # inside"\n'
        '+name: "hash # also inside"\n'
    )
    result = filter_comment_only(diff)
    assert '+name: "hash # also inside"' in result
    assert _added_line_numbers(result) == [1]
