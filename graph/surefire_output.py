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

_SUMMARY = re.compile(r"Tests run: (\d+), Failures: (\d+), Errors: (\d+), Skipped: (\d+)\s*$", re.MULTILINE)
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
