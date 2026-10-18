"""The fixer's tools for one round: a working copy of its edits, a read budget, and file listing."""

import pytest

from graph.migrator_findings import build_proposed_patch_batch
from graph.subgraphs.fixer_graph import fixer_migrator_tools
from tools.staged_workspace import StagedWorkspace

ORIGINAL = "import collections\nimport re\n\n\ndef check(value):\n    return isinstance(value, collections.Mapping)\n"


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "owner__repo"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "request_objects.py").write_text(ORIGINAL)
    (root / "tests").mkdir()
    (root / "tests" / "test_request_objects.py").write_text("def test_check():\n    pass\n")
    return root


def _batch(copy):
    return build_proposed_patch_batch({"staged_files": copy.changed_files()}, wave_id=1)


def test_successive_edits_build_on_each_other_and_form_one_patch(repo):
    """Flash rewrote a block that included lines it had already edited; both edits succeeded
    against the untouched file, the builder could not replay them and dropped the wave."""
    copy = StagedWorkspace(repo)
    first = copy.compute_diff("pkg/request_objects.py", "import collections\n", "from collections.abc import Mapping\n")
    second = copy.compute_diff(
        "pkg/request_objects.py",
        "from collections.abc import Mapping\nimport re\n",
        "from collections.abc import Mapping\nimport re  # noqa\n",
    )
    third = copy.compute_diff("pkg/request_objects.py", "collections.Mapping)", "Mapping)")

    assert [first["status"], second["status"], third["status"]] == ["success"] * 3
    batch = _batch(copy)
    [patch] = batch.patches
    assert "+from collections.abc import Mapping" in patch.unified_diff
    assert "+    return isinstance(value, Mapping)" in patch.unified_diff
    assert (repo / "pkg" / "request_objects.py").read_text() == ORIGINAL


def test_an_edit_of_text_an_earlier_edit_replaced_is_refused_at_once(repo):
    copy = StagedWorkspace(repo)
    copy.compute_diff("pkg/request_objects.py", "import collections\n", "from collections.abc import Mapping\n")

    result = copy.compute_diff("pkg/request_objects.py", "import collections\nimport re\n", "import regex as re\n")

    assert result["status"] == "error" and result["reason"] == "old_string_not_found"
    assert "earlier edits" in result["message"]


def test_read_file_shows_the_edited_text(repo):
    copy = StagedWorkspace(repo)
    copy.compute_diff("pkg/request_objects.py", "import collections\n", "from collections.abc import Mapping\n")

    content = copy.read_file("pkg/request_objects.py", start_line=1, end_line=2)["content"]

    assert content == "from collections.abc import Mapping\nimport re\n"


def test_reads_stop_at_the_budget_and_tell_the_fixer_to_edit(repo):
    """Flash's fixer read 80-92 times on five tasks and never proposed an edit."""
    copy = StagedWorkspace(repo, max_reads=2)
    copy.read_file("pkg/request_objects.py")
    copy.read_file("tests/test_request_objects.py")

    result = copy.read_file("pkg/request_objects.py")

    assert result["status"] == "budget_exhausted" and "content" not in result
    assert "compute_diff" in result["message"]
    assert copy.compute_diff("pkg/request_objects.py", "import re\n", "import re  # noqa\n")["status"] == "success"


def test_list_files_shows_the_repository_and_nothing_outside_it(repo):
    """On n8henrie/icw 46 of 87 fixer reads guessed paths that did not exist."""
    copy = StagedWorkspace(repo)

    listing = copy.list_files("tests")

    assert listing["files"] == ["test_request_objects.py"]
    assert copy.list_files(str(repo.parent))["reason"] == "outside_repository"


def test_the_fixer_gets_the_working_copy_tools(repo, monkeypatch):
    monkeypatch.setenv("FIXER_MAX_READS", "7")
    tools = {t.name: t for t in fixer_migrator_tools(StagedWorkspace(repo))}

    assert set(tools) == {"list_files", "read_file", "grep_files", "compute_diff"}
    assert "working copy" in tools["compute_diff"].description
    assert "7 reads" in tools["read_file"].description


def test_every_successful_edit_is_kept_however_many_calls_follow(repo):
    """qwen made 5 edits then 45 refused ones in one pass; only the last 24 outputs were kept,
    so the wave was built from refusals alone and came back as edits_unmatched_on_disk."""
    from langchain_core.messages import AIMessage, ToolMessage
    import json as json_module

    from graph.migrator_findings import collect_migrator_findings

    copy = StagedWorkspace(repo)
    outputs = [copy.compute_diff("pkg/request_objects.py", "import collections\n", "from collections.abc import Mapping\n")]
    outputs += [copy.compute_diff("pkg/request_objects.py", "import collections\n", "import abc\n") for _ in range(45)]
    messages = []
    for i, output in enumerate(outputs):
        messages.append(AIMessage(content="", tool_calls=[{"name": "compute_diff", "args": {}, "id": f"c{i}"}]))
        messages.append(ToolMessage(content=json_module.dumps(output), name="compute_diff", tool_call_id=f"c{i}"))

    findings = collect_migrator_findings(messages)

    assert any(output["content"].get("status") == "success" for output in findings["essential_tool_outputs"])
    [patch] = _batch(copy).patches
    assert "+from collections.abc import Mapping" in patch.unified_diff


