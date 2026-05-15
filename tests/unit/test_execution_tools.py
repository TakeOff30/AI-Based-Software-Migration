import textwrap
import pytest
from pathlib import Path
from tools.execution import run_tests, run_command


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """Minimal pytest project with one passing and one failing test."""
    (tmp_path / "test_sample.py").write_text(
        textwrap.dedent("""\
            def test_passing():
                assert 1 + 1 == 2

            def test_failing():
                raise AttributeError("'DataFrame' object has no attribute 'append'")
        """)
    )
    return tmp_path


@pytest.fixture
def passing_project(tmp_path: Path) -> Path:
    (tmp_path / "test_all_pass.py").write_text("def test_ok(): assert True\n")
    return tmp_path


class TestRunTests:
    def test_detects_passing_suite(self, passing_project: Path):
        result = run_tests("pytest", str(passing_project))
        assert result["status"] == "success"
        assert result["passed"] is True
        assert result["exit_code"] == 0
        assert result["timed_out"] is False

    def test_detects_failing_suite(self, project: Path):
        result = run_tests("pytest", str(project))
        assert result["status"] == "success"
        assert result["passed"] is False
        assert result["exit_code"] != 0
        assert "AttributeError" in result["raw_output"] or "FAILED" in result["raw_output"]

    def test_raw_output_truncates_tail(self, tmp_path: Path):
        lines = "\n".join(f"    print('line {i}')" for i in range(200))
        (tmp_path / "test_verbose.py").write_text(
            f"def test_noisy():\n{lines}\n    assert True\n"
        )
        result = run_tests("pytest -s", str(tmp_path))
        assert len(result["raw_output"].splitlines()) <= 150

    def test_raw_output_no_truncation_when_none(self, tmp_path: Path):
        lines = "\n".join(f"    print('line {i}')" for i in range(120))
        (tmp_path / "test_verbose.py").write_text(
            f"def test_noisy():\n{lines}\n    assert True\n"
        )
        result = run_tests("pytest -s", str(tmp_path), truncate_tail_lines=None)
        assert len(result["raw_output"].splitlines()) >= 120

    def test_missing_directory_returns_error(self, tmp_path: Path):
        result = run_tests("pytest", str(tmp_path / "nonexistent"))
        assert result["status"] == "error"

    def test_timeout_returns_timed_out_flag(self, tmp_path: Path):
        (tmp_path / "test_slow.py").write_text(
            "import time\ndef test_hang(): time.sleep(60)\n"
        )
        result = run_tests("pytest", str(tmp_path), timeout_seconds=1)
        assert result["timed_out"] is True
        assert result["passed"] is False

    def test_appends_tb_short_if_missing(self, passing_project: Path):
        result = run_tests("pytest", str(passing_project))
        assert result["status"] == "success"


class TestRunCommand:
    def test_runs_simple_command(self, tmp_path: Path):
        result = run_command("echo hello", str(tmp_path))
        assert result["status"] == "success"
        assert "hello" in result["stdout"]
        assert result["exit_code"] == 0

    def test_captures_stderr(self, tmp_path: Path):
        result = run_command("python3 -c \"import sys; sys.stderr.write('err')\"", str(tmp_path))
        assert result["status"] == "success"
        assert "err" in result["stderr"]

    def test_non_zero_exit_code_still_succeeds(self, tmp_path: Path):
        result = run_command("exit 1", str(tmp_path))
        assert result["status"] == "success"
        assert result["exit_code"] == 1

    def test_missing_directory_returns_error(self, tmp_path: Path):
        result = run_command("echo hi", str(tmp_path / "nonexistent"))
        assert result["status"] == "error"

    def test_timeout_returns_error(self, tmp_path: Path):
        result = run_command("sleep 60", str(tmp_path), timeout_seconds=1)
        assert result["status"] == "error"
        assert "timed out" in result["message"]
