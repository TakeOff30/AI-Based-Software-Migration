"""The fixer edits a staged copy: it sees its own edits, and every accepted edit reaches the batch."""

from __future__ import annotations

from pathlib import Path

from graph.migrator_findings import build_proposed_patch_batch
from tools.staged_workspace import StagedWorkspace

SOURCE = "import requests\n\n\ndef get(url):\n    return requests.get(url)\n"


def _file(tmp_path: Path) -> Path:
    path = tmp_path / "api.py"
    path.write_text(SOURCE, encoding="utf-8")
    return path


def test_read_file_shows_earlier_edits_and_disk_stays_untouched(tmp_path):
    path = _file(tmp_path)
    ws = StagedWorkspace(tmp_path)

    assert ws.compute_diff(str(path), "import requests", "import httpx")["status"] == "success"

    assert ws.read_file(str(path))["content"].startswith("import httpx\n")
    assert path.read_text(encoding="utf-8") == SOURCE


def test_a_later_edit_builds_on_an_earlier_one_in_the_same_region(tmp_path):
    path = _file(tmp_path)
    ws = StagedWorkspace(tmp_path)
    ws.compute_diff(str(path), "import requests", "import httpx")

    result = ws.compute_diff(str(path), "import httpx\n", "import httpx\nimport oauthlib\n")

    assert result["status"] == "success"
    assert ws.changed_files() == {str(path): "import httpx\nimport oauthlib\n" + SOURCE.split("\n", 1)[1]}


def test_repeating_an_edit_is_reported_as_already_applied(tmp_path):
    path = _file(tmp_path)
    ws = StagedWorkspace(tmp_path)
    ws.compute_diff(str(path), "import requests", "import httpx")

    again = ws.compute_diff(str(path), "import requests", "import httpx")

    assert again["status"] == "error" and again["reason"] == "already_applied"


def test_a_file_whose_edits_were_reverted_is_not_changed(tmp_path):
    path = _file(tmp_path)
    ws = StagedWorkspace(tmp_path)
    ws.compute_diff(str(path), "import requests", "import httpx")
    ws.compute_diff(str(path), "import httpx", "import requests")

    assert ws.changed_files() == {}


def test_the_batch_holds_every_staged_edit_even_when_they_overlap(tmp_path):
    """Before, replaying overlapping edits against disk dropped the whole file."""
    path = _file(tmp_path)
    ws = StagedWorkspace(tmp_path)
    ws.compute_diff(str(path), "import requests", "import httpx")
    ws.compute_diff(str(path), "    return requests.get(url)", "    return httpx.get(url)")
    ws.compute_diff(str(path), "import httpx\n", "import httpx  # migrated\n")

    batch = build_proposed_patch_batch({"staged_files": ws.changed_files()}, wave_id=1)

    assert len(batch.patches) == 1
    diff = batch.patches[0].unified_diff
    assert "+import httpx  # migrated" in diff and "+    return httpx.get(url)" in diff
    assert "-import requests" in diff


def test_a_read_returns_at_most_one_window_of_lines_and_says_how_to_see_more(tmp_path):
    """Whole-file reads of a 4,000-line module put 34k tokens into the context each time."""
    path = tmp_path / "big.py"
    path.write_text("".join(f"line {i}\n" for i in range(1, 1001)), encoding="utf-8")

    result = StagedWorkspace(tmp_path).read_file(str(path))

    assert result["returned_lines"] == f"1-{StagedWorkspace.MAX_READ_LINES}"
    assert result["total_lines"] == 1000 and "start_line" in result["note"]
    assert result["content"].count("\n") == StagedWorkspace.MAX_READ_LINES


def test_an_unchanged_range_read_again_is_not_resent(tmp_path):
    path = _file(tmp_path)
    ws = StagedWorkspace(tmp_path)
    ws.read_file(str(path), 1, 3)

    again = ws.read_file(str(path), 1, 3)

    assert again["status"] == "success" and "content" not in again and "unchanged" in again["note"]


def test_a_range_read_again_after_an_edit_is_resent(tmp_path):
    path = _file(tmp_path)
    ws = StagedWorkspace(tmp_path)
    ws.read_file(str(path), 1, 3)
    ws.compute_diff(str(path), "import requests", "import httpx")

    assert ws.read_file(str(path), 1, 3)["content"].startswith("import httpx")


def test_an_unmatched_edit_points_at_the_closest_line(tmp_path):
    """The fixer resent an edit 73 times whose old_string had backslash-escaped quotes."""
    path = tmp_path / "auth.py"
    path.write_text('class A:\n    def url(self):\n        """Get the authorization URL"""\n', encoding="utf-8")

    result = StagedWorkspace(tmp_path).compute_diff(str(path), '        \\"\\"\\"Get the authorization URL', "x")

    assert result["reason"] == "old_string_not_found"
    assert result["closest_line"] == {"line": 3, "text": '        """Get the authorization URL"""'}


