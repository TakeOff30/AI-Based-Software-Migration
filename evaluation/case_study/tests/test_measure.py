import subprocess
from pathlib import Path

import pytest

from evaluation.case_study import measure as measure_module
from evaluation.case_study.measure import codeql_usage_rows, count_source_files, read_rows_csv, write_rows_csv
from evaluation.case_study.scoring import UsageRow


def test_count_source_files_skips_tests_and_build_dirs(tmp_path: Path) -> None:
    for rel in ("src/main/java/A.java", "src/main/java/B.java", "src/test/java/ATest.java", "target/classes/C.java", "README.md"):
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8")
    assert count_source_files(tmp_path, "maven") == 2


def test_rows_round_trip_through_csv(tmp_path: Path) -> None:
    rows = [UsageRow(file="a.py", line_start=1, line_end=2, member="m")]
    write_rows_csv(rows, tmp_path / "R.csv")
    assert read_rows_csv(tmp_path / "R.csv") == rows
    assert read_rows_csv(tmp_path / "missing.csv") == []



def test_uses_left_behind_when_the_import_was_removed_are_found(tmp_path: Path) -> None:
    from evaluation.case_study.measure import dangling_uses

    pre, post = tmp_path / "pre", tmp_path / "post"
    for root in (pre, post):
        (root / "pkg").mkdir(parents=True)
    (pre / "pkg" / "a.py").write_text(
        "import requests\nfrom OpenSSL import crypto\n\nrequests.get(u)\ncrypto.X509()\n", encoding="utf-8")
    (post / "pkg" / "a.py").write_text(
        "import httpx\n\nrequests.get(u)\ncrypto.X509()\nhttpx.get(u)\n", encoding="utf-8")
    (pre / "pkg" / "b.py").write_text("import requests\nrequests.get(u)\n", encoding="utf-8")
    (post / "pkg" / "b.py").write_text("requests = make_client()\nrequests.get(u)\n", encoding="utf-8")

    rows = dangling_uses(pre, post, ["pkg/a.py", "pkg/b.py"], ["requests", "OpenSSL.crypto"])

    assert [(r.file, r.line_start, r.member) for r in rows] == [("pkg/a.py", 3, "requests"), ("pkg/a.py", 4, "crypto")]


def test_codeql_rows_keep_only_files_git_lists_with_the_same_case(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    (repo / "pkg" / "ganomaly").mkdir(parents=True)
    (repo / "pkg" / "ganomaly" / "model.py").write_text("import lightning\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    (repo / "pkg" / "added_by_agent.py").write_text("import lightning\n", encoding="utf-8")

    class FakeAnalyzer:
        def __init__(self, ecosystem, output_dir, removed_libraries=None):
            pass

        def create_database(self, repo_root):
            return repo_root / "db"

        def query(self, roots, db_path, label):
            # On macOS CodeQL also extracts `pkg/Ganomaly/model.py`: the file system resolves it to the real file.
            return [
                {"filePath": str(repo / rel), "startLine": "1", "endLine": "1", "memberName": "lightning"}
                for rel in ("pkg/ganomaly/model.py", "pkg/Ganomaly/model.py", "pkg/added_by_agent.py")
            ]

    monkeypatch.setattr(measure_module, "ResolvingCodeQLAnalyzer", FakeAnalyzer)

    rows = codeql_usage_rows(repo, "pypi", ["lightning"], tmp_path / "codeql")

    assert [row.file for row in rows] == ["pkg/added_by_agent.py", "pkg/ganomaly/model.py"]


def test_a_tree_that_is_not_the_root_of_its_own_checkout_is_refused(tmp_path: Path) -> None:
    from evaluation.case_study.measure import git_files

    (tmp_path / ".gitignore").write_text("workspace/\n", encoding="utf-8")
    tree = tmp_path / "workspace" / "anomalib"
    tree.mkdir(parents=True)
    (tree / "model.py").write_text("import lightning\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)

    with pytest.raises(ValueError, match="not the root of a git checkout"):
        git_files(tree)


def test_rows_that_only_follow_returned_values_are_not_direct(tmp_path: Path) -> None:
    from evaluation.case_study.measure import mark_direct

    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "lm.py").write_text(
        "import litellm\nfrom litellm import completion as call\n\n"
        "response = call(model=m)\ntext = response.choices[0]\nlitellm.cache = None\n",
        encoding="utf-8",
    )
    rows = [UsageRow(file="pkg/lm.py", line_start=n, line_end=n, member=m)
            for n, m in ((2, "completion"), (4, "completion"), (5, "choices"), (6, "cache"))]

    marked = mark_direct(rows, tmp_path, ["litellm"])

    assert [(r.line_start, r.direct) for r in marked] == [(2, True), (4, True), (5, False), (6, True)]


def test_old_csv_files_without_the_direct_column_read_as_direct(tmp_path: Path) -> None:
    (tmp_path / "R.csv").write_text("file,line_start,line_end,member\na.py,1,1,m\n", encoding="utf-8")
    assert read_rows_csv(tmp_path / "R.csv")[0].direct is True
