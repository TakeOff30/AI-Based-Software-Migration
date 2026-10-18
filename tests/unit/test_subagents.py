"""Subagent result merging, patch review, and fixer graph wiring."""



import json

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from graph.migrator_findings import (
    build_proposed_patch_batch,
    collect_migrator_findings,
    parse_inline_migrator_edits,
)
from graph.subagents.fixer import (
    _summarize_prior_proposed,
    apply_fixer_result,
    build_fixer_task,
)
from graph.subagent_results import format_subagent_task_message
from graph.subgraphs.fixer_graph import fixer_migrator_tools, stage_recovered_inline_edits
from tools.staged_workspace import StagedWorkspace
from models import Blackboard, ProposedPatch, ProposedPatchBatch
from tests.conftest import minimal_migration_spec


def test_build_fixer_task_includes_orchestrator_instructions():
    board = Blackboard(spec=minimal_migration_spec())
    payload = json.loads(
        build_fixer_task(board, orchestrator_instructions="Prioritize tests/test_foo.py")
    )
    assert payload["orchestrator_instructions"] == "Prioritize tests/test_foo.py"


def _snapshot(raw_output: str, *, passed: bool = False):
    from graph.utils import build_test_run_snapshot

    return build_test_run_snapshot(
        {"status": "success", "passed": passed, "raw_output": raw_output, "timed_out": False}
    )


def test_build_fixer_task_carries_a_compact_failing_baseline():
    from tests.unit.test_pipeline import PYTEST_TEST_FAILURE_OUTPUT

    long_output = "x" * 6000 + "\n" + PYTEST_TEST_FAILURE_OUTPUT
    board = Blackboard(spec=minimal_migration_spec(), baseline=_snapshot(long_output))

    payload = json.loads(build_fixer_task(board))

    baseline = payload["baseline"]
    assert baseline["passed"] is False
    assert baseline["output_tail"].startswith("FAILED tests/test_a.py::test_load")
    assert "x" * 100 not in baseline["output_tail"]
    assert baseline["failures"][0]["test_id"] == "test_load"
    assert baseline["failures"][0]["traceback"] == "E       TypeError: load() missing 1 required positional argument: 'Loader'"
    assert payload["last_test"] is None


def test_build_fixer_task_drops_the_baseline_once_tests_ran_after_a_patch():
    from tests.unit.test_pipeline import PYTEST_TEST_FAILURE_OUTPUT

    board = Blackboard(
        spec=minimal_migration_spec(),
        baseline=_snapshot(PYTEST_TEST_FAILURE_OUTPUT),
        last_test=_snapshot(PYTEST_TEST_FAILURE_OUTPUT),
    )

    payload = json.loads(build_fixer_task(board))

    assert payload["baseline"] is None
    assert payload["last_test"]["failures"][0]["test_id"] == "test_load"
    assert "raw_output_tail" not in payload["last_test"]


def test_format_subagent_task_message_includes_prose_and_json():
    json_payload = '{"wave_id": 1}'
    message = format_subagent_task_message(
        json_payload,
        orchestrator_instructions="Focus on failing tests",
    )
    assert "Orchestrator instructions:" in message
    assert "Focus on failing tests" in message
    assert "Task payload (JSON):" in message
    assert json_payload in message


def test_format_subagent_task_message_json_only_when_no_instructions():
    json_payload = '{"wave_id": 1}'
    assert format_subagent_task_message(json_payload, None) == json_payload


def test_build_fixer_task_summarizes_prior_proposed():
    board = Blackboard(
        spec=minimal_migration_spec(),
        wave=1,
        proposed=ProposedPatchBatch(
            wave_id=1,
            patches=[
                ProposedPatch(
                    file_path="app/x.py",
                    unified_diff="--- a\n+++ b\n@@\n-old\n+new\n",
                    occurrence_ids=["app/x.py:1"],
                    rationale="fix",
                )
            ],
            fixer_summary="One file",
        ),
    )
    payload = json.loads(build_fixer_task(board))
    prior = payload["prior_proposed"]
    assert prior["patch_count"] == 1
    assert prior["patch_file_paths"] == ["app/x.py"]
    assert "unified_diff" not in json.dumps(prior)


