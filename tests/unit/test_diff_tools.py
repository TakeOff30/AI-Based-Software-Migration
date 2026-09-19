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


class TestDiffIsAlwaysApplyable:
    """A diff `patch` rejects is worse than no diff: the migration silently fails."""

    def test_content_without_a_trailing_newline_still_yields_a_valid_patch(self, tmp_path):
        """The migrator passes single lines, which used to run `-` and `+` together."""
        target = tmp_path / "mortality.py"
        target.write_text("return np.product(self.px)\n", encoding="utf-8")

        patch = compute_diff(
            original_content="return np.product(self.px)",
            modified_content="return np.prod(self.px)",
            file_path=str(target),
        )["unified_diff"]

        lines = patch.splitlines()
        assert any(line.startswith("-return np.product") for line in lines)
        assert any(line.startswith("+return np.prod") for line in lines)

        result = apply_diff(
            file_path=str(target),
            unified_diff=patch,
            source_repo_path=str(tmp_path / "other"),
        )
        assert result["status"] == "success", result
        assert target.read_text(encoding="utf-8") == "return np.prod(self.px)\n"

    def test_multi_line_content_round_trips(self, tmp_path):
        target = tmp_path / "m.py"
        original = "import numpy as np\n\ndef f(x):\n    return np.product(x)\n"
        target.write_text(original, encoding="utf-8")

        patch = compute_diff(
            original_content=original,
            modified_content=original.replace("np.product", "np.prod"),
            file_path=str(target),
        )["unified_diff"]

        assert apply_diff(
            file_path=str(target),
            unified_diff=patch,
            source_repo_path=str(tmp_path / "other"),
        )["status"] == "success"
        assert "np.prod(x)" in target.read_text(encoding="utf-8")

    def test_headers_do_not_double_the_separator_for_absolute_paths(self):
        patch = compute_diff(
            original_content="a", modified_content="b", file_path="/abs/path/m.py"
        )["unified_diff"]

        assert "a//abs" not in patch
        assert patch.startswith("--- a/abs/path/m.py")

    def test_identical_content_produces_no_diff(self):
        assert compute_diff(
            original_content="same", modified_content="same", file_path="m.py"
        )["unified_diff"] == ""


# --- CRLF targets and patch diagnostics ---

CRLF_ORIGINAL = "import yaml\r\n\r\ndef load(path):\r\n    return yaml.load(open(path))\r\n"
LF_ORIGINAL = CRLF_ORIGINAL.replace("\r\n", "\n")
LF_MODIFIED = LF_ORIGINAL.replace("yaml.load(open(path))", "yaml.load(open(path), Loader=yaml.Loader)")


def test_lf_diff_applies_to_a_crlf_file_and_keeps_its_line_endings(tmp_path: Path):
    # read_file hands the model LF text, so compute_diff produces an LF diff even
    # when the file on disk is CRLF; patch must still land and not mix endings.
    source, target = tmp_path / "src", tmp_path / "tgt"
    source.mkdir(); target.mkdir()
    target_file = target / "config.py"
    target_file.write_bytes(CRLF_ORIGINAL.encode())
    diff = compute_diff(LF_ORIGINAL, LF_MODIFIED, str(target_file))["unified_diff"]

    result = apply_diff(str(target_file), diff, str(source))

    assert result["status"] == "success"
    written = target_file.read_bytes()
    assert b"Loader=yaml.Loader" in written
    assert written.count(b"\r\n") == written.count(b"\n")


def test_failed_patch_reports_what_patch_said(tmp_path: Path):
    source, target = tmp_path / "src", tmp_path / "tgt"
    source.mkdir(); target.mkdir()
    target_file = target / "config.py"
    target_file.write_text("completely different content\n")
    diff = compute_diff(LF_ORIGINAL, LF_MODIFIED, str(target_file))["unified_diff"]

    result = apply_diff(str(target_file), diff, str(source))

    assert result["status"] == "error"
    assert "FAILED" in result["message"] or "reject" in result["message"].lower()
