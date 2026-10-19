"""Agent filesystem, diff and execution tools."""

import textwrap
from pathlib import Path

import pytest

from tools.diff_tools import apply_diff, compute_diff
from tools.execution import run_tests
from tools.filesystem import READ_FILE_MAX_CHARS, grep_pattern, read_file

ORIGINAL = "import os\n\ndef old_api():\n    return os.getcwd()\n"
MODIFIED = "import os\nimport sys\n\ndef new_api():\n    return os.getcwd()\n"


def _full_diff(file_path: str, original: str, modified: str) -> dict:
    return compute_diff(
        file_path,
        original_content=original,
        modified_content=modified,
    )


class TestApplyDiff:
    def test_round_trip_restores_original(self, source_target_dirs):
        source, target = source_target_dirs
        target_file = target / "client.py"
        target_file.write_text(ORIGINAL)

        diff_result = _full_diff("client.py", ORIGINAL, MODIFIED)
        result = apply_diff(str(target_file), diff_result["unified_diff"], str(source))

        assert result["status"] == "success"
        assert target_file.read_text() == MODIFIED

    def test_refuses_source_repo_path(self, source_target_dirs):
        source, target = source_target_dirs
        src_file = source / "client.py"
        src_file.write_text(ORIGINAL)
        diff_result = _full_diff("client.py", ORIGINAL, MODIFIED)
        result = apply_diff(str(src_file), diff_result["unified_diff"], str(source))
        assert result["status"] == "error"
        assert src_file.read_text() == ORIGINAL

    def test_partial_edit_round_trip(self, source_target_dirs):
        source, target = source_target_dirs
        target_file = target / "validator.py"
        target_file.write_text("x = 'ignore'\n", encoding="utf-8")
        diff_result = compute_diff(
            str(target_file),
            old_string="x = 'ignore'",
            new_string="x = 'skip'",
        )
        result = apply_diff(str(target_file), diff_result["unified_diff"], str(source))
        assert result["status"] == "success"
        assert target_file.read_text() == "x = 'skip'\n"

    def test_multi_hunk_diff(self, source_target_dirs):
        source, target = source_target_dirs
        filler = "".join(f"    line_{i} = {i}\n" for i in range(20))
        original = (
            "import re\n"
            "from collections import OrderedDict, Callable\n"
            "from functools import wraps\n"
            "\n"
            "def foo():\n" +
            filler +
            "\n"
            "def bar():\n"
            "    pattern: re._pattern_type = re.compile(r'x')\n"
            "    return pattern\n"
        )
        modified = (
            "import re\n"
            "from collections import OrderedDict\n"
            "from collections.abc import Callable\n"
            "from functools import wraps\n"
            "\n"
            "def foo():\n" +
            filler +
            "\n"
            "def bar():\n"
            "    pattern: re.Pattern = re.compile(r'x')\n"
            "    return pattern\n"
        )
        target_file = target / "components.py"
        target_file.write_text(original)

        diff_result = _full_diff("components.py", original, modified)
        assert diff_result["hunks"] == 2

        result = apply_diff(str(target_file), diff_result["unified_diff"], str(source))
        assert result["status"] == "success"
        assert target_file.read_text() == modified
        assert result["hunks_applied"] == 2


class TestReadFile:
    def test_refuses_a_binary_file(self, tmp_path: Path):
        """One read of a repo's SQLite test database added 208k tokens to every later fixer turn."""
        db = tmp_path / "bugtracker_test.sqlite"
        db.write_bytes(b"SQLite format 3\x00" + bytes(range(256)) * 64)

        result = read_file(str(db), start_line=40, end_line=132)

        assert result["status"] == "error" and result["reason"] == "binary_file"
        assert "content" not in result

    def test_caps_the_returned_text_at_whole_lines(self, tmp_path: Path):
        path = tmp_path / "big.py"
        path.write_text("".join(f"value_{i} = {'x' * 90}\n" for i in range(3000)))

        result = read_file(str(path), start_line=11)

        assert result["truncated"] is True
        assert len(result["content"]) <= READ_FILE_MAX_CHARS
        assert result["content"].startswith("value_10 = ") and result["content"].endswith("\n")
        last = 10 + len(result["content"].splitlines())
        assert result["returned_lines"] == f"11-{last}"
        assert f"start_line={last + 1}" in result["message"]

    def test_caps_a_single_line_longer_than_the_limit(self, tmp_path: Path):
        path = tmp_path / "bundle.min.js"
        path.write_text("var a=1;" * 20000 + "\n")

        result = read_file(str(path))

        assert result["truncated"] is True and len(result["content"]) == READ_FILE_MAX_CHARS


def test_grep_skips_binary_files(tmp_path: Path):
    (tmp_path / "app.py").write_text("import requests\n")
    (tmp_path / "cache.sqlite").write_bytes(b"requests\x00" + b"\xff" * 5000)

    result = grep_pattern("requests", str(tmp_path))

    assert [m["file_path"] for m in result["matches"]] == ["app.py"]


class TestRunTests:
    def test_detects_passing_suite(self, tmp_path: Path):
        (tmp_path / "test_all_pass.py").write_text("def test_ok(): assert True\n")
        result = run_tests("pytest", str(tmp_path))
        assert result["status"] == "success"
        assert result["passed"] is True
        assert result["exit_code"] == 0
        assert result["timed_out"] is False

    def test_detects_failing_suite(self, tmp_path: Path):
        (tmp_path / "test_sample.py").write_text(
            textwrap.dedent("""\
                def test_passing():
                    assert 1 + 1 == 2

                def test_failing():
                    raise AttributeError("'DataFrame' object has no attribute 'append'")
            """)
        )
        result = run_tests("pytest", str(tmp_path))
        assert result["status"] == "success"
        assert result["passed"] is False
        assert result["exit_code"] != 0
        assert "AttributeError" in result["raw_output"] or "FAILED" in result["raw_output"]

    def test_timeout_returns_timed_out_flag(self, tmp_path: Path):
        (tmp_path / "test_slow.py").write_text(
            "import time\ndef test_hang(): time.sleep(60)\n"
        )
        result = run_tests("pytest", str(tmp_path), timeout_seconds=1)
        assert result["timed_out"] is True
        assert result["passed"] is False


