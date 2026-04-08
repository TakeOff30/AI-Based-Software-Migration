import subprocess
import re
from pathlib import Path

def run_tests(
    test_command: str,
    working_directory: str,
    timeout_seconds: int = 120,
) -> dict:
    """
    Run the project test suite and return the structured results including
    individual test failure details. Always uses --tb=short for compact
    tracebacks that fit within the agent context window.

    The test command is typically 'pytest tests/' or the value stored in
    MigrationSpec.test_command. Run this after applying patches to check
    whether the migration was successful.

    Args:
        test_command: The test command to run. Example: 'pytest tests/ -x'.
            The flags --tb=short and -q will be appended automatically
            if not already present.
        working_directory: Absolute path to run the command from.
            Should be the target_repo_path.
        timeout_seconds: Maximum seconds to wait before killing the process.
            Default 120. Increase for large test suites.

    Returns:
        {
          "status": "success",
          "passed": true,
          "total_tests": 42,
          "passed_tests": 42,
          "failed_tests": 0,
          "failures": [],
          "raw_output": "42 passed in 3.2s",
          "exit_code": 0,
          "timed_out": false
        }

        On test failure:
        {
          "status": "success",
          "passed": false,
          "total_tests": 42,
          "passed_tests": 39,
          "failed_tests": 3,
          "failures": [
            {
              "test_id": "tests/test_df.py::test_append",
              "error_type": "AttributeError",
              "error_message": "'DataFrame' object has no attribute 'append'",
              "traceback": "..."
            }
          ],
          "raw_output": "...",
          "exit_code": 1,
          "timed_out": false
        }
    """
    cwd = Path(working_directory)
    if not cwd.exists():
        return {"status": "error", "message": f"Working directory not found: {working_directory}"}

    # Ensure useful flags are present
    cmd = test_command
    if "--tb" not in cmd:
        cmd += " --tb=short"
    if "-q" not in cmd and "-v" not in cmd:
        cmd += " -q"

    try:
        result = subprocess.run(
            cmd, shell=True, cwd=str(cwd),
            capture_output=True, text=True,
            timeout=timeout_seconds,
        )
        timed_out = False
    except subprocess.TimeoutExpired:
        return {
            "status": "success",
            "passed": False,
            "total_tests": 0,
            "passed_tests": 0,
            "failed_tests": 0,
            "failures": [],
            "raw_output": f"Test run timed out after {timeout_seconds}s",
            "exit_code": -1,
            "timed_out": True,
        }

    output = result.stdout + result.stderr

    total = passed = failed = 0
    summary_match = re.search(r"(\d+) passed", output)
    if summary_match:
        passed = int(summary_match.group(1))
    failed_match = re.search(r"(\d+) failed", output)
    if failed_match:
        failed = int(failed_match.group(1))
    total = passed + failed

    failures = _parse_failures(output)

    # Truncate output to prevent context window overflow
    lines = output.splitlines()
    truncated_output = "\n".join(lines[-150:]) if len(lines) > 150 else output

    return {
        "status": "success",
        "passed": result.returncode == 0,
        "total_tests": total,
        "passed_tests": passed,
        "failed_tests": failed,
        "failures": failures,
        "raw_output": truncated_output,
        "exit_code": result.returncode,
        "timed_out": timed_out,
    }
    
    
def _parse_failures(output: str) -> list[dict]:
    failures = []

    # Extract test_id and error from summary lines
    summary_pattern = re.compile(r"^FAILED\s+(.+?)\s+-\s+(.+)$", re.MULTILINE)

    for m in summary_pattern.finditer(output):
        test_id = m.group(1).strip()
        error_full = m.group(2).strip()

        parts = error_full.split(": ", 1)
        error_type = parts[0] if len(parts) > 1 else "UnknownError"
        error_message = parts[1] if len(parts) > 1 else error_full

        # Find the traceback block for this test; stop at next block or section separator
        test_name = re.escape(test_id.split("::")[-1].split("[")[0])
        tb_pattern = re.compile(
            rf"_{{4,}}\s+{test_name}[^\n]*\n(.*?)(?=_{{4,}}|={{4,}}|\Z)",
            re.DOTALL,
        )
        tb_match = tb_pattern.search(output)
        traceback = tb_match.group(1).strip() if tb_match else ""

        # Extract full (non-truncated) error message from the traceback E-lines,
        # since pytest truncates long messages in the short summary section
        if traceback:
            e_line = re.search(
                rf"^E\s+{re.escape(error_type)}:\s*(.+)$", traceback, re.MULTILINE
            )
            if e_line:
                error_message = e_line.group(1).strip()

        failures.append({
            "test_id": test_id,
            "error_type": error_type,
            "error_message": error_message,
            "traceback": traceback,
        })

    return failures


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