"""Read which source lines a single-file unified diff changes."""

from __future__ import annotations

import re
from itertools import groupby

_RE_HUNK_HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@")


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
