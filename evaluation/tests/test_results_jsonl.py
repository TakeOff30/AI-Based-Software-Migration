"""Reading a results file that a killed run left half-written."""

from pathlib import Path

from evaluation.results_jsonl import (
    load_completed_repo_names,
    load_valid_result_dicts,
    salvage_repo_name,
)


def test_salvage_repo_name_extracts_owner_repo() -> None:
    truncated = '{"repo_name": "foo/bar", "model": "x'
    assert salvage_repo_name(truncated) == "foo/bar"


def test_a_truncated_last_line_still_counts_as_completed(tmp_path: Path) -> None:
    """Otherwise a resumed run redoes the task the kill interrupted."""
    path = tmp_path / "r.jsonl"
    path.write_text(
        '{"repo_name": "ok/one", "model": "m"}\n'
        '{"repo_name": "bad/two", "model": "trunc',
        encoding="utf-8",
    )
    assert load_completed_repo_names(path) == {"ok/one", "bad/two"}


def test_malformed_lines_are_skipped_when_loading_rows(tmp_path: Path) -> None:
    path = tmp_path / "r.jsonl"
    path.write_text(
        '{"repo_name": "a", "z": 1}\nnot-json\n{"repo_name": "b", "z": 2}\n',
        encoding="utf-8",
    )
    assert [r["repo_name"] for r in load_valid_result_dicts(path)] == ["a", "b"]
