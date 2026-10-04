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

