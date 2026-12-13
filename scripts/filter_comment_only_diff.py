"""Filter a unified diff so comment-only hunks are removed.

diff-cover requires every changed line to be covered by tests. Comment-only
edits (noqa reasons, docstrings, inline comments) carry no runtime
behaviour, so requiring coverage for them is noise. This script reads a git
unified diff on stdin and writes a filtered diff to stdout that drops every
hunk whose added and removed lines are all comments or blank lines.

Usage:

    git diff origin/main..HEAD | \\
        python scripts/filter_comment_only_diff.py > filtered.diff
    diff-cover coverage.xml --diff-file filtered.diff --fail-under=90

A hunk is considered comment-only when every `+` added line and every `-`
removed line (excluding the ``---``/``+++`` file headers) is either:
  * blank (empty or whitespace only), or
  * a comment line (optional leading whitespace then ``#``), or
  * the ``\\ No newline at end of file`` marker.

Context lines (`` `` prefixed) are ignored for the decision but kept when a
hunk is retained. File blocks that end up with no retained hunks are dropped
entirely, including their ``diff --git`` / ``---`` / ``+++`` headers.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterable

_FILE_HEADER = re.compile(r"^diff --git ")
_HUNK_HEADER = re.compile(
    r"^@@ -(?P<old_start>\d+)(?:,\d+)? \+(?P<new_start>\d+)(?:,\d+)? @@(?P<tail>.*)$"
)
_TRIPLE_PLUS = re.compile(r"^\+\+\+ ")
_TRIPLE_MINUS = re.compile(r"^--- ")
_NO_NEWLINE = r"\ No newline at end of file"


def _is_comment_or_blank(content: str) -> bool:
    """Return True if a diff content line is a comment, blank, or no-newline marker."""
    stripped = content.lstrip()
    if not stripped:
        return True
    if stripped == _NO_NEWLINE:
        return True
    if stripped.startswith("#"):
        return True
    return False


def _hunk_is_comment_only(hunk_lines: list[str]) -> bool:
    """Decide whether a collected hunk is comment-only."""
    for line in hunk_lines[1:]:  # skip the @@ header
        if line.startswith("diff --git "):
            break
        if line.startswith("+++ ") or line.startswith("--- "):
            # File headers that leaked into the hunk buffer; ignore.
            continue
        if line.startswith("+"):
            if not _is_comment_or_blank(line[1:]):
                return False
        elif line.startswith("-"):
            if not _is_comment_or_blank(line[1:]):
                return False
        # Context lines (`` `` prefixed) and no-newline markers are ignored.
    return True


def filter_comment_only(diff_text: str) -> str:
    """Return ``diff_text`` with comment-only hunks removed."""
    lines = diff_text.splitlines(keepends=True)
    output: list[str] = []

    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]

        if not _FILE_HEADER.match(line):
            output.append(line)
            i += 1
            continue

        # Start of a file block: collect the whole block.
        block: list[str] = [line]
        i += 1
        while i < n and not _FILE_HEADER.match(lines[i]):
            block.append(lines[i])
            i += 1

        filtered_block = _filter_file_block(block)
        if filtered_block is not None:
            output.extend(filtered_block)

    return "".join(output)


def _filter_file_block(block: list[str]) -> list[str] | None:
    """Filter a single ``diff --git`` file block.

    Returns the filtered block lines, or ``None`` if the entire file should be
    dropped (no retained hunks).
    """
    header_lines: list[str] = []
    hunks: list[list[str]] = []
    current_hunk: list[str] | None = None

    for line in block:
        if (
            _FILE_HEADER.match(line)
            or _TRIPLE_MINUS.match(line)
            or _TRIPLE_PLUS.match(line)
        ):
            header_lines.append(line)
            continue
        if _HUNK_HEADER.match(line):
            if current_hunk is not None:
                hunks.append(current_hunk)
            current_hunk = [line]
            continue
        if current_hunk is not None:
            current_hunk.append(line)
        else:
            header_lines.append(line)
    if current_hunk is not None:
        hunks.append(current_hunk)

    retained_hunks = [h for h in hunks if not _hunk_is_comment_only(h)]
    if not retained_hunks:
        return None

    result: list[str] = list(header_lines)
    for hunk in retained_hunks:
        added = 0
        removed = 0
        context = 0
        for line in hunk[1:]:
            if line.startswith("+"):
                added += 1
            elif line.startswith("-"):
                removed += 1
            elif line.startswith(" ") or line.startswith("\\"):
                # Context line or no-newline marker: counts toward old/new span.
                context += 1

        m = _HUNK_HEADER.match(hunk[0])
        if m:
            old_start = m.group("old_start")
            new_start = m.group("new_start")
            tail = m.group("tail")
            new_header = (
                f"@@ -{old_start},{context + removed} +{new_start},{context + added}"
                f" @@ {tail}"
            )
        else:
            new_header = hunk[0]

        result.append(new_header)
        result.extend(hunk[1:])

    return result


def main(argv: Iterable[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        description="Remove comment-only hunks from a git unified diff.",
    )
    parser.parse_args(argv)

    diff_text = sys.stdin.read()
    filtered = filter_comment_only(diff_text)
    sys.stdout.write(filtered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
