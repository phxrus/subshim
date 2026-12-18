"""Filter a unified diff so that comment-only changes no longer count.

diff-cover requires every changed line to be covered by tests. A line whose
only change is inside a comment - a ``noqa`` reason, a docstring, an inline
comment - carries no runtime behaviour, so requiring coverage for it is noise.
This script reads a git unified diff on stdin and writes a filtered diff to
stdout in which such lines are no longer reported as changed.

Usage:

    git diff origin/main...HEAD | \\
        python scripts/filter_comment_only_diff.py > filtered.diff
    diff-cover coverage.xml --diff-file filtered.diff --fail-under=90

A changed line is treated as comment-only when it is:

  * blank (empty or whitespace only), or
  * a whole-line comment (optional leading whitespace then ``#``) or a line
    that consists only of a string literal (a docstring), or
  * part of a ``-``/``+`` pair at the same position whose code before a
    trailing comment is identical on both sides, so only the comment text
    changed.

For ``.py`` files the comment boundary comes from ``tokenize``, so a ``#``
inside a string literal is not mistaken for a comment. Other files use a
conservative quote-aware scan, and whenever the boundary cannot be determined
the lines are kept. A pair whose code differs is always kept, even when its
comment differs too.

A retained ``-``/``+`` pair whose code is identical becomes a context line, so
the line keeps its position and the hunk counts stay correct. A hunk left with
no real change is dropped, and a file block that loses every hunk is dropped
entirely, including its ``diff --git`` / ``---`` / ``+++`` headers.
"""

from __future__ import annotations

import io
import re
import sys
import tokenize
from collections.abc import Iterable

_FILE_HEADER = re.compile(r"^diff --git ")
_HUNK_HEADER = re.compile(
    r"^@@ -(?P<old_start>\d+)(?:,\d+)? \+(?P<new_start>\d+)(?:,\d+)? @@(?P<tail>.*)$"
)
_ADDED_FILE = re.compile(r"^\+\+\+ b/(?P<path>.+)$")
_REMOVED_FILE = re.compile(r"^--- ")
_NO_NEWLINE = r"\ No newline at end of file"
_PYTHON_SUFFIXES = (".py", ".pyi")
_IGNORED_TOKEN_TYPES = frozenset(
    {
        tokenize.INDENT,
        tokenize.DEDENT,
        tokenize.NEWLINE,
        tokenize.NL,
        tokenize.ENCODING,
        tokenize.ENDMARKER,
    }
)


def _strip_ending(line: str) -> str:
    """Return ``line`` without its CR/LF ending."""
    return line.rstrip("\r\n")


def _python_code_part(line: str) -> str | None:
    """Return the Python code of ``line`` before a trailing comment.

    ``None`` means the comment boundary cannot be found (for example a line
    that continues a multi-line string), so the caller must keep the line.
    """
    text = _strip_ending(line)
    try:
        tokens = list(tokenize.tokenize(io.BytesIO((text + "\n").encode()).readline))
    except (tokenize.TokenError, SyntaxError, UnicodeEncodeError):
        return None
    code_tokens: list[tokenize.TokenInfo] = []
    comment_column: int | None = None
    for token in tokens:
        if token.type == tokenize.COMMENT:
            comment_column = token.start[1]
            break
        if token.type in _IGNORED_TOKEN_TYPES:
            continue
        code_tokens.append(token)
    if code_tokens and all(token.type == tokenize.STRING for token in code_tokens):
        # The line is nothing but a string literal: a docstring.
        return ""
    code = text if comment_column is None else text[:comment_column]
    return code.strip()


def _generic_code_part(line: str) -> str | None:
    """Return ``line`` up to a trailing ``#`` comment, quote aware.

    ``None`` means the boundary cannot be found with a single-line scan, so
    the caller must keep the line.
    """
    text = _strip_ending(line)
    index = 0
    limit = len(text)
    while index < limit:
        char = text[index]
        if char in {'"', "'"}:
            if text.startswith(char * 3, index):
                # A multi-line string: one diff line is not enough to judge.
                return None
            index += 1
            closed = False
            while index < limit:
                if text[index] == "\\":
                    index += 2
                    continue
                if text[index] == char:
                    index += 1
                    closed = True
                    break
                index += 1
            if not closed:
                # The literal continues on the next line.
                return None
            continue
        if char == "#" and (index == 0 or text[index - 1].isspace()):
            return text[:index].strip()
        index += 1
    return text.strip()


def _code_part(content: str, *, python: bool) -> str | None:
    """Return the code of a diff content line without a trailing comment."""
    if python:
        return _python_code_part(content)
    return _generic_code_part(content)


def _is_comment_or_blank(content: str, *, python: bool) -> bool:
    """Return True if a changed line carries no code."""
    text = _strip_ending(content)
    if not text.strip():
        return True
    if text.strip() == _NO_NEWLINE:
        return True
    return _code_part(text, python=python) == ""


def _is_comment_only_pair(removed: str, added: str, *, python: bool) -> bool:
    """Return True if a ``-``/``+`` pair changed only the comment text."""
    old_code = _code_part(removed, python=python)
    new_code = _code_part(added, python=python)
    if old_code is None or new_code is None:
        return False  # In doubt, keep the lines.
    return old_code == new_code


