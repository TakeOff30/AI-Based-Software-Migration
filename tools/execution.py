import subprocess
from pathlib import Path
from utils.agent_utils import tool_guard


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

    try:
        result = subprocess.run(
            test_command, shell=True, cwd=str(cwd),
            capture_output=True, text=True,
            timeout=timeout_seconds,
        )
        timed_out = False
    except subprocess.TimeoutExpired:
        return {
            "status": "success",
            "passed": False,
            "raw_output": f"Test run timed out after {timeout_seconds}s",
            "exit_code": -1,
            "timed_out": True,
        }

    output = result.stdout + result.stderr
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