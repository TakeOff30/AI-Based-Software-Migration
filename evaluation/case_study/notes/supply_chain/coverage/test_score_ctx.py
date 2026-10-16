"""Run with: uv run --with coverage pytest evaluation/case_study/notes/supply_chain/coverage -o addopts="""
import re
from pathlib import Path

from score_ctx import score, tpl_test_files

SOURCE = """\
import litellm


def ask(prompt):
    reply = litellm.completion(
        model="m",
        messages=[prompt],
    )
    return reply


def count(text):
    return litellm.token_counter(text=text)
"""

USES = re.compile(r"^\s*(from|import)\s+litellm\b|[\"'][\w.]*\blitellm[\"'.]", re.M)


def rows(tmp_path: Path, tests_by_line, passed, tpl_files, sites):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text(SOURCE)
    sites = [("pkg/mod.py", s, e) for s, e in sites]
    return [(site[1], a, f) for site, a, f in score(sites, {"pkg/mod.py": tests_by_line}, tmp_path, passed, tpl_files)]


def test_site_inside_a_multiline_call_counts_when_its_statement_ran(tmp_path):
    out = rows(tmp_path, {5: {"tests/test_a.py::t"}}, {"tests/test_a.py::t"}, set(), [(6, 6)])
    assert out == [(6, True, True)]


def test_site_run_only_by_a_test_that_uses_the_tpl_is_not_free(tmp_path):
    out = rows(tmp_path, {13: {"tests/test_tpl.py::t"}}, {"tests/test_tpl.py::t"}, {"tests/test_tpl.py"}, [(13, 13)])
    assert out == [(13, True, False)]


def test_site_run_only_by_a_failing_test_is_uncovered(tmp_path):
    out = rows(tmp_path, {13: {"tests/test_a.py::t"}}, set(), set(), [(13, 13)])
    assert out == [(13, False, False)]


def test_import_site_counts_when_a_free_passing_test_ran_code_in_its_file(tmp_path):
    out = rows(tmp_path, {1: {""}, 13: {"tests/test_a.py::t"}}, {"tests/test_a.py::t"}, set(), [(1, 1)])
    assert out == [(1, True, True)]


def test_import_site_is_uncovered_when_only_tpl_tests_ran_its_file(tmp_path):
    out = rows(tmp_path, {1: {""}, 13: {"tests/test_tpl.py::t"}}, {"tests/test_tpl.py::t"}, {"tests/test_tpl.py"}, [(1, 1)])
    assert out == [(1, True, False)]


def test_tpl_test_files_flags_imports_and_patch_targets_only(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("import litellm\n")
    (tmp_path / "tests" / "test_b.py").write_text('patch("pkg.models.litellm_model.litellm.completion")\n')
    (tmp_path / "tests" / "test_c.py").write_text("from pkg.models.litellm_model import LitellmModel\n")
    (tmp_path / "tests" / "test_d.py").write_text('sys.modules["litellm"] = fake\n')
    files = {f"tests/test_{x}.py" for x in "abcd"}
    assert tpl_test_files(tmp_path, files, USES) == {"tests/test_a.py", "tests/test_b.py", "tests/test_d.py"}