def test_build_proposed_patch_batch_accepts_compact_prior_proposed():
    prior_batch = ProposedPatchBatch(
        wave_id=1,
        patches=[],
        fixer_summary="empty wave",
        api_mappings={"compas.PRECISION": "compas.tolerance.TOL"},
    )
    summary = _summarize_prior_proposed(prior_batch)
    assert "patches" not in summary
    batch = build_proposed_patch_batch(
        {"essential_tool_outputs": []},
        wave_id=2,
        prior_proposed=summary,
    )
    assert batch.api_mappings == {"compas.PRECISION": "compas.tolerance.TOL"}
    assert batch.patches == []


def test_parse_inline_migrator_edits_recovers_json_array():
    messages = [
        AIMessage(
            content=(
                "Applied migrations:\n"
                '[{"file_path": "app/x.py", "old_string": "import old", '
                '"new_string": "import new"}]'
            )
        )
    ]
    outputs = parse_inline_migrator_edits(messages)
    assert len(outputs) == 1
    content = outputs[0]["content"]
    assert content["file_path"] == "app/x.py"
    assert content["old_string"] == "import old"
    assert content["new_string"] == "import new"


def test_parse_inline_migrator_edits_drops_invalid_on_disk(tmp_path):
    target = tmp_path / "app" / "x.py"
    target.parent.mkdir(parents=True)
    target.write_text("import kept\n", encoding="utf-8")
    messages = [
        AIMessage(
            content=json.dumps(
                [
                    {
                        "file_path": str(target),
                        "old_string": "import missing",
                        "new_string": "import new",
                    }
                ]
            )
        )
    ]
    findings = {
        "essential_tool_outputs": parse_inline_migrator_edits(messages),
        "inline_edits_recovered": 1,
        "compute_diff_tool_count": 0,
    }
    assert stage_recovered_inline_edits(StagedWorkspace(tmp_path), findings) == {}


def test_recovered_inline_edits_are_staged(tmp_path):
    target = tmp_path / "x.py"
    target.write_text("import old\n", encoding="utf-8")
    edits = [{"file_path": str(target), "old_string": "import old", "new_string": "import new"}]
    messages = [AIMessage(content="Applied migrations:\n" + json.dumps(edits))]
    findings = {"essential_tool_outputs": parse_inline_migrator_edits(messages), "inline_edits_recovered": 1}

    assert stage_recovered_inline_edits(StagedWorkspace(tmp_path), findings) == {str(target): "import new\n"}


def test_apply_fixer_result_merges_proposed_batch():
    board = Blackboard(spec=minimal_migration_spec(), wave=1)
    batch = ProposedPatchBatch(
        patches=[
            ProposedPatch(
                file_path="/tmp/target/app.py",
                unified_diff="--- a\n+++ b\n",
                occurrence_ids=["app.py:10"],
                rationale="Update import",
            )
        ],
        wave_id=2,
        fixer_summary="One file",
    )
    apply_fixer_result(board, json.dumps(batch.model_dump(mode="json")))
    assert board.proposed is not None
    assert board.proposed.wave_id == 2
    assert board.wave == 2
    assert len(board.proposed.patches) == 1


def test_fixer_migrator_tools_exclude_web_and_changelog(tmp_path):
    names = {t.name for t in fixer_migrator_tools(StagedWorkspace(tmp_path))}
    assert "read_file" in names
    assert "compute_diff" in names
    assert "web_search" not in names
    assert "fetch_changelog" not in names



import json

from graph.blackboard_utils import merge_manifest
from models import Blackboard, OccurrenceManifest
from tests.conftest import minimal_migration_spec


def test_merged_manifests_get_normalized_occurrence_ids():
    board = Blackboard(spec=minimal_migration_spec())
    payload = {
        "occurrences": [
            {
                "file_path": "app/models.py",
                "line_start": 4,
                "line_end": 4,
                "snippet": "pd.read_csv(path)",
                "package_name": "pandas",
                "api_call": "read_csv",
            }
        ],
        "search_summary": "Found pandas usage in app/models.py",
        "empty": False,
        "coverage": "partial",
        "uncovered_packages": ["numpy"],
    }
    merge_manifest(board, OccurrenceManifest.model_validate(payload))
    assert board.manifest is not None
    assert board.manifest.occurrences[0].id == "app/models.py:4"
    assert board.manifest.uncovered_packages == ["numpy"]



