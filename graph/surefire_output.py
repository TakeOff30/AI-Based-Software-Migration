"""Read a Maven test round (Surefire and javac output) into what the agents need.

```
[ERROR] /app/mod/src/main/java/.../X.java:[19,31] package com.alibaba.fastjson does not exist   <- compile_errors
[ERROR] testName(org.x.FooTest)  Time elapsed: 0.06 s  <<< FAILURE!                             <- failures
java.lang.AssertionError: expected:<2> but was:<999>                                            <- message
\tat org.x.Foo.bar(Foo.java:61)                                                                 <- frames (libraries dropped)
Tests run: 337, Failures: 1, Errors: 1, Skipped: 1                                             <- summary_counts (last line)
```

The runs pass `-DtrimStackTrace=false`: trimmed traces keep only the test class's frames, which hides
the line of the project's code that threw.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from models.testing import TestFailure

_SUMMARY = re.compile(r"Tests run: (\d+), Failures: (\d+), Errors: (\d+), Skipped: (\d+)\s*$", re.MULTILINE)
#: A module's own summary, as Surefire prints it; the run script's summed line has no `[LEVEL]` prefix.
_MODULE_SUMMARY = re.compile(
    r"^\[(?:INFO|WARNING|ERROR)\] Tests run: (\d+), Failures: (\d+), Errors: (\d+), Skipped: (\d+)\s*$", re.MULTILINE
)
_TEST_HEADER = re.compile(r"^\[ERROR\] (\S+)\(([\w.$]+)\)\s+Time elapsed: .*<<< (FAILURE|ERROR)!\s*$")
_FRAME = re.compile(r"^\s+at (\S+\(.*\))\s*$")
_JAVAC = re.compile(r"^\[ERROR\] (/\S+\.java):\[(\d+),(\d+)\] (.+)$")
_MAVEN_MARKER = re.compile(r"^\[(INFO|ERROR|WARNING)\] ", re.MULTILINE)
#: Frames of the JDK, the test and mocking frameworks and Maven: never where the fix goes.
_LIBRARY_PREFIXES = (
    "java.", "javax.", "jdk.", "sun.", "com.sun.", "org.junit.", "junit.", "org.mockito.", "org.powermock.",
    "net.bytebuddy.", "org.apache.maven.", "org.springframework.", "org.hamcrest.", "org.assertj.",
)
_MAX_FRAMES = 6


@dataclass
class SurefireFailure:
    #: `org.x.FooTest.testName`
    test_id: str
    outcome: str
    message: str = ""
    frames: list[str] = field(default_factory=list)


def is_maven_output(text: str) -> bool:
    return bool(_MAVEN_MARKER.search(text)) or bool(_SUMMARY.search(text))


def summary_counts(text: str) -> tuple[int, int, int, int] | None:
    """(run, failures, errors, skipped) of the last `Tests run:` line: the run's summed summary."""
    matches = _SUMMARY.findall(text)
    return tuple(int(n) for n in matches[-1]) if matches else None  # type: ignore[return-value]


def test_errors(text: str) -> int:
    """Errors of tests that ran: the summed line also counts each module that failed to build as one error."""
    modules = _MODULE_SUMMARY.findall(text)
    if modules:
        return sum(int(errors) for _, _, errors, _ in modules)
    run, _, errors, _ = summary_counts(text) or (0, 0, 0, 0)
    return errors if run else 0


def failures(text: str) -> list[SurefireFailure]:
    """Every failed or erroring test, in output order, with its first message line and project frames."""
    found: list[SurefireFailure] = []
    current: SurefireFailure | None = None
    for line in text.splitlines():
        if header := _TEST_HEADER.match(line):
            current = SurefireFailure(
                test_id=f"{header.group(2)}.{header.group(1)}",
                outcome="failed" if header.group(3) == "FAILURE" else "error",
            )
            found.append(current)
            continue
        if current is None:
            continue
        if not line.strip() or line.startswith("["):
            current = None
        elif frame := _FRAME.match(line):
            if not frame.group(1).startswith(_LIBRARY_PREFIXES) and len(current.frames) < _MAX_FRAMES:
                current.frames.append(frame.group(1))
        elif not current.message:
            current.message = line.strip()
    return found


def compile_errors(text: str, *, workdir: str) -> list[str]:
    """javac errors as `path:line:col: message (detail)`, paths relative to the tree, each once."""
    errors: list[str] = []
    lines = text.splitlines()
    for index, line in enumerate(lines):
        match = _JAVAC.match(line)
        if match is None:
            continue
        path = match.group(1).removeprefix(workdir.rstrip("/") + "/")
        details = []
        for following in lines[index + 1:]:
            if not following.startswith("  ") or following.startswith("  at "):
                break
            details.append(following.strip())
        entry = f"{path}:{match.group(2)}:{match.group(3)}: {match.group(4).strip()}"
        if details:
            entry += f" ({'; '.join(details)})"
        if entry not in errors and not any(e.startswith(entry) for e in errors):
            errors.append(entry)
    return errors


_JAVAC_ENTRY = re.compile(r"^(?P<path>.+\.java):(?P<line>\d+):\d+: (?P<message>.+?)(?: \((?P<detail>.*)\))?$")
_FRAME_LOCATION = re.compile(r"^(?P<method>[\w.$<>]+)\((?P<file>\w+\.java):(?P<line>\d+)\)$")
_RESULTS = re.compile(r"^\[INFO\] Results:\s*$", re.MULTILINE)
_COMPILATION = re.compile(r"^\[ERROR\] COMPILATION ERROR", re.MULTILINE)


def _source_path(frame: str) -> tuple[str | None, int | None]:
    """`org.x.Foo.bar(Foo.java:61)` -> (`org/x/Foo.java`, 61): the package path; the module is unknown."""
    match = _FRAME_LOCATION.match(frame)
    if match is None:
        return None, None
    package = match["method"].rsplit(".", 2)[0] if match["method"].count(".") >= 2 else ""
    return (f"{package.replace('.', '/')}/{match['file']}" if package else match["file"]), int(match["line"])


def test_failures(text: str, *, workdir: str) -> list[TestFailure]:
    """javac errors first (nothing ran past them), then each failing test at its first project frame."""
    found: list[TestFailure] = []
    for entry in compile_errors(text, workdir=workdir):
        match = _JAVAC_ENTRY.match(entry)
        if match is None:
            continue
        message = match["message"] + (f" ({match['detail']})" if match["detail"] else "")
        found.append(TestFailure(error_type="CompilationError", error_message=message, traceback=entry,
                                 file_path=match["path"], line_number=int(match["line"])))
    for failure in failures(text):
        error_type, _, message = failure.message.partition(": ")
        path, line = _source_path(failure.frames[0]) if failure.frames else (None, None)
        found.append(TestFailure(
            test_id=failure.test_id, error_type=error_type or "Error", error_message=message or failure.message,
            traceback="\n".join(f"at {frame}" for frame in failure.frames), file_path=path, line_number=line,
        ))
    return found


def feedback_tail(text: str, max_chars: int = 4000) -> str:
    """The compiler's errors, else Surefire's last Results section through the end of the output."""
    if _COMPILATION.search(text):
        return "\n".join(compile_errors(text, workdir="/app"))[-max_chars:] or text[-max_chars:]
    results = list(_RESULTS.finditer(text))
    return (text[results[-1].end():] if results else text).strip("\n")[-max_chars:]