@pytest.mark.parametrize(
    ("original", "modified"),
    [
        ("a = 1\nretries = fields.Integer(default=3)", "a = 1\nretries = fields.Integer(load_default=3)"),
        ("a = 1\nb = 2", "a = 1\nb = 2\n"),
        ("a = 1\nb = 2\n", "a = 1\nb = 3"),
    ],
)
def test_a_diff_touching_a_last_line_without_newline_applies_with_patch(tmp_path, original, modified):
    """connector's discover_snmp.py ends without a newline; the diff was rejected as malformed 5 times."""
    from tools.diff_tools import unified_diff_text

    target = tmp_path / "target" / "discover_snmp.py"
    target.parent.mkdir()
    target.write_text(original, encoding="utf-8")

    diff = unified_diff_text(original, modified, str(target))
    result = apply_diff(str(target), diff, str(tmp_path / "source"))

    assert result["status"] == "success", result
    assert target.read_text(encoding="utf-8") == modified


def _pytest_output_with_warnings(warnings: int) -> str:
    warning_lines = "".join(
        f"tests/test_swingtime.py::TestViews::test_{i}\n"
        f"  /site-packages/django/db/models/fields/__init__.py:1671: RuntimeWarning: DateTimeField received a naive datetime ({i})\n"
        "    warnings.warn(\n\n"
        for i in range(warnings)
    )
    return (
        "=================================== FAILURES ===================================\n"
        "__________________________ TestTable.test_slot_table_1 __________________________\n"
        ">       table = create_timeslot_table(dt)\n"
        "E       TypeError: can't compare offset-naive and offset-aware datetimes\n\n"
        "swingtime/utils.py:212: TypeError\n"
        "=============================== warnings summary ===============================\n"
        + warning_lines
        + "tests/test_x.py::test_y\n"
        "  /work/app.py:3: DeprecationWarning: pkg_resources is deprecated as an API\n"
        "    import pkg_resources\n\n"
        "-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html\n"
        "=========================== short test summary info ============================\n"
        "FAILED tests/test_swingtime.py::TestTable::test_slot_table_1 - TypeError: can...\n"
        "================= 1 failed, 18 passed, 3001 warnings in 0.78s ==================\n"
    )


def test_run_tests_condenses_the_warnings_summary_so_failures_survive_truncation(tmp_path):
    """django-swingtime printed 9654 warnings; the 2500-line tail held no failure section."""
    (tmp_path / "out.txt").write_text(_pytest_output_with_warnings(3000), encoding="utf-8")

    result = run_tests("cat out.txt", str(tmp_path), truncate_tail_lines=2500)

    raw = result["raw_output"]
    assert "E       TypeError: can't compare offset-naive and offset-aware datetimes" in raw
    assert "3000x /site-packages/django/db/models/fields/__init__.py:1671: RuntimeWarning" in raw
    assert "1x /work/app.py:3: DeprecationWarning: pkg_resources is deprecated as an API" in raw
    assert "1 failed, 18 passed" in raw
    assert len(raw.splitlines()) < 40


_CRLF_SOURCE = b"import yaml\r\n\r\ndef load(path):\r\n    return yaml.load(open(path, 'r'))\r\n"


def test_a_crlf_file_is_patched_in_place_keeping_its_line_endings(tmp_path):
    """microparts/configuration-python: patch rejected the LF diff, and the rollback rewrote the file as LF."""
    target = tmp_path / "target" / "config.py"
    target.parent.mkdir()
    target.write_bytes(_CRLF_SOURCE)

    edit = compute_diff(
        str(target),
        old_string="yaml.load(open(path, 'r'))",
        new_string="yaml.load(open(path, 'r'), Loader=yaml.Loader)",
    )
    result = apply_diff(str(target), edit["unified_diff"], str(tmp_path / "source"))

    assert result["status"] == "success", result
    assert target.read_bytes() == _CRLF_SOURCE.replace(
        b"yaml.load(open(path, 'r'))", b"yaml.load(open(path, 'r'), Loader=yaml.Loader)"
    )


def test_a_failed_patch_leaves_the_file_byte_for_byte_unchanged(tmp_path):
    target = tmp_path / "target" / "config.py"
    target.parent.mkdir()
    target.write_bytes(_CRLF_SOURCE)
    stale = "--- a/config.py\n+++ b/config.py\n@@ -1,2 +1,2 @@\n-import json\n+import ujson\n \n"

    result = apply_diff(str(target), stale, str(tmp_path / "source"))

    assert result["status"] == "error"
    assert target.read_bytes() == _CRLF_SOURCE
    assert sorted(p.name for p in target.parent.iterdir()) == ["config.py"]


def test_a_timed_out_test_command_leaves_no_process_behind(tmp_path):
    import os
    import time

    result = run_tests("sleep 30 & echo $! > child.pid; wait", str(tmp_path), timeout_seconds=1)

    assert result["timed_out"] is True and result["passed"] is False
    child = int((tmp_path / "child.pid").read_text())
    for _ in range(50):
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            return
        time.sleep(0.1)
    raise AssertionError(f"process {child} still runs after the timeout")