def _pairs_to_context(
    removed: list[str], added: list[str], *, python: bool
) -> list[str]:
    """Turn comment-only ``-``/``+`` pairs into context lines.

    A converted pair keeps the new-side text and occupies one line on both
    sides, so the surrounding line numbers and the hunk counts stay correct.
    """
    result: list[str] = []
    paired = min(len(removed), len(added))
    for position in range(paired):
        new_line = added[position]
        if _is_comment_only_pair(removed[position][1:], new_line[1:], python=python):
            result.append(" " + new_line[1:])
        else:
            result.append(removed[position])
            result.append(new_line)
    result.extend(removed[paired:])
    result.extend(added[paired:])
    return result


def _normalise_hunk_body(body: list[str], *, python: bool) -> list[str]:
    """Rewrite a hunk body, replacing comment-only change pairs."""
    normalised: list[str] = []
    index = 0
    while index < len(body):
        line = body[index]
        if not line.startswith("-"):
            normalised.append(line)
            index += 1
            continue
        removed: list[str] = []
        while index < len(body) and body[index].startswith("-"):
            removed.append(body[index])
            index += 1
        added: list[str] = []
        while index < len(body) and body[index].startswith("+"):
            added.append(body[index])
            index += 1
        normalised.extend(_pairs_to_context(removed, added, python=python))
    return normalised


def _body_has_real_change(body: list[str], *, python: bool) -> bool:
    """Return True if the normalised body still changes code."""
    for line in body:
        if line.startswith("+") or line.startswith("-"):
            if not _is_comment_or_blank(line[1:], python=python):
                return True
    return False


def _recount(body: list[str]) -> tuple[int, int]:
    """Return (old, new) line counts for a hunk body."""
    old_count = 0
    new_count = 0
    for line in body:
        if line.startswith("+"):
            new_count += 1
        elif line.startswith("-"):
            old_count += 1
        elif line.startswith(" "):
            old_count += 1
            new_count += 1
    return old_count, new_count


def _rewrite_header(
    header: re.Match[str], newline: str, *, old_count: int, new_count: int
) -> str:
    """Rebuild a hunk header with recomputed counts and a trailing newline."""
    return (
        f"@@ -{header.group('old_start')},{old_count} "
        f"+{header.group('new_start')},{new_count} @@{header.group('tail')}{newline}"
    )


def _block_is_python(block: list[str]) -> bool:
    """Return True when the file block describes a Python source file."""
    for line in block:
        match = _ADDED_FILE.match(_strip_ending(line))
        if match is not None:
            path = match.group("path").split("\t")[0].strip()
            return path.endswith(_PYTHON_SUFFIXES)
    return False


def filter_comment_only(diff_text: str) -> str:
    """Return ``diff_text`` with comment-only changes removed."""
    lines = diff_text.splitlines(keepends=True)
    output: list[str] = []

    index = 0
    count = len(lines)
    while index < count:
        if not _FILE_HEADER.match(lines[index]):
            output.append(lines[index])
            index += 1
            continue

        # Start of a file block: collect the whole block.
        block: list[str] = [lines[index]]
        index += 1
        while index < count and not _FILE_HEADER.match(lines[index]):
            block.append(lines[index])
            index += 1

        filtered_block = _filter_file_block(block)
        if filtered_block is not None:
            output.extend(filtered_block)

    return "".join(output)


def _filter_file_block(block: list[str]) -> list[str] | None:
    """Filter a single ``diff --git`` file block.

    Returns the filtered block lines, or ``None`` if the entire file should be
    dropped (no retained hunks).
    """
    python = _block_is_python(block)
    header_lines: list[str] = []
    hunks: list[tuple[re.Match[str], str, list[str]]] = []
    current_hunk: tuple[re.Match[str], str, list[str]] | None = None

    for line in block:
        stripped = _strip_ending(line)
        if (
            _FILE_HEADER.match(line)
            or _REMOVED_FILE.match(line)
            or _ADDED_FILE.match(stripped)
        ):
            header_lines.append(line)
            continue
        match = _HUNK_HEADER.match(stripped)
        if match is not None:
            if current_hunk is not None:
                hunks.append(current_hunk)
            newline = "\r\n" if line.endswith("\r\n") else "\n"
            current_hunk = (match, newline, [])
            continue
        if current_hunk is not None:
            current_hunk[2].append(line)
        else:
            header_lines.append(line)

    if current_hunk is not None:
        hunks.append(current_hunk)

    retained: list[str] = []
    for header, newline, raw_body in hunks:
        body = _normalise_hunk_body(raw_body, python=python)
        if not _body_has_real_change(body, python=python):
            continue
        old_count, new_count = _recount(body)
        retained.append(
            _rewrite_header(header, newline, old_count=old_count, new_count=new_count)
        )
        retained.extend(body)

    if not retained:
        return None

    return [*header_lines, *retained]


def main(argv: Iterable[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        description="Remove comment-only changes from a git unified diff.",
    )
    parser.parse_args(argv)

    diff_text = sys.stdin.read()
    filtered = filter_comment_only(diff_text)
    sys.stdout.write(filtered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
