"""The fixer's tools for one pass: a working copy of its edits, a read budget, and file listing."""

import pytest

from graph.migrator_findings import build_proposed_patch_batch
from graph.subgraphs.fixer_graph import fixer_migrator_tools
from tools.repo_scope import FixerWorkingCopy

ORIGINAL = "import collections\nimport re\n\n\ndef check(value):\n    return isinstance(value, collections.Mapping)\n"


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "owner__repo"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "request_objects.py").write_text(ORIGINAL)
    (root / "tests").mkdir()
    (root / "tests" / "test_request_objects.py").write_text("def test_check():\n    pass\n")
    return root


def _findings(*outputs):
    return {"essential_tool_outputs": [{"content": output} for output in outputs]}


def test_successive_edits_build_on_each_other_and_form_one_patch(repo):
    """Flash rewrote a block that included lines it had already edited; both edits succeeded
    against the untouched file, the builder could not replay them and dropped the wave."""
    copy = FixerWorkingCopy(repo)
    first = copy.compute_diff("pkg/request_objects.py", "import collections\n", "from collections.abc import Mapping\n")
    second = copy.compute_diff(
        "pkg/request_objects.py",
        "from collections.abc import Mapping\nimport re\n",
        "from collections.abc import Mapping\nimport re  # noqa\n",
    )
    third = copy.compute_diff("pkg/request_objects.py", "collections.Mapping)", "Mapping)")

    assert [first["status"], second["status"], third["status"]] == ["success"] * 3
    batch = build_proposed_patch_batch(_findings(first, second, third), wave_id=1)
    [patch] = batch.patches
    assert "+from collections.abc import Mapping" in patch.unified_diff
    assert "+    return isinstance(value, Mapping)" in patch.unified_diff
    assert (repo / "pkg" / "request_objects.py").read_text() == ORIGINAL


def test_an_edit_of_text_an_earlier_edit_replaced_is_refused_at_once(repo):
    copy = FixerWorkingCopy(repo)
    copy.compute_diff("pkg/request_objects.py", "import collections\n", "from collections.abc import Mapping\n")

    result = copy.compute_diff("pkg/request_objects.py", "import collections\nimport re\n", "import regex as re\n")

    assert result["status"] == "error" and result["reason"] == "old_string_not_found"
    assert "earlier edits" in result["message"]


def test_read_file_shows_the_edited_text(repo):
    copy = FixerWorkingCopy(repo)
    copy.compute_diff("pkg/request_objects.py", "import collections\n", "from collections.abc import Mapping\n")

    content = copy.read_file("pkg/request_objects.py", start_line=1, end_line=2)["content"]

    assert content == "from collections.abc import Mapping\nimport re\n"


def test_reads_stop_at_the_budget_and_tell_the_fixer_to_edit(repo):
    """Flash's fixer read 80-92 times on five tasks and never proposed an edit."""
    copy = FixerWorkingCopy(repo, max_reads=2)
    copy.read_file("pkg/request_objects.py")
    copy.read_file("tests/test_request_objects.py")

    result = copy.read_file("pkg/request_objects.py")

    assert result["status"] == "budget_exhausted" and "content" not in result
    assert "compute_diff" in result["message"]
    assert copy.compute_diff("pkg/request_objects.py", "import re\n", "import re  # noqa\n")["status"] == "success"


def test_list_files_shows_the_repository_and_nothing_outside_it(repo):
    """On n8henrie/icw 46 of 87 fixer reads guessed paths that did not exist."""
    copy = FixerWorkingCopy(repo)

    listing = copy.list_files("tests")

    assert listing["files"] == ["test_request_objects.py"]
    assert copy.list_files(str(repo.parent))["reason"] == "outside_repository"


def test_the_fixer_gets_the_working_copy_tools(repo, monkeypatch):
    monkeypatch.setenv("FIXER_MAX_READS", "7")
    tools = {t.name: t for t in fixer_migrator_tools(repo)}

    assert set(tools) == {"list_files", "read_file", "compute_diff"}
    assert "working copy" in tools["compute_diff"].description
    assert "7 reads" in tools["read_file"].description


def test_every_successful_edit_is_kept_however_many_calls_follow(repo):
    """qwen made 5 edits then 45 refused ones in one pass; only the last 24 outputs were kept,
    so the wave was built from refusals alone and came back as edits_unmatched_on_disk."""
    from langchain_core.messages import AIMessage, ToolMessage
    import json as json_module

    from graph.migrator_findings import collect_migrator_findings

    copy = FixerWorkingCopy(repo)
    outputs = [copy.compute_diff("pkg/request_objects.py", "import collections\n", "from collections.abc import Mapping\n")]
    outputs += [copy.compute_diff("pkg/request_objects.py", "import collections\n", "import abc\n") for _ in range(45)]
    messages = []
    for i, output in enumerate(outputs):
        messages.append(AIMessage(content="", tool_calls=[{"name": "compute_diff", "args": {}, "id": f"c{i}"}]))
        messages.append(ToolMessage(content=json_module.dumps(output), name="compute_diff", tool_call_id=f"c{i}"))

    findings = collect_migrator_findings(messages)

    [patch] = build_proposed_patch_batch(findings, wave_id=1).patches
    assert "+from collections.abc import Mapping" in patch.unified_diff


def test_a_full_file_diff_of_an_excerpt_becomes_an_edit_at_the_right_line(repo):
    """qwen passed an excerpt as original_content; the diff's hunk claimed line 1 and failed to apply."""
    copy = FixerWorkingCopy(repo)
    excerpt = "def check(value):\n    return isinstance(value, collections.Mapping)\n"

    result = copy.compute_diff(
        "pkg/request_objects.py",
        original_content=excerpt,
        modified_content=excerpt.replace("collections.Mapping", "collections.abc.Mapping"),
    )

    assert result["status"] == "success" and result["old_string"] == excerpt
    [patch] = build_proposed_patch_batch(_findings(result), wave_id=1).patches
    assert "@@ -3,4 +3,4 @@" in patch.unified_diff or "@@ -2,5 +2,5 @@" in patch.unified_diff


def test_a_full_file_diff_of_text_not_in_the_file_is_refused(repo):
    result = FixerWorkingCopy(repo).compute_diff(
        "pkg/request_objects.py", original_content="nothing like this\n", modified_content="x\n"
    )

    assert result["status"] == "error" and result["reason"] == "original_content_not_found"


def test_an_edit_that_deletes_a_line_is_proposed(repo):
    """gpt-oss removed `import github3.null` with an empty new_string; compute_diff refused it as
    invalid_args five times and the pass ended without a patch."""
    copy = FixerWorkingCopy(repo)
    deletion = copy.compute_diff("pkg/request_objects.py", "import re\n", "")

    assert deletion["status"] == "success"
    assert "import re" not in copy.read_file("pkg/request_objects.py")["content"]
    [patch] = build_proposed_patch_batch(_findings(deletion), wave_id=1).patches
    assert "-import re" in patch.unified_diff


def test_a_deletion_of_absent_text_is_not_reported_as_already_applied(repo):
    """An empty new_string is in every file, so it cannot show that the edit was made."""
    result = FixerWorkingCopy(repo).compute_diff("pkg/request_objects.py", "import json\n", "")

    assert result["reason"] == "old_string_not_found"


def test_an_edit_still_needs_the_text_it_replaces(repo):
    result = FixerWorkingCopy(repo).compute_diff("pkg/request_objects.py", "", "import json\n")

    assert result["reason"] == "invalid_args"
