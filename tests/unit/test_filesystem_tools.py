import textwrap
import pytest
from pathlib import Path
from tools.filesystem import list_files, read_file, grep_pattern, get_imports, parse_ast_calls


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """Minimal fake repository used across all tests."""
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

    def test_non_recursive_is_only_behavior_supported(self, repo: Path):
        """list_files lists one level; no separate recursive flag."""
        result = list_files(str(repo))
        assert result["status"] == "success"
        assert "src/" in result["directories"]

    def test_subdirectory_has_expected_entries(self, repo: Path):
        result = list_files(str(repo / "src"))
        assert result["status"] == "success"
        assert sorted(result["files"]) == ["client.py", "utils.py"]
        assert result["directories"] == []
        assert result["total"] == 2

    def test_missing_directory_returns_error(self, tmp_path: Path):
        result = list_files(str(tmp_path / "nonexistent"))
        assert result["status"] == "error"

    def test_file_path_instead_of_dir_returns_error(self, repo: Path):
        result = list_files(str(repo / "src" / "client.py"))
        assert result["status"] == "error"

    def test_root_level_file_counts_toward_total(self, tmp_path: Path):
        (tmp_path / "top.txt").write_text("x", encoding="utf-8")
        (tmp_path / "nest").mkdir()
        result = list_files(str(tmp_path))
        assert result["status"] == "success"
        assert result["files"] == ["top.txt"]
        assert result["directories"] == ["nest/"]
        assert result["total"] == 2


class TestReadFile:
    def test_reads_entire_file(self, repo: Path):
        result = read_file(str(repo / "src" / "client.py"))
        assert result["status"] == "success"
        assert "import requests" in result["content"]
        assert result["total_lines"] == 9

    def test_reads_specific_line_range(self, repo: Path):
        result = read_file(str(repo / "src" / "client.py"), start_line=1, end_line=2)
        assert result["status"] == "success"
        lines = result["content"].splitlines()
        assert len(lines) == 2
        assert result["returned_lines"] == "1-2"

    def test_start_line_without_end_reads_to_eof(self, repo: Path):
        result = read_file(str(repo / "src" / "client.py"), start_line=8)
        assert result["status"] == "success"
        assert "reverse" in result["content"]

    def test_end_line_beyond_file_is_clamped(self, repo: Path):
        result = read_file(str(repo / "src" / "client.py"), end_line=9999)
        assert result["status"] == "success"
        assert result["total_lines"] == int(result["returned_lines"].split("-")[1])

    def test_missing_file_returns_error(self, tmp_path: Path):
        result = read_file(str(tmp_path / "ghost.py"))
        assert result["status"] == "error"


class TestGrepPattern:
    def test_finds_matching_lines(self, repo: Path):
        result = grep_pattern("requests", str(repo / "src"))
        assert result["status"] == "success"
        assert result["total_matches"] >= 1

    def test_returns_context_lines(self, repo: Path):
        result = grep_pattern("reverse", str(repo / "src"), context_lines=1)
        assert result["status"] == "success"
        match = result["matches"][0]
        assert len(match["context_before"]) <= 1
        assert len(match["context_after"]) <= 1

    def test_context_does_not_exceed_file_bounds(self, repo: Path):
        result = grep_pattern("import requests", str(repo / "src"), context_lines=5)
        assert result["status"] == "success"
        match = result["matches"][0]
        assert len(match["context_before"]) == 0

    def test_max_results_truncates(self, repo: Path):
        result = grep_pattern(r"\w+", str(repo / "src"), max_results=2)
        assert result["status"] == "success"
        assert result["truncated"] is True
        assert len(result["matches"]) == 2

    def test_invalid_regex_returns_error(self, repo: Path):
        result = grep_pattern("[invalid", str(repo / "src"))
        assert result["status"] == "error"

    def test_no_matches_returns_empty_list(self, repo: Path):
        result = grep_pattern("xyzzy_nonexistent", str(repo / "src"))
        assert result["status"] == "success"
        assert result["total_matches"] == 0
        assert result["truncated"] is False


class TestGetImports:
    def test_extracts_import_and_from_import(self, repo: Path):
        result = get_imports(str(repo / "src" / "client.py"))
        assert result["status"] == "success"
        assert "requests" in result["packages"]
        assert "django" in result["packages"]

    def test_packages_are_top_level_only(self, repo: Path):
        result = get_imports(str(repo / "src" / "client.py"))
        assert "django.urls" not in result["packages"]
        assert "django" in result["packages"]

    def test_import_statements_are_reconstructed(self, repo: Path):
        result = get_imports(str(repo / "src" / "client.py"))
        statements = [i["statement"] for i in result["imports"]]
        assert any("import requests" in s for s in statements)
        assert any("from django.urls import reverse" in s for s in statements)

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

    def test_finds_name_call(self, repo: Path):
        result = parse_ast_calls(str(repo / "src" / "client.py"), "reverse")
        assert result["status"] == "success"
        assert result["total"] >= 1

    def test_line_numbers_are_1_indexed(self, repo: Path):
        result = parse_ast_calls(str(repo / "src" / "client.py"), "get")
        for site in result["call_sites"]:
            assert site["line"] >= 1

    def test_no_matches_returns_empty(self, repo: Path):
        result = parse_ast_calls(str(repo / "src" / "client.py"), "nonexistent_call")
        assert result["status"] == "success"
        assert result["total"] == 0

    def test_missing_file_returns_error(self, tmp_path: Path):
        result = parse_ast_calls(str(tmp_path / "ghost.py"), "foo")
        assert result["status"] == "error"

    def test_does_not_match_comments_or_strings(self, tmp_path: Path):
        f = tmp_path / "comments.py"
        f.write_text(
            '# append() is deprecated\nx = "append"\n',
            encoding="utf-8",
        )
        result = parse_ast_calls(str(f), "append")
        assert result["status"] == "success"
        assert result["total"] == 0