import json

import pytest

from graph.subagents.patch_reviewer import (
    _count_changed_diff_lines,
    apply_patch_reviewer_result,
    build_patch_reviewer_task,
    build_trivial_patch_review,
)
from models import (
    Blackboard,
    CodeOccurrence,
    OccurrenceManifest,
    PatchReview,
    PatchReviewItem,
    ProposedPatch,
    ProposedPatchBatch,
)
from tests.conftest import minimal_migration_spec


def test_apply_patch_reviewer_revise_sets_fixer_directives():
    board = Blackboard(
        spec=minimal_migration_spec(),
        proposed=ProposedPatchBatch(
            wave_id=1,
            patches=[
                ProposedPatch(
                    file_path="app/x.py",
                    unified_diff="--- a\n+++ b\n",
                    occurrence_ids=["app/x.py:1"],
                    rationale="fix api",
                )
            ],
        ),
    )
    review = PatchReview(
        items=[
            PatchReviewItem(
                file_path="app/x.py",
                decision="revise",
                scope_ok=False,
                minimal_ok=True,
                revise_instructions="Remove unrelated import churn",
            )
        ],
        batch_decision="revise",
        reviewer_summary="Patch touches unrelated lines",
    )
    apply_patch_reviewer_result(board, json.dumps(review.model_dump(mode="json")))
    assert board.last_review is not None
    assert board.reviewer_rounds == 1
    assert board.fixer_directives is not None
    assert "unrelated import" in board.fixer_directives


def test_build_patch_reviewer_task_requires_proposed():
    board = Blackboard(spec=minimal_migration_spec())
    with pytest.raises(ValueError, match="proposed"):
        build_patch_reviewer_task(board)


def test_build_patch_reviewer_task_renders_the_compact_manifest():
    """Raw rows cost ~300 tokens each (snippet, context, indent); the reviewer gets the fixer's view."""
    manifest = OccurrenceManifest(
        occurrences=[
            CodeOccurrence(
                file_path="app/models.py",
                line_start=line,
                line_end=line,
                snippet="relation('User')",
                package_name="sqlalchemy",
                api_call="orm.relation",
                context_before="class Issue(Base):\n    id = Column(Integer)",
                context_after="    title = Column(String)",
                api_status="removed",
            )
            for line in range(1, 201)
        ],
        search_summary="found",
        empty=False,
        coverage="complete",
        uncovered_packages=[],
    )
    board = Blackboard(
        spec=minimal_migration_spec(),
        manifest=manifest,
        proposed=ProposedPatchBatch(
            wave_id=1,
            patches=[
                ProposedPatch(
                    file_path="app/models.py",
                    unified_diff="--- a\n+++ b\n",
                    occurrence_ids=["app/models.py:1"],
                    rationale="relation -> relationship",
                )
            ],
        ),
    )

    task = build_patch_reviewer_task(board)

    payload = json.loads(task[: task.index("\nOccurrenceManifest: ")])
    assert "occurrence_manifest" not in payload
    assert payload["proposed"]["patches"][0]["file_path"] == "app/models.py"
    assert "OccurrenceManifest: 200 uses of 1 members in 1 files." in task
    assert "context_before" not in task and "class Issue(Base)" not in task
    assert len(task) < 3000


def _manifest_for_paths(*paths: str) -> OccurrenceManifest:
    return OccurrenceManifest(
        occurrences=[
            CodeOccurrence(
                file_path=path,
                line_start=1,
                line_end=1,
                snippet="x",
                package_name="pkg",
                api_call="fn",
            )
            for path in paths
        ],
        search_summary="found",
        empty=False,
        coverage="complete",
        uncovered_packages=[],
    )


