from pathlib import Path

from candidate_retrieval.codeql_analysis import parse_codeql_csv

FIXTURE = Path(__file__).parent / "fixtures" / "sample_usage.csv"


def test_parse_codeql_csv_reads_rows():
    rows = parse_codeql_csv(FIXTURE)
    assert len(rows) == 2
    assert rows[0]["memberName"] == "read_csv"


def test_parse_codeql_csv_missing_file():
    assert parse_codeql_csv(Path("/nonexistent/file.csv")) == []
