"""Tests for tolerant parsing of timemachine JSONL results."""

from pathlib import Path

from evaluation.results_jsonl import (
    load_completed_repo_names,
    load_valid_result_dicts,
    salvage_repo_name,
)


def test_salvage_repo_name_extracts_owner_repo() -> None:
    truncated = '{"repo_name": "foo/bar", "model": "x'
    assert salvage_repo_name(truncated) == "foo/bar"


def test_load_completed_repo_names_truncated_line_counts_via_salvage(tmp_path: Path) -> None:
    path = tmp_path / "r.jsonl"
    path.write_text(
        '{"repo_name": "ok/one", "model": "m"}\n'
        '{"repo_name": "bad/two", "model": "trunc',
        encoding="utf-8",
    )
    names = load_completed_repo_names(path)
    assert names == {"ok/one", "bad/two"}


def test_load_valid_result_dicts_skips_malformed_lines(tmp_path: Path) -> None:
    path = tmp_path / "r.jsonl"
    path.write_text(
        '{"repo_name": "a", "z": 1}\n'
        "not-json\n"
        '{"repo_name": "b", "z": 2}\n',
        encoding="utf-8",
    )
    rows = load_valid_result_dicts(path)
    assert [r["repo_name"] for r in rows] == ["a", "b"]


class TestEventLoggerStream:
    def test_diagnostics_go_to_stderr_not_stdout(self, capsys):
        """`candidate_retrieval.main` writes JSON on stdout; logs must not corrupt it."""
        from utils import event_logger

        event_logger.write("[node] INVOKE START")

        captured = capsys.readouterr()
        assert captured.out == ""
        assert "[node] INVOKE START" in captured.err