def test_count_changed_diff_lines_ignores_headers_and_context():
    diff = "\n".join(
        [
            "--- a/app/x.py",
            "+++ b/app/x.py",
            "@@ -1,3 +1,3 @@",
            " context",
            "-old",
            "+new",
            " more context",
        ]
    )
    assert _count_changed_diff_lines(diff) == 2


def test_build_trivial_patch_review_auto_approves_small_batch():
    board = Blackboard(
        spec=minimal_migration_spec(),
        manifest=_manifest_for_paths("app/x.py"),
        proposed=ProposedPatchBatch(
            wave_id=1,
            patches=[
                ProposedPatch(
                    file_path="app/x.py",
                    unified_diff="--- a\n+++ b\n@@\n-old\n+new\n",
                    occurrence_ids=["app/x.py:1"],
                    rationale="fix api",
                )
            ],
        ),
    )
    review = build_trivial_patch_review(board)
    assert review is not None
    assert review.batch_decision == "approve"
    assert review.items[0].decision == "approve"


def test_build_trivial_patch_review_auto_approves_three_manifest_scoped_patches():
    board = Blackboard(
        spec=minimal_migration_spec(),
        manifest=_manifest_for_paths("app/a.py", "app/b.py", "app/c.py"),
        proposed=ProposedPatchBatch(
            wave_id=1,
            patches=[
                ProposedPatch(
                    file_path=f"app/{name}.py",
                    unified_diff="--- a\n+++ b\n@@\n-old\n+new\n",
                    occurrence_ids=[f"app/{name}.py:1"],
                    rationale="fix",
                )
                for name in ("a", "b", "c")
            ],
        ),
    )
    review = build_trivial_patch_review(board)
    assert review is not None
    assert review.batch_decision == "approve"
    assert len(review.items) == 3


def test_build_trivial_patch_review_skips_large_batch():
    board = Blackboard(
        spec=minimal_migration_spec(),
        manifest=_manifest_for_paths(*(f"app/{i}.py" for i in range(7))),
        proposed=ProposedPatchBatch(
            wave_id=1,
            patches=[
                ProposedPatch(
                    file_path=f"app/{i}.py",
                    unified_diff="--- a\n+++ b\n@@\n-old\n+new\n",
                    occurrence_ids=[f"app/{i}.py:1"],
                    rationale="fix",
                )
                for i in range(7)
            ],
        ),
    )
    assert build_trivial_patch_review(board) is None


def test_build_trivial_patch_review_skips_out_of_manifest_patch():
    board = Blackboard(
        spec=minimal_migration_spec(),
        manifest=_manifest_for_paths("app/x.py"),
        proposed=ProposedPatchBatch(
            wave_id=1,
            patches=[
                ProposedPatch(
                    file_path="other/y.py",
                    unified_diff="--- a\n+++ b\n@@\n-old\n+new\n",
                    occurrence_ids=["other/y.py:1"],
                    rationale="fix",
                )
            ],
        ),
    )
    assert build_trivial_patch_review(board) is None



import warnings

from langgraph.errors import GraphRecursionError

from graph.subgraphs.fixer_graph import (
    ROUND_CAP_HELD_BACK,
    _invoke_migrator_collecting_messages,
    _route_after_propose,
    build_fixer_graph,
)


def test_build_fixer_graph_no_runnable_config_warnings():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        build_fixer_graph().compile()
    config_warnings = [
        w for w in caught
        if issubclass(w.category, UserWarning)
        and "config" in str(w.message).lower()
        and "RunnableConfig" in str(w.message)
    ]
    assert config_warnings == []


def test_route_after_propose_retries_when_directives_and_no_outputs():
    state = {
        "fixer_directives": "fix imports",
        "subgraph_pass": 1,
        "max_subgraph_retries": 3,
        "migrator_findings": {},
    }
    assert _route_after_propose(state) == "retry_propose"


def test_route_after_propose_retries_when_the_baseline_failed_and_no_outputs():
    state = {
        "baseline": {"passed": False, "output_tail": "E   TypeError: boom"},
        "subgraph_pass": 1,
        "max_subgraph_retries": 3,
        "migrator_findings": {},
    }
    assert _route_after_propose(state) == "retry_propose"


def test_route_after_propose_does_not_retry_on_instructions_alone():
    state = {
        "orchestrator_instructions": "Patch yaml.load calls",
        "baseline": {"passed": True, "summary": "All 3 test(s) passed."},
        "subgraph_pass": 1,
        "max_subgraph_retries": 3,
        "migrator_findings": {},
    }
    assert _route_after_propose(state) == "format_batch"


def test_parse_fixer_task_node_keeps_instructions_and_baseline():
    from graph.subgraphs.fixer_graph import parse_fixer_task_node

    payload = {
        "migration_spec": {"max_retries": 2},
        "orchestrator_instructions": "  Patch yaml.load calls  ",
        "baseline": {"passed": False, "output_tail": "E   TypeError: boom"},
        "wave_id": 1,
    }

    state = parse_fixer_task_node({"messages": [HumanMessage(content=json.dumps(payload))]}, {})

    assert state["orchestrator_instructions"] == "Patch yaml.load calls"
    assert state["baseline"] == payload["baseline"]


def test_propose_patches_message_leads_with_instructions_and_ends_with_the_baseline(monkeypatch):
    from graph.subgraphs import fixer_graph

    received = []

    class _FakeAgent:
        def stream(self, inputs, _config, *, stream_mode=None):
            received.append(inputs["messages"][0]["content"])
            yield {"messages": [HumanMessage(content="task")]}

    monkeypatch.setattr(fixer_graph, "_build_fixer_migrator_agent", lambda _repo_root, _cap=None: _FakeAgent())
    state = {
        "migration_spec": {"target_repo_path": "/tmp/target"},
        "orchestrator_instructions": "Patch yaml.load calls",
        "baseline": {"passed": False, "output_tail": "E   TypeError: boom"},
    }

    fixer_graph.propose_patches_node(state, {})

    message = received[0]
    assert message.startswith("Orchestrator instructions (follow these first):\nPatch yaml.load calls")
    closing = message.index("Follow the Fixer migrator procedure")
    assert message.index("E   TypeError: boom") < closing
    assert message.index("Last test snapshot") < message.index("Baseline test run before any patch")


def _compute_diff_tool_message(call_id: str, file_path: str) -> ToolMessage:
    return ToolMessage(
        content=json.dumps(
            {
                "status": "success",
                "file_path": file_path,
                "has_changes": True,
                "old_string": "from compas.robots import Configuration",
                "new_string": "from compas_robots import Configuration",
            }
        ),
        name="compute_diff",
        tool_call_id=call_id,
    )


def test_invoke_migrator_collecting_messages_keeps_tool_outputs_from_full_state():
    """Values-mode streaming: the final short agent turn must not drop tool outputs."""
    tool_common = _compute_diff_tool_message("cd-common", "src/common.py")
    tool_test = _compute_diff_tool_message("cd-test", "tests/test_common.py")

    class _FakeAgent:
        def stream(self, _inputs, _config, *, stream_mode=None):
            assert stream_mode == "values"
            yield {"messages": [HumanMessage(content="task")]}
            yield {"messages": [HumanMessage(content="task"), tool_common, tool_test]}
            yield {
                "messages": [
                    HumanMessage(content="task"),
                    tool_common,
                    tool_test,
                    AIMessage(content="Edits proposed via compute_diff."),
                ]
            }

    messages = _invoke_migrator_collecting_messages(_FakeAgent(), "task", {})
    findings = collect_migrator_findings(messages)
    assert len(findings["essential_tool_outputs"]) == 2


def test_invoke_migrator_collecting_messages_keeps_partial_on_recursion():
    tool_msg = _compute_diff_tool_message("cd1", "app/x.py")

    class _FakeAgent:
        def stream(self, _inputs, _config, *, stream_mode=None):
            yield {"messages": [HumanMessage(content="task"), tool_msg]}
            raise GraphRecursionError("limit")

    messages = _invoke_migrator_collecting_messages(_FakeAgent(), "task", {})
    findings = collect_migrator_findings(messages)
    assert len(findings["essential_tool_outputs"]) == 1


class _AgentEndingEmpty:
    """First turn: one edit, then an empty reply (a reply cut off in hidden reasoning)."""

    def __init__(self, empty_replies: int):
        self.empty_replies = empty_replies
        self.inputs: list[list] = []

    def stream(self, inputs, _config, *, stream_mode=None):
        history = [m if not isinstance(m, dict) else HumanMessage(content=m["content"]) for m in inputs["messages"]]
        self.inputs.append(history)
        call = len(self.inputs)
        edit = _compute_diff_tool_message(f"cd{call}", f"app/f{call}.py")
        reply = AIMessage(content="") if call <= self.empty_replies else AIMessage(content="done")
        yield {"messages": history + [edit, reply]}


def test_an_empty_reply_does_not_end_the_round(monkeypatch):
    monkeypatch.setenv("FIXER_EMPTY_REPLY_RETRIES", "2")
    agent = _AgentEndingEmpty(empty_replies=1)

    messages = _invoke_migrator_collecting_messages(agent, "task", {})

    assert len(agent.inputs) == 2
    continued = agent.inputs[1]
    assert "empty" in continued[-1].content and isinstance(continued[-1], HumanMessage)
    assert not any(isinstance(m, AIMessage) and not m.content for m in continued)
    assert len(collect_migrator_findings(messages)["essential_tool_outputs"]) == 2


def test_empty_replies_are_retried_a_bounded_number_of_times(monkeypatch):
    monkeypatch.setenv("FIXER_EMPTY_REPLY_RETRIES", "2")
    agent = _AgentEndingEmpty(empty_replies=10)

    _invoke_migrator_collecting_messages(agent, "task", {})

    assert len(agent.inputs) == 3


def test_the_fixer_task_carries_over_a_batch_that_was_not_applied():
    from graph.subagents.fixer import build_fixer_task
    from models.migration_executor import ExecutionReport, PatchResult

    board = Blackboard(spec=minimal_migration_spec(), wave=1)
    board.proposed = ProposedPatchBatch(
        wave_id=1,
        patches=[ProposedPatch(file_path="/t/app.py", unified_diff="@@ -1 +1 @@\n-a\n+b\n", occurrence_ids=[], rationale="")],
    )

    carried = json.loads(build_fixer_task(board))["carry_over"]
    assert carried == [{"file_path": "/t/app.py", "unified_diff": "@@ -1 +1 @@\n-a\n+b\n"}]

    board.last_apply = ExecutionReport(results=[PatchResult(file_path="/t/app.py", status="applied")], iteration=1)
    assert json.loads(build_fixer_task(board))["carry_over"] == []


def _test_patch_board(path: str, *, policy: str, ecosystem: str = "pypi") -> Blackboard:
    manifest = _manifest_for_paths("app/x.py")
    manifest.test_occurrences = _manifest_for_paths(path).occurrences
    return Blackboard(
        spec=minimal_migration_spec().model_copy(update={"test_edit_policy": policy, "ecosystem": ecosystem}),
        manifest=manifest,
        proposed=ProposedPatchBatch(
            wave_id=1,
            patches=[
                ProposedPatch(
                    file_path=path,
                    unified_diff="--- a\n+++ b\n@@\n-old\n+new\n",
                    occurrence_ids=[f"{path}:1"],
                    rationale="harness",
                )
            ],
        ),
    )


@pytest.mark.parametrize(
    "path,ecosystem",
    [("tests/test_x.py", "pypi"), ("app/conftest.py", "pypi"), ("src/test/java/com/x/FooTest.java", "maven")],
)
def test_fast_path_never_approves_a_test_patch_when_test_edits_are_forbidden(path, ecosystem):
    assert build_trivial_patch_review(_test_patch_board(path, policy="forbid", ecosystem=ecosystem)) is None


@pytest.mark.parametrize(
    "path,ecosystem", [("tests/test_x.py", "pypi"), ("src/test/java/com/x/FooTest.java", "maven")]
)
def test_fast_path_approves_a_test_patch_on_a_test_harness_site_under_harness_only(path, ecosystem):
    review = build_trivial_patch_review(_test_patch_board(path, policy="harness_only", ecosystem=ecosystem))
    assert review is not None and review.batch_decision == "approve"


def test_fast_path_skips_a_test_patch_outside_the_test_harness_sites():
    board = _test_patch_board("tests/test_x.py", policy="harness_only")
    board.proposed.patches[0].file_path = "app/tests/test_other.py"
    assert build_trivial_patch_review(board) is None


def _read_call_turn(call_id: str) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[{"name": "read_file", "args": {"file_path": "app/x.py"}, "id": call_id}],
    )


class _StepCapAgent:
    """First run reads until the step cap stops it; later runs replay ``repair_states``."""

    #: The fixer agent's graph nodes: one model call passes the four that are not `__start__`.
    nodes = dict.fromkeys(("__start__", "model", "tools", "ModelCallCap.before_model", "RepeatedFailingCallGuard.after_model"))

    def __init__(self, repair_states):
        self.calls = []
        self._repair_states = repair_states

    def stream(self, inputs, config, *, stream_mode=None):
        self.calls.append((inputs, config))
        if len(self.calls) == 1:
            read = ToolMessage(content='{"status": "success"}', tool_call_id="r1", name="read_file")
            yield {"messages": [HumanMessage(content="task"), _read_call_turn("r1"), read, _read_call_turn("r2")]}
            raise GraphRecursionError("limit")
        yield from self._repair_states(inputs["messages"])


def test_step_cap_without_edits_continues_the_pass_instead_of_discarding_its_reads():
    """Gemini 3.8 Flash read ~20 files per pass, hit the step cap, and every retry pass started
    from the bare task again (django-swingtime: 5 passes, 72 reads, no edit)."""
    edit = _compute_diff_tool_message("cd1", "app/x.py")
    agent = _StepCapAgent(lambda messages: iter([{"messages": [*messages, edit]}]))

    messages = _invoke_migrator_collecting_messages(agent, "task", {"recursion_limit": 40, "tags": ["t"]})

    assert len(agent.calls) == 2
    repair_inputs, repair_config = agent.calls[1]
    sent = repair_inputs["messages"]
    assert [type(m) for m in sent] == [HumanMessage, AIMessage, ToolMessage, AIMessage, ToolMessage, HumanMessage]
    assert sent[4].tool_call_id == "r2"  # the call the stop left unanswered is closed
    assert "compute_diff" in sent[-1].content
    assert repair_config["recursion_limit"] == 4 * ROUND_CAP_HELD_BACK + 1 and repair_config["tags"] == ["t"]
    assert len(collect_migrator_findings(messages)["essential_tool_outputs"]) == 1


def test_step_cap_after_an_edit_needs_no_extra_turn():
    edit = _compute_diff_tool_message("cd1", "app/x.py")

    class _EditedThenCapped:
        calls = 0

        def stream(self, _inputs, _config, *, stream_mode=None):
            self.calls += 1
            yield {"messages": [HumanMessage(content="task"), edit, _read_call_turn("r2")]}
            raise GraphRecursionError("limit")

    agent = _EditedThenCapped()
    messages = _invoke_migrator_collecting_messages(agent, "task", {"recursion_limit": 40})
    assert agent.calls == 1
    assert len(collect_migrator_findings(messages)["essential_tool_outputs"]) == 1


def test_step_cap_hit_again_in_the_extra_turn_returns_what_the_pass_has():
    def capped_again(messages):
        yield {"messages": [*messages, _read_call_turn("r3")]}
        raise GraphRecursionError("limit")

    agent = _StepCapAgent(capped_again)
    messages = _invoke_migrator_collecting_messages(agent, "task", {"recursion_limit": 40})
    assert len(agent.calls) == 2
    assert collect_migrator_findings(messages)["essential_tool_outputs"] == []


import pytest


