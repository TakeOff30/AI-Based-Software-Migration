"""Agent filesystem, diff, write, and execution tools."""



import httpx
import pytest
from pathlib import Path
from tools.diff_tools import compute_diff, apply_diff


ORIGINAL = "import os\n\ndef old_api():\n    return os.getcwd()\n"
MODIFIED = "import os\nimport sys\n\ndef new_api():\n    return os.getcwd()\n"


def _full_diff(file_path: str, original: str, modified: str) -> dict:
    return compute_diff(
        file_path,
        original_content=original,
        modified_content=modified,
    )


class TestComputeDiff:
    def test_detects_changes(self):
        result = _full_diff("src/client.py", ORIGINAL, MODIFIED)
        assert result["status"] == "success"
        assert result["has_changes"] is True
        assert result["lines_added"] >= 1
        assert result["lines_removed"] >= 1
        assert result["hunks"] >= 1
        assert "src/client.py" in result["unified_diff"]
        assert result["file_path"] == "src/client.py"
        assert result["unified_diff"].startswith("---")

    def test_no_changes_when_content_identical(self):
        result = _full_diff("src/client.py", ORIGINAL, ORIGINAL)
        assert result["status"] == "success"
        assert result["has_changes"] is False
        assert result["lines_added"] == 0
        assert result["lines_removed"] == 0

    def test_empty_to_content_all_removed(self):
        result = _full_diff("src/client.py", ORIGINAL, "")
        assert result["lines_removed"] > 0
        assert result["lines_added"] == 0


class TestComputeDiffPartial:
    @pytest.fixture
    def validator_file(self, tmp_path: Path):
        path = tmp_path / "validator.py"
        path.write_text(
            "import pandas as pd\n\n"
            "def df_iterator():\n"
            "    return pd.read_csv('f', on_bad_lines='ignore')\n",
            encoding="utf-8",
        )
        return path

    def test_partial_edit_reads_disk_and_applies(self, validator_file: Path):
        result = compute_diff(
            str(validator_file),
            old_string="on_bad_lines='ignore'",
            new_string="on_bad_lines='skip'",
        )
        assert result["status"] == "success"
        assert result["has_changes"] is True
        assert "@@" in result["unified_diff"]
        assert result["unified_diff"].count("@@") >= 1

    def test_already_applied_when_old_missing(self, validator_file: Path):
        text = validator_file.read_text().replace(
            "on_bad_lines='ignore'", "on_bad_lines='skip'"
        )
        validator_file.write_text(text, encoding="utf-8")

        result = compute_diff(
            str(validator_file),
            old_string="on_bad_lines='ignore'",
            new_string="on_bad_lines='skip'",
        )
        assert result["status"] == "error"
        assert result["reason"] == "already_applied"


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

    def test_applies_test_file_compatibility_patch(self, source_target_dirs):
        source, target = source_target_dirs
        test_file = target / "test_client.py"
        test_file.write_text(ORIGINAL)
        diff_result = _full_diff("test_client.py", ORIGINAL, MODIFIED)
        result = apply_diff(str(test_file), diff_result["unified_diff"], str(source))
        assert result["status"] == "success"
        assert test_file.read_text() == MODIFIED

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

    def test_failed_patch_restores_backup(self, source_target_dirs):
        source, target = source_target_dirs
        target_file = target / "client.py"
        original = "line_one = 1\nline_two = 2\n"
        target_file.write_text(original)
        bad_diff = (
            "--- a/client.py\n"
            "+++ b/client.py\n"
            "@@ -1,2 +1,2 @@\n"
            "-line_one = 1\n"
            "+line_one = 9\n"
            "@@ -5,2 +5,2 @@\n"
            "-missing context\n"
            "+still missing\n"
        )
        result = apply_diff(str(target_file), bad_diff, str(source))
        assert result["status"] == "error"
        assert target_file.read_text() == original

    def test_missing_file_returns_error(self, source_target_dirs):
        source, target = source_target_dirs
        diff_result = _full_diff("ghost.py", ORIGINAL, MODIFIED)
        result = apply_diff(str(target / "ghost.py"), diff_result["unified_diff"], str(source))
        assert result["status"] == "error"

    def test_invalid_diff_returns_error(self, source_target_dirs):
        source, target = source_target_dirs
        target_file = target / "client.py"
        target_file.write_text(ORIGINAL)
        result = apply_diff(str(target_file), "not a valid diff", str(source))
        assert result["status"] == "error"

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



from pathlib import Path

from tools.write_tools import write_file, copy_file, ensure_directory


class TestWriteFile:
    def test_writes_content_to_target(self, source_target_dirs):
        source, target = source_target_dirs
        dest = target / "src" / "client.py"
        result = write_file(str(dest), "print('hello')", str(source))
        assert result["status"] == "success"
        assert dest.read_text() == "print('hello')"
        assert result["bytes_written"] == len("print('hello')".encode("utf-8"))

    def test_creates_parent_directories(self, source_target_dirs):
        source, target = source_target_dirs
        dest = target / "deep" / "nested" / "file.py"
        result = write_file(str(dest), "x = 1", str(source))
        assert result["status"] == "success"
        assert dest.exists()

    def test_refuses_to_write_inside_source_repo(self, source_target_dirs):
        source, target = source_target_dirs
        dest = source / "client.py"
        result = write_file(str(dest), "x = 1", str(source))
        assert result["status"] == "error"
        assert not dest.exists()

    def test_refuses_to_write_test_underscore_prefix(self, source_target_dirs):
        source, target = source_target_dirs
        dest = target / "test_client.py"
        result = write_file(str(dest), "x = 1", str(source))
        assert result["status"] == "error"
        assert not dest.exists()

    def test_refuses_to_write_a_helper_inside_a_tests_directory(self, source_target_dirs):
        source, target = source_target_dirs
        dest = target / "tests" / "helpers.py"
        result = write_file(str(dest), "x = 1", str(source))
        assert result["status"] == "error"
        assert not dest.exists()

    def test_refuses_to_write_underscore_test_suffix(self, source_target_dirs):
        source, target = source_target_dirs
        dest = target / "client_test.py"
        result = write_file(str(dest), "x = 1", str(source))
        assert result["status"] == "error"
        assert not dest.exists()

    def test_refuses_to_write_git_metadata(self, source_target_dirs):
        source, target = source_target_dirs
        dest = target / ".git" / "config"
        result = write_file(str(dest), "[core]", str(source))
        assert result["status"] == "error"
        assert not dest.exists()

    def test_path_traversal_cannot_bypass_source_guard(self, source_target_dirs):
        source, target = source_target_dirs
        traversal = str(target / ".." / "source" / "client.py")
        result = write_file(traversal, "x = 1", str(source))
        assert result["status"] == "error"

    def test_overwrites_existing_file(self, source_target_dirs):
        source, target = source_target_dirs
        dest = target / "file.py"
        dest.write_text("old content")
        write_file(str(dest), "new content", str(source))
        assert dest.read_text() == "new content"


class TestCopyFile:
    def test_copies_file_to_target(self, source_target_dirs):
        source, target = source_target_dirs
        src_file = source / "utils.py"
        src_file.write_text("def helper(): pass")
        dst_file = target / "utils.py"
        result = copy_file(str(src_file), str(dst_file), str(source))
        assert result["status"] == "success"
        assert dst_file.read_text() == "def helper(): pass"

    def test_creates_parent_directories(self, source_target_dirs):
        source, target = source_target_dirs
        src_file = source / "utils.py"
        src_file.write_text("x = 1")
        dst_file = target / "deep" / "utils.py"
        result = copy_file(str(src_file), str(dst_file), str(source))
        assert result["status"] == "success"
        assert dst_file.exists()

    def test_refuses_destination_inside_source_repo(self, source_target_dirs):
        source, target = source_target_dirs
        src_file = source / "utils.py"
        src_file.write_text("x = 1")
        result = copy_file(str(src_file), str(source / "copy.py"), str(source))
        assert result["status"] == "error"

    def test_refuses_test_file_destination(self, source_target_dirs):
        source, target = source_target_dirs
        src_file = source / "utils.py"
        src_file.write_text("x = 1")
        result = copy_file(str(src_file), str(target / "test_utils.py"), str(source))
        assert result["status"] == "error"

    def test_missing_source_returns_error(self, source_target_dirs):
        source, target = source_target_dirs
        result = copy_file(str(source / "ghost.py"), str(target / "ghost.py"), str(source))
        assert result["status"] == "error"

    def test_bytes_copied_matches_file_size(self, source_target_dirs):
        source, target = source_target_dirs
        content = "x = 1\n" * 100
        src_file = source / "big.py"
        src_file.write_text(content)
        dst_file = target / "big.py"
        result = copy_file(str(src_file), str(dst_file), str(source))
        assert result["status"] == "success"
        assert result["bytes_copied"] == dst_file.stat().st_size


class TestEnsureDirectory:
    def test_creates_new_directory(self, tmp_path: Path):
        new_dir = tmp_path / "new" / "nested"
        result = ensure_directory(str(new_dir))
        assert result["status"] == "success"
        assert new_dir.exists()
        assert result["created"] is True

    def test_does_not_fail_on_existing_directory(self, tmp_path: Path):
        existing = tmp_path / "exists"
        existing.mkdir()
        result = ensure_directory(str(existing))
        assert result["status"] == "success"
        assert result["created"] is False

    def test_returns_resolved_path(self, tmp_path: Path):
        new_dir = tmp_path / "dir"
        result = ensure_directory(str(new_dir))
        assert result["directory"] == str(new_dir.resolve())



