import subprocess
from pathlib import Path
from utils.tool_guard import tool_guard


@tool_guard
def run_tests(
    test_command: str,
    working_directory: str,
    timeout_seconds: int = 120,
    *,
    truncate_tail_lines: int | None = 150,
) -> dict:
    """
    Run a test command and return the raw output for the agent to analyse.

    The agent is responsible for discovering the right command to run before
    calling this tool (by inspecting pyproject.toml, setup.cfg, requirements.txt,
    manage.py, etc.). This tool executes whatever command it receives exactly
    as given — it does not inject any flags.

    Args:
        test_command: The exact test command to run.
            Examples: 'pytest --tb=short -q', 'python manage.py test -v 2',
                      'python -m pytest src/', 'tox'.
        working_directory: Absolute path to run the command from.
        timeout_seconds: Maximum seconds to wait before killing the process.
            Default 120.
        truncate_tail_lines: Keep only the last N lines of merged stdout+stderr
            in ``raw_output``. ``None`` keeps the full output (use sparingly—large
            logs). Tool callers omit this; LangGraph uses a larger bound explicitly.

    Returns:
        {
          "status": "success",
          "passed": true,
          "raw_output": "<last 150 lines of stdout + stderr>",
          "exit_code": 0,
          "timed_out": false
        }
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
    """
    Run a shell command and return its output. Use this for commands other
    than running tests — for example, checking the Python environment,
    listing installed packages, or verifying that imports work.

    Do NOT use this to run the test suite — use run_tests instead, which
    parses pytest output into structured failures.

    Args:
        command: Shell command to execute. Example: 'pip list --format=json'
        working_directory: Absolute path to run the command from.
        timeout_seconds: Maximum seconds to wait. Default 60.

    Returns:
        {
          "status": "success",
          "stdout": "...",
          "stderr": "...",
          "exit_code": 0
        }
    """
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