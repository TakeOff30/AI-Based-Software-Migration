"""Unit tests for retriever-findings caps and merging from config."""

from langchain_core.messages import ToolMessage

from utils.retrieval_findings import (
    collect_retriever_findings,
    merge_retriever_limits,
)


def test_merge_retriever_limits_ignores_unknown_and_none() -> None:
    base = merge_retriever_limits(None)
    assert base.snippet_max_chars == 240
    merged = merge_retriever_limits({"snippet_max_chars": 100, "nope": 1})
    assert merged.snippet_max_chars == 100
    assert merged.grep_fallback_match_budget == base.grep_fallback_match_budget


def test_collect_truncates_trimmed_grep_to_config() -> None:
    giant = [
        {"file_path": "a.py", "line_number": 1, "line_content": "x"} for _ in range(20)
    ]
    payload = {"status": "success", "total_matches": 20, "matches": giant}
    msg = ToolMessage(content=payload, name="grep_pattern", tool_call_id="1")
    limits = merge_retriever_limits({"trim_grep_max_matches": 2})
    out = collect_retriever_findings([msg], limits=limits)
    trimmed = next(
        x["content"]
        for x in out["essential_tool_outputs"]
        if x["name"] == "grep_pattern"
    )
    assert len(trimmed["matches"]) == 2


def test_essential_tool_outputs_keep_last() -> None:
    limits = merge_retriever_limits({"essential_tool_outputs_keep_last": 2})
    msgs = [
        ToolMessage(
            content={"status": "success", "matches": [], "total_matches": 0},
            name="grep_pattern",
            tool_call_id=str(i),
        )
        for i in range(5)
    ]
    out = collect_retriever_findings(msgs, limits=limits)
    assert len(out["essential_tool_outputs"]) == 2
