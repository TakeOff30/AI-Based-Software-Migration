import os
import re
import shutil
import signal
import subprocess
from pathlib import Path
from utils.agent_utils import tool_guard

#: Seconds a timed-out test command gets between SIGTERM and SIGKILL.
_STOP_GRACE_S = 10

_CACHE_DIR_NAME = ".pytest_cache"
_SKIP_DIRS = frozenset({".venv", "venv", "node_modules", "site-packages", ".git"})


def clear_test_caches(root: Path | str) -> int:
    """Delete every `.pytest_cache` under ``root`` (outside dependency trees); return the count.

    A repo whose pytest config enables `--lf` re-runs only the previously failed
    tests when the cache is present. The cache written by one validation run lived
    on in the mounted repo, so the final Docker verification of
    `Shokr/orderingSystem` executed 6 of 15 tests and "passed". Upstream runs in a
    fresh container and never sees that cache; clearing it restores the same
    semantics.
    """
    root = Path(root)
    if not root.exists():
        return 0
    removed = 0
    for cache in root.rglob(_CACHE_DIR_NAME):
        if any(part in _SKIP_DIRS for part in cache.relative_to(root).parts):
            continue
        shutil.rmtree(cache, ignore_errors=True)
        removed += 1
    return removed


_WARNINGS_SUMMARY = re.compile(
    r"^=+ warnings summary =+\n(?P<body>.*?)^-- Docs: \S*capture-warnings\S*\n", re.M | re.S
)
_WARNING_LINE = re.compile(r"^\s+(\S+:\d+): (\w*Warning): (.*)$", re.M)
_MAX_DISTINCT_WARNINGS = 15


def condense_pytest_warnings(output: str) -> str:
    """Replace pytest's warnings summary with one line per distinct warning and its count.

    The summary sits between the FAILURES section and the final counts, so a suite that
    emits thousands of warnings (django-swingtime: 9654) pushed every failure out of the
    kept tail. Distinct warnings stay, since a deprecation can be the migration signal.
    """

    def condensed(match: re.Match) -> str:
        counts: dict[tuple[str, str], list] = {}
        for location, category, message in _WARNING_LINE.findall(match.group("body")):
            entry = counts.setdefault((location, category), [0, message])
            entry[0] += 1
        ranked = sorted(counts.items(), key=lambda item: -item[1][0])
        lines = [
            f"{count}x {location}: {category}: {message[:200]}"
            for (location, category), (count, message) in ranked[:_MAX_DISTINCT_WARNINGS]
        ]
        if len(ranked) > _MAX_DISTINCT_WARNINGS:
            lines.append(f"(+{len(ranked) - _MAX_DISTINCT_WARNINGS} more distinct warnings)")
        return "=== warnings summary (condensed) ===\n" + "".join(f"{line}\n" for line in lines)

    return _WARNINGS_SUMMARY.sub(condensed, output)


@tool_guard
def run_tests(
    test_command: str,
    working_directory: str,
    timeout_seconds: int = 120,
    *,
    truncate_tail_lines: int | None = 150,
) -> dict:
    """Run ``test_command`` in a subshell from ``working_directory``.

    Runs the command as given (no injected flags). Returns merged stdout/stderr,
    truncated to the last ``truncate_tail_lines`` rows unless ``None``.
    Interpretation of output (e.g. pytest failures) is left to the caller/graph.
    """
    cwd = Path(working_directory)
    if not cwd.exists():
        return {"status": "error", "message": f"Working directory not found: {working_directory}"}

    clear_test_caches(cwd)
    untracked_before = _untracked_files(cwd)
    process = subprocess.Popen(
        test_command, shell=True, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        start_new_session=True,
    )
    try:
        stdout, stderr = process.communicate(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        stop_process_group(process)
        _remove_new_untracked(cwd, untracked_before)
        return {
            "status": "success",
            "passed": False,
            "raw_output": f"Test run timed out after {timeout_seconds}s",
            "exit_code": -1,
            "timed_out": True,
        }
    _remove_new_untracked(cwd, untracked_before)
    timed_out = False
    result = subprocess.CompletedProcess(test_command, process.returncode, stdout, stderr)

    output = condense_pytest_warnings(result.stdout + result.stderr)
    lines = output.splitlines()
    if truncate_tail_lines is None:
        truncated_output = output
    else:
        limit = max(0, truncate_tail_lines)
        truncated_output = (
            "\n".join(lines[-limit:]) if len(lines) > limit else output
        )

    return {
        "status": "success",
        "passed": result.returncode == 0,
        "raw_output": truncated_output,
        "exit_code": result.returncode,
        "timed_out": timed_out,
    }


def _untracked_files(root: Path) -> set[str] | None:
    """Untracked files git does not ignore; None outside a git work tree."""
    proc = subprocess.run(["git", "ls-files", "--others", "--exclude-standard", "-z"], cwd=root,
                          capture_output=True, text=True)
    return set(filter(None, proc.stdout.split("\0"))) if proc.returncode == 0 else None


def _remove_new_untracked(root: Path, before: set[str] | None) -> None:
    """Delete the files the test run wrote outside ignored paths: a test's output is not part of the change.

    DolphinScheduler's SchemaUtilsTest writes `dolphinscheduler-common/sql/soft_version`, which then showed
    up in the migration's diff as an edit.
    """
    if before is None:
        return
    for relative in (_untracked_files(root) or set()) - before:
        (root / relative).unlink(missing_ok=True)


def stop_process_group(process: subprocess.Popen, grace_s: float = _STOP_GRACE_S) -> None:
    """SIGTERM the command's whole process group, then SIGKILL what is left after `grace_s`.

    Killing only the shell left `docker run` and its container running after a timeout. A docker
    client forwards SIGTERM to the container, whose init process (`docker run --init`) stops the tests.
    """
    for sig, wait in ((signal.SIGTERM, grace_s), (signal.SIGKILL, None)):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            pass
        try:
            process.communicate(timeout=wait)
            return
        except subprocess.TimeoutExpired:
            continue


@tool_guard
def run_command(
    command: str,
    working_directory: str,
    timeout_seconds: int = 60,
) -> dict:
    """Run an arbitrary shell command; stdout/stderr are capped. Prefer ``run_tests`` for test suites."""

    cwd = Path(working_directory)
    if not cwd.exists():
        return {"status": "error", "message": f"Directory not found: {working_directory}"}

    try:
        result = subprocess.run(
            command,
            shell=True,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout_seconds
        )
    except subprocess.TimeoutExpired:
        return {
            "status": "error",
            "message": f"Command timed out after {timeout_seconds}s: {command}",
        }

    return {
        "status": "success",
        "stdout": result.stdout[:4000],
        "stderr": result.stderr[:2000],
        "exit_code": result.returncode,
    }