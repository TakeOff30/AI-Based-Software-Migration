import pytest
from pathlib import Path
from tools.diff_tools import compute_diff, apply_diff


ORIGINAL = "import os\n\ndef old_api():\n    return os.getcwd()\n"
MODIFIED = "import os\nimport sys\n\ndef new_api():\n    return os.getcwd()\n"


@pytest.fixture
def dirs(tmp_path: Path):
    source = tmp_path / "source"
    target = tmp_path / "target"
    source.mkdir()
    target.mkdir()
    return source, target


class TestComputeDiff:
    def test_detects_changes(self):
        result = compute_diff(ORIGINAL, MODIFIED, "src/client.py")
        assert result["status"] == "success"
        assert result["has_changes"] is True

    def test_no_changes_when_content_identical(self):
        result = compute_diff(ORIGINAL, ORIGINAL, "src/client.py")
        assert result["status"] == "success"
        assert result["has_changes"] is False
        assert result["lines_added"] == 0
        assert result["lines_removed"] == 0

    def test_counts_added_lines(self):
        result = compute_diff(ORIGINAL, MODIFIED, "src/client.py")
        assert result["lines_added"] >= 1

    def test_counts_removed_lines(self):
        result = compute_diff(ORIGINAL, MODIFIED, "src/client.py")
        assert result["lines_removed"] >= 1

    def test_counts_hunks(self):
        result = compute_diff(ORIGINAL, MODIFIED, "src/client.py")
        assert result["hunks"] >= 1

    def test_diff_header_contains_file_path(self):
        result = compute_diff(ORIGINAL, MODIFIED, "src/client.py")
        assert "src/client.py" in result["unified_diff"]
        assert result["file_path"] == "src/client.py"

    def test_diff_is_valid_unified_format(self):
        result = compute_diff(ORIGINAL, MODIFIED, "src/client.py")
        assert result["unified_diff"].startswith("---")

    def test_empty_to_content_all_removed(self):
        result = compute_diff(ORIGINAL, "", "src/client.py")
        assert result["lines_removed"] > 0
        assert result["lines_added"] == 0


class TestApplyDiff:
    def test_round_trip_restores_original(self, dirs):
        source, target = dirs
        target_file = target / "client.py"
        target_file.write_text(ORIGINAL)

        diff_result = compute_diff(ORIGINAL, MODIFIED, "client.py")
        result = apply_diff(str(target_file), diff_result["unified_diff"], str(source))

        assert result["status"] == "success"
        assert target_file.read_text() == MODIFIED

    def test_refuses_source_repo_path(self, dirs):
        source, target = dirs
        src_file = source / "client.py"
        src_file.write_text(ORIGINAL)
        diff_result = compute_diff(ORIGINAL, MODIFIED, "client.py")
        result = apply_diff(str(src_file), diff_result["unified_diff"], str(source))
        assert result["status"] == "error"
        assert src_file.read_text() == ORIGINAL

    def test_refuses_test_file(self, dirs):
        source, target = dirs
        test_file = target / "test_client.py"
        test_file.write_text(ORIGINAL)
        diff_result = compute_diff(ORIGINAL, MODIFIED, "test_client.py")
        result = apply_diff(str(test_file), diff_result["unified_diff"], str(source))
        assert result["status"] == "error"
        assert test_file.read_text() == ORIGINAL

    def test_missing_file_returns_error(self, dirs):
        source, target = dirs
        diff_result = compute_diff(ORIGINAL, MODIFIED, "ghost.py")
        result = apply_diff(str(target / "ghost.py"), diff_result["unified_diff"], str(source))
        assert result["status"] == "error"

    def test_invalid_diff_returns_error(self, dirs):
        source, target = dirs
        target_file = target / "client.py"
        target_file.write_text(ORIGINAL)
        result = apply_diff(str(target_file), "not a valid diff", str(source))
        assert result["status"] == "error"

    def test_multi_hunk_diff(self, dirs):
        source, target = dirs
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

        diff_result = compute_diff(original, modified, "components.py")
        assert diff_result["hunks"] == 2

        result = apply_diff(str(target_file), diff_result["unified_diff"], str(source))
        assert result["status"] == "success"
        assert target_file.read_text() == modified
        assert result["hunks_applied"] == 2