def test_a_full_file_diff_of_an_excerpt_becomes_an_edit_at_the_right_line(repo):
    """qwen passed an excerpt as original_content; the diff's hunk claimed line 1 and failed to apply."""
    copy = StagedWorkspace(repo)
    excerpt = "def check(value):\n    return isinstance(value, collections.Mapping)\n"

    result = copy.compute_diff(
        "pkg/request_objects.py",
        original_content=excerpt,
        modified_content=excerpt.replace("collections.Mapping", "collections.abc.Mapping"),
    )

    assert result["status"] == "success" and result["old_string"] == excerpt
    [patch] = _batch(copy).patches
    assert "@@ -3,4 +3,4 @@" in patch.unified_diff or "@@ -2,5 +2,5 @@" in patch.unified_diff


def test_a_full_file_diff_of_text_not_in_the_file_is_refused(repo):
    result = StagedWorkspace(repo).compute_diff(
        "pkg/request_objects.py", original_content="nothing like this\n", modified_content="x\n"
    )

    assert result["status"] == "error" and result["reason"] == "original_content_not_found"


def test_an_edit_that_deletes_a_line_is_proposed(repo):
    """gpt-oss removed `import github3.null` with an empty new_string; compute_diff refused it as
    invalid_args five times and the pass ended without a patch."""
    copy = StagedWorkspace(repo)
    deletion = copy.compute_diff("pkg/request_objects.py", "import re\n", "")

    assert deletion["status"] == "success"
    assert "import re" not in copy.read_file("pkg/request_objects.py")["content"]
    [patch] = _batch(copy).patches
    assert "-import re" in patch.unified_diff


def test_a_deletion_of_absent_text_is_not_reported_as_already_applied(repo):
    """An empty new_string is in every file, so it cannot show that the edit was made."""
    result = StagedWorkspace(repo).compute_diff("pkg/request_objects.py", "import json\n", "")

    assert result["reason"] == "old_string_not_found"


def test_an_edit_still_needs_the_text_it_replaces(repo):
    result = StagedWorkspace(repo).compute_diff("pkg/request_objects.py", "", "import json\n")

    assert result["reason"] == "invalid_args"


def test_the_read_tool_shows_the_model_the_text_it_must_quote_back(repo):
    """A dict result reached Nemotron as JSON: quotes arrived as \\" and came back in old_string,
    so 40 of 67 edits on nanobot missed and one wrote \\" into the code."""
    (repo / "pkg" / "doc.py").write_text('"""Doc."""\nname = kwargs.get("model", "")\n')
    read = next(tool for tool in StagedWorkspace(repo).tools() if tool.name == "read_file")

    shown = read.invoke({"file_path": "pkg/doc.py"})

    assert '"""Doc."""\nname = kwargs.get("model", "")\n' in shown
    assert "lines 1-2 of 2" in shown


def test_an_edit_that_breaks_the_syntax_is_refused_and_the_copy_kept(repo):
    """On nanobot the fixer wrote info.get(\\"max_tokens\\"); the reviewer approved it and the
    next test round stopped at a SyntaxError during collection."""
    copy = StagedWorkspace(repo)

    result = copy.compute_diff("pkg/request_objects.py", "import re\n", 'import re\nx = info.get(\\"max_tokens\\")\n')

    assert result["status"] == "error" and result["reason"] == "syntax_error"
    assert "line 3" in result["message"]
    assert copy.changed_files() == {}


def test_a_file_that_does_not_parse_yet_can_still_be_edited(repo):
    (repo / "pkg" / "broken.py").write_text("def f(:\n    pass\n")

    result = StagedWorkspace(repo).compute_diff("pkg/broken.py", "    pass\n", "    return 1\n")

    assert result["status"] == "success"



def test_the_round_reports_names_its_edits_left_undefined(repo):
    """nanobot pilot 2: chat_stream returned _parse_response(full_response) after an edit removed
    full_response; no test ran the line and the reviewer approved it."""
    (repo / "pkg" / "stream.py").write_text("def build(chunks):\n    full_response = chunks\n    return full_response\n\n\ndef old():\n    return missing\n")
    copy = StagedWorkspace(repo)
    copy.compute_diff("pkg/stream.py", "    full_response = chunks\n", "    response = chunks\n")

    assert copy.added_undefined_names() == {str(repo / "pkg" / "stream.py"): {"full_response": 3}}


def test_an_import_changed_before_its_uses_is_not_reported_once_the_uses_follow(repo):
    copy = StagedWorkspace(repo)
    copy.compute_diff("pkg/request_objects.py", "import collections\n", "from collections.abc import Mapping\n")
    assert "collections" in copy.added_undefined_names()[str(repo / "pkg" / "request_objects.py")]

    copy.compute_diff("pkg/request_objects.py", "collections.Mapping)", "Mapping)")

    assert copy.added_undefined_names() == {}



def test_names_an_earlier_round_left_undefined_still_count_against_the_original(repo, tmp_path):
    original = tmp_path / "original"
    (original / "pkg").mkdir(parents=True)
    (original / "pkg" / "request_objects.py").write_text(ORIGINAL)
    (repo / "pkg" / "request_objects.py").write_text(ORIGINAL.replace("import collections\n", ""))
    copy = StagedWorkspace(repo)
    copy.compute_diff("pkg/request_objects.py", "import re\n", "import re  # noqa\n")

    assert copy.added_undefined_names() == {}
    assert copy.added_undefined_names(original) == {str(repo / "pkg" / "request_objects.py"): {"collections": 5}}