import textwrap
import pytest
from pathlib import Path
from tools.filesystem import READ_FILE_MAX_CHARS, list_files, read_file, grep_pattern, get_imports, parse_ast_calls


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "client.py").write_text(
        textwrap.dedent("""\
            import requests
            from django.urls import reverse

            def fetch(url):
                resp = requests.get(url)
                return resp.json()

            def home_url():
                return reverse("home")
        """),
        encoding="utf-8",
    )
    (tmp_path / "src" / "utils.py").write_text(
        "from pathlib import Path\n\ndef load(p):\n    return Path(p).read_text()\n",
        encoding="utf-8",
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_client.py").write_text(
        "def test_fetch(): pass\n",
        encoding="utf-8",
    )
    return tmp_path


class TestListFiles:
    def test_lists_immediate_files_and_subdirs(self, repo: Path):
        result = list_files(str(repo))
        assert result["status"] == "success"
        assert result["directories"] == ["src/", "tests/"]
        assert result["files"] == []
        assert result["total"] == 2

    def test_missing_directory_returns_error(self, tmp_path: Path):
        result = list_files(str(tmp_path / "nonexistent"))
        assert result["status"] == "error"


class TestReadFile:
    def test_reads_specific_line_range(self, repo: Path):
        result = read_file(str(repo / "src" / "client.py"), start_line=1, end_line=2)
        assert result["status"] == "success"
        assert len(result["content"].splitlines()) == 2
        assert result["returned_lines"] == "1-2"

    def test_missing_file_returns_error(self, tmp_path: Path):
        result = read_file(str(tmp_path / "ghost.py"))
        assert result["status"] == "error"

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

    def test_a_file_under_the_cap_is_returned_whole(self, repo: Path):
        result = read_file(str(repo / "src" / "client.py"))

        assert result["truncated"] is False and "message" not in result


class TestGrepPattern:
    def test_skips_binary_files(self, tmp_path: Path):
        (tmp_path / "app.py").write_text("import requests\n")
        (tmp_path / "cache.sqlite").write_bytes(b"requests\x00" + b"\xff" * 5000)

        result = grep_pattern("requests", str(tmp_path))

        assert [m["file_path"] for m in result["matches"]] == ["app.py"]

    def test_finds_matching_lines(self, repo: Path):
        result = grep_pattern("requests", str(repo / "src"))
        assert result["status"] == "success"
        assert result["total_matches"] >= 1

    def test_invalid_regex_returns_error(self, repo: Path):
        result = grep_pattern("[invalid", str(repo / "src"))
        assert result["status"] == "error"


class TestGetImports:
    def test_extracts_import_and_from_import(self, repo: Path):
        result = get_imports(str(repo / "src" / "client.py"))
        assert result["status"] == "success"
        assert "requests" in result["packages"]
        assert "django" in result["packages"]

    def test_missing_file_returns_error(self, tmp_path: Path):
        result = get_imports(str(tmp_path / "ghost.py"))
        assert result["status"] == "error"

    def test_syntax_error_returns_error(self, tmp_path: Path):
        bad = tmp_path / "bad.py"
        bad.write_text("def broken(\n", encoding="utf-8")
        result = get_imports(str(bad))
        assert result["status"] == "error"


class TestParseAstCalls:
    def test_finds_attribute_call(self, repo: Path):
        result = parse_ast_calls(str(repo / "src" / "client.py"), "get")
        assert result["status"] == "success"
        assert result["total"] >= 1
        assert any(c["caller_type"] == "attribute_call" for c in result["call_sites"])

    def test_missing_file_returns_error(self, tmp_path: Path):
        result = parse_ast_calls(str(tmp_path / "ghost.py"), "foo")
        assert result["status"] == "error"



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


import time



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


def test_the_batch_builder_and_compute_diff_share_one_diff_format():
    from graph import migrator_findings
    from tools.diff_tools import unified_diff_text

    assert migrator_findings.unified_diff_text is unified_diff_text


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


def test_compute_diff_deletes_text_with_an_empty_new_string(tmp_path):
    from tools.diff_tools import compute_diff

    path = tmp_path / "app.py"
    path.write_text("import github3.null\nimport github3\n")

    result = compute_diff(str(path), "import github3.null\n", "")

    assert result["status"] == "success" and "-import github3.null" in result["unified_diff"]



def test_a_timed_out_test_command_leaves_no_process_behind(tmp_path):
    import os
    import time

    from tools.execution import run_tests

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