def test_a_rejected_batch_is_staged_again_for_the_next_round(tmp_path):
    """After a `revise` the next round starts from its own earlier edits, not from scratch."""
    from graph.subgraphs.fixer_graph import stage_carry_over

    path = _file(tmp_path)
    previous = StagedWorkspace(tmp_path)
    previous.compute_diff(str(path), "import requests", "import httpx")
    batch = build_proposed_patch_batch({"staged_files": previous.changed_files()}, wave_id=1)
    carry_over = [{"file_path": p.file_path, "unified_diff": p.unified_diff} for p in batch.patches]

    ws = StagedWorkspace(tmp_path)
    assert stage_carry_over(ws, carry_over) == [str(path)]

    assert ws.read_file(str(path))["content"].startswith("import httpx")
    assert path.read_text(encoding="utf-8") == SOURCE


def test_the_fixer_graph_turns_a_carried_over_batch_into_the_next_batch(tmp_path, monkeypatch):
    """End to end through the compiled subgraph: task JSON -> staged copy -> ProposedPatchBatch."""
    import json

    from langchain_core.messages import AIMessage, HumanMessage

    from graph.subgraphs import fixer_graph

    path = _file(tmp_path)
    previous = StagedWorkspace(tmp_path)
    previous.compute_diff(str(path), "import requests", "import httpx")
    [patch] = build_proposed_patch_batch({"staged_files": previous.changed_files()}, wave_id=1).patches

    class _AgentThatStops:
        def stream(self, inputs, _config, *, stream_mode=None):
            yield {"messages": [HumanMessage(content="task"), AIMessage(content="nothing else to change")]}

    monkeypatch.setattr(fixer_graph, "_build_fixer_migrator_agent", lambda workspace, _cap=None: _AgentThatStops())
    task = {"migration_spec": {"target_repo_path": str(tmp_path)}, "wave_id": 2, "carry_over": [{"file_path": patch.file_path, "unified_diff": patch.unified_diff}]}

    result = fixer_graph.compile_fixer_graph().invoke({"messages": [HumanMessage(content=json.dumps(task))]})

    [carried] = result["structured_response"].patches
    assert carried.file_path == str(path) and "+import httpx" in carried.unified_diff


def test_an_unmatched_block_points_at_the_first_line_that_differs(tmp_path):
    """Whole-block edits failed with no hint where the copy went wrong."""
    path = tmp_path / "util.py"
    path.write_text("def a():\n    x = 1\n    y = 2\n    return x + y\n", encoding="utf-8")

    result = StagedWorkspace(tmp_path).compute_diff(str(path), "def a():\n    x = 1\n    y = 3\n    return x + y\n", "def a():\n    return 3\n")

    assert result["reason"] == "old_string_not_found"
    assert result["first_difference"] == {"line": 3, "file_has": "    y = 2", "old_string_has": "    y = 3"}


def test_a_large_edit_that_matches_is_applied(tmp_path):
    """Gemini sends whole functions as one edit; refusing them by size lost 12 of 17 edits."""
    path = tmp_path / "big.py"
    text = "".join(f"line {i}\n" for i in range(1, 200))
    path.write_text(text, encoding="utf-8")
    ws = StagedWorkspace(tmp_path)

    assert ws.compute_diff(str(path), text, text.replace("line 5\n", "line five\n"))["status"] == "success"


def test_a_large_edit_that_does_not_match_is_told_to_edit_in_pieces(tmp_path):
    """Nemotron sent whole 650-line files as old_string; six of six failed to match."""
    path = tmp_path / "big.py"
    text = "".join(f"line {i}\n" for i in range(1, 200))
    path.write_text(text, encoding="utf-8")

    result = StagedWorkspace(tmp_path).compute_diff(str(path), text.replace("line 150", "line 15O"), "x\n")

    assert result["reason"] == "old_string_not_found" and result["first_difference"]["line"] == 150
    assert str(StagedWorkspace.LARGE_EDIT_LINES) in result["message"]


def test_an_empty_new_string_deletes_the_old_one(tmp_path):
    """Gemini removed `import requests` with an empty new_string, which was rejected as invalid."""
    path = _file(tmp_path)
    ws = StagedWorkspace(tmp_path)

    assert ws.compute_diff(str(path), "import requests\n", "")["status"] == "success"
    assert ws.read_file(str(path))["content"].startswith("\n\ndef get(url):")
