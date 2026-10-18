"""Read a test round's output into what the agents need: the oracle apart, short tracebacks, the summary.

```
raw output of the round's test command
    install noise
    === oracle: ... ===            <- run_tests.sh of a case-study subject (oracle_support/run_tests.sh)
    oracle pytest output
    === project test suite ===
    suite pytest output            <- counts, failures, tail and early stop are read from here
```

Without the markers the whole output is the suite.
"""

from __future__ import annotations

import re

#: Printed by evaluation/case_study/oracle_support/run_tests.sh; a test there checks they match.
ORACLE_SECTION_START = "=== oracle:"
SUITE_SECTION_START = "=== project test suite ==="

_RE_STOPPING = re.compile(r"!+ stopping after (\d+) failures? !+")
_RE_INTERRUPTED = re.compile(r"Interrupted: (\d+) errors? during collection")
_RE_FRAME = re.compile(r"^(\S+\.py):(\d+): in \S+")
_RE_SUMMARY_HEADER = re.compile(r"^=+ short test summary info =+$", re.MULTILINE)
_RE_WARNINGS_HEADER = re.compile(r"^=+ warnings summary =+$")
_RE_SECTION_HEADER = re.compile(r"^=+ .+ =+$")
_RE_SUMMARY_ID = re.compile(r"^(?:FAILED|ERROR) (\S+)", re.MULTILINE)
_SHORT_TRACEBACK_FRAMES = 6
_SHORT_TRACEBACK_ERROR_LINES = 3


def split_test_output(raw: str) -> tuple[str | None, str]:
    """(oracle section or None, suite section) of a round's output."""
    start = raw.find(ORACLE_SECTION_START)
    if start < 0:
        return None, raw
    end = raw.find(SUITE_SECTION_START, start)
    if end < 0:
        return raw[start:], ""
    return raw[start:end], raw[end:]


def is_library_frame(path: str) -> bool:
    """A frame of the interpreter or an installed package: never where the fix goes."""
    return "/site-packages/" in path or "/dist-packages/" in path or "/lib/python" in path


def stopped_early(text: str) -> str | None:
    if match := _RE_STOPPING.search(text):
        return f"pytest stopped after {match.group(1)} failures; the tests after them did not run"
    if match := _RE_INTERRUPTED.search(text):
        return f"pytest stopped during collection with {match.group(1)} error(s); no test ran"
    return None


def short_traceback(body: str) -> str:
    """The repository's frames of a `--tb=short` section (location and code line) and its `E` lines."""
    lines = body.splitlines()
    frames: list[str] = []
    errors: list[str] = []
    for index, line in enumerate(lines):
        if match := _RE_FRAME.match(line):
            if is_library_frame(match.group(1)):
                continue
            frames.append(line)
            following = lines[index + 1] if index + 1 < len(lines) else ""
            if following.startswith("    ") and following.strip() and set(following.strip()) != {"^"}:
                frames.append(following)
        elif line.startswith("E ") and len(errors) < _SHORT_TRACEBACK_ERROR_LINES:
            errors.append(line)
    return "\n".join(frames[-2 * _SHORT_TRACEBACK_FRAMES :] + errors)


def summary_ids(text: str) -> list[str]:
    """Node ids of the `FAILED` / `ERROR` lines of pytest's short test summary, in order."""
    header = _RE_SUMMARY_HEADER.search(text)
    return _RE_SUMMARY_ID.findall(text[header.end() :]) if header else []


def failure_tail(text: str, max_chars: int = 4000) -> str:
    """pytest's short test summary through its last line; without one, the last lines minus the warnings."""
    header = _RE_SUMMARY_HEADER.search(text)
    if header is not None:
        return text[header.end() :].strip("\n")[-max_chars:]
    kept: list[str] = []
    in_warnings = False
    for line in text.splitlines():
        if _RE_WARNINGS_HEADER.match(line):
            in_warnings = True
            continue
        if in_warnings and _RE_SECTION_HEADER.match(line):
            in_warnings = False
        if not in_warnings:
            kept.append(line)
    return "\n".join(kept[-60:])[-max_chars:]
