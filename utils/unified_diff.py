"""Read which source lines a single-file unified diff changes, and apply one in memory."""

from __future__ import annotations

import re
from itertools import groupby

_RE_HUNK_HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@")


_RE_NEW_RANGE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def new_line_ranges(diff: str) -> list[tuple[int, int]]:
    """(first, last) line of each hunk in the changed file; a hunk that only deletes gives its position."""
    ranges = []
    for line in diff.splitlines():
        if match := _RE_NEW_RANGE.match(line):
            start, count = int(match.group(1)), int(match.group(2) or 1)
            ranges.append((max(start, 1), max(start + count - 1, start)))
    return ranges


def changed_source_lines(diff: str) -> set[int]:
    """Source (pre-change) line numbers removed by ``diff``, plus insertion points.

    Consecutive ``-``/``+`` lines form one change block. A block that removes
    lines is located by those lines; a pure insertion has none, so the line the
    new text is inserted before stands for it. Numbers count in the original
    file, which is the numbering an `OccurrenceManifest` uses.
    """
    changed: set[int] = set()
    for hunk in _hunks(diff):
        header, *body = hunk
        current = int(_RE_HUNK_HEADER.match(header).group(1))
        for is_change, block in groupby(body, key=lambda l: l.startswith(("+", "-"))):
            lines = list(block)
            if not is_change:
                current += sum(1 for l in lines if not l.startswith("\\"))
                continue
            removed = [l for l in lines if l.startswith("-")]
            if removed:
                changed.update(range(current, current + len(removed)))
                current += len(removed)
            else:
                changed.add(current)
    return changed


def _hunks(diff: str) -> list[list[str]]:
    hunks: list[list[str]] = []
    for line in diff.splitlines():
        if _RE_HUNK_HEADER.match(line):
            hunks.append([line])
        elif hunks and not line.startswith(("---", "+++")):
            hunks[-1].append(line)
    return hunks


def apply_unified_diff(source: str, diff: str) -> str | None:
    """``source`` with ``diff`` applied, or None when a context or removed line does not match."""
    lines = source.splitlines(keepends=True)
    out: list[str] = []
    position = 0  # index in `lines` of the next line not yet copied
    for line in diff.splitlines(keepends=True):
        header = _RE_HUNK_HEADER.match(line)
        if header:
            start = max(int(header.group(1)) - 1, 0) if header.group(2) != "0" else int(header.group(1))
            if start < position:
                return None
            out.extend(lines[position:start])
            position = start
        elif line.startswith(("---", "+++", "\\")):
            continue
        elif line.startswith(("-", " ")):
            if position >= len(lines) or lines[position] != line[1:]:
                return None
            if line.startswith(" "):
                out.append(lines[position])
            position += 1
        elif line.startswith("+"):
            out.append(line[1:])
    out.extend(lines[position:])
    return "".join(out)