@pytest.mark.parametrize(
    ("env", "reader"),
    [
        ("FIXER_NUM_PREDICT", "graph.subgraphs.fixer_graph:fixer_num_predict"),
        ("PATCH_REVIEWER_NUM_PREDICT", "graph.subagents.patch_reviewer:patch_reviewer_num_predict"),
        ("WEB_SEARCH_NUM_PREDICT", "graph.subagents.web_search:web_search_num_predict"),
        ("ORCHESTRATOR_NUM_PREDICT", "graph.deep_orchestrator:orchestrator_num_predict"),
    ],
)
def test_subagent_output_is_capped_well_above_its_legitimate_turns(monkeypatch, env, reader):
    """Uncapped, every agent looped for 131,072 tokens at least once; real turns peaked at 24.8k."""
    import importlib

    module, name = reader.split(":")
    read = getattr(importlib.import_module(module), name)

    monkeypatch.delenv(env, raising=False)
    assert read() == 32768
    monkeypatch.setenv(env, "none")
    assert read() is None
    monkeypatch.setenv(env, "8192")
    assert read() == 8192


def test_a_retry_pass_tells_the_fixer_its_previous_pass_made_no_edit(monkeypatch):
    """At temperature 0 an identical retry replays the same pass: qwen's fixer repeated a
    27,735-token turn without an edit three times, 24 minutes each."""
    from graph.subgraphs import fixer_graph

    received = []

    class _FakeAgent:
        def stream(self, inputs, _config, *, stream_mode=None):
            received.append(inputs["messages"][0]["content"])
            yield {"messages": [HumanMessage(content="task")]}

    monkeypatch.setattr(fixer_graph, "_build_fixer_migrator_agent", lambda _repo_root, _cap=None: _FakeAgent())
    state = {
        "migration_spec": {"target_repo_path": "/tmp/target"},
        "orchestrator_instructions": "Patch yaml.load calls",
        "baseline": {"passed": False, "output_tail": "E   TypeError: boom"},
    }

    fixer_graph.propose_patches_node({**state, "subgraph_pass": 1}, {})
    fixer_graph.propose_patches_node({**state, "subgraph_pass": 2, "max_subgraph_retries": 3}, {})

    first, retry = received
    assert "previous pass" not in first.lower()
    assert retry.startswith("Retry (pass 2 of 3):")
    assert "without a successful compute_diff" in retry
    assert retry[retry.index("\n\n") + 2:] == first


def test_a_tool_call_the_provider_cannot_parse_is_retried_within_the_pass(monkeypatch):
    """gpt-oss put prose before a tool call's JSON; Ollama rejected it and the whole fixer handoff
    failed as subagent_failure, costing the wave."""
    from graph.subgraphs import fixer_graph

    received = []

    class _FakeAgent:
        def stream(self, inputs, _config, *, stream_mode=None):
            received.append(inputs["messages"][0]["content"])
            if len(received) == 1:
                raise RuntimeError(
                    "error parsing tool call: raw='We don't have find tool.{\"file_path\": \"a.py\"}', "
                    "err=invalid character 'W' looking for beginning of value (status code: -1)"
                )
            yield {"messages": [HumanMessage(content="task")]}

    monkeypatch.setattr(fixer_graph, "_build_fixer_migrator_agent", lambda _repo_root, _cap=None: _FakeAgent())
    monkeypatch.setattr(fixer_graph, "invoke_with_provider_retry", lambda call: call())
    state = {"migration_spec": {"target_repo_path": "/tmp/target"}, "subgraph_pass": 1}

    result = fixer_graph.propose_patches_node(state, {})

    first, retry = received
    assert "migrator_findings" in result
    assert retry.startswith(first)
    assert "could not be parsed" in retry and "invalid character 'W'" in retry



def test_the_next_round_is_told_the_names_the_last_round_left_undefined():
    """nanobot pilot 3: continuing the round instead resent ~180k tokens on each of 106 calls."""
    from graph.subagents.fixer import _summarize_prior_proposed
    from graph.subgraphs.fixer_graph import undefined_names_note
    from models.patching import ProposedPatchBatch

    batch = ProposedPatchBatch(patches=[], wave_id=1, undefined_names={"app/p.py": {"full_response": 445}})

    note = undefined_names_note(_summarize_prior_proposed(batch))

    assert "app/p.py: full_response (line 445)" in note
    assert undefined_names_note(_summarize_prior_proposed(ProposedPatchBatch(patches=[], wave_id=1))) == ""
