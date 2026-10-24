"""Subagent result merging, patch review, and fixer graph wiring."""

import json

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.errors import GraphRecursionError

from graph.migrator_findings import (
    build_proposed_patch_batch,
    collect_migrator_findings,
    parse_inline_migrator_edits,
)
from graph.subagents.fixer import _summarize_prior_proposed, build_fixer_task
from graph.subagents.patch_reviewer import apply_patch_reviewer_result, build_trivial_patch_review
from graph.subgraphs.fixer_graph import (
    ROUND_CAP_HELD_BACK,
    _invoke_migrator_collecting_messages,
    stage_recovered_inline_edits,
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
from tools.staged_workspace import StagedWorkspace


def _snapshot(raw_output: str, *, passed: bool = False):
    from graph.utils import build_test_run_snapshot

    return build_test_run_snapshot(
        {"status": "success", "passed": passed, "raw_output": raw_output, "timed_out": False}
    )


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


