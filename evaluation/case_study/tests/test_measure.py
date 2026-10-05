from pathlib import Path

from evaluation.case_study.measure import count_source_files, read_rows_csv, write_rows_csv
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
