"""The orchestrator sees its LLM-call budget, keeps a reserve for a review, caps each fixer round and
stops when the oracle stops improving."""

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from graph.deep_orchestrator import build_orchestrator_initial_message, run_deep_orchestrator_node
from graph.orchestrator_tools import OrchestratorToolContext
from graph.subgraphs.fixer_graph import _invoke_migrator_collecting_messages
from graph.migrator_findings import collect_migrator_findings
from models import Blackboard, ProposedPatch, ProposedPatchBatch, RoundProgress
from models.testing import OracleRun, TestRunSnapshot
from tests.conftest import minimal_migration_spec
from utils.agent_middleware import ModelCallCap
from utils.budget_tracker import BudgetLimits, BudgetTracker, NoProgress

LIMITS = BudgetLimits(
    llm_calls_limit=500, fixer_iterations_limit=20, fixer_round_max_calls=80, reserve_margin_calls=10,
    reviewer_estimate_calls=15, no_progress_rounds=3,
)


def _board(**fields) -> Blackboard:
    return Blackboard(spec=minimal_migration_spec(), **fields)


def _oracle_snapshot(passed: int, failed: int) -> TestRunSnapshot:
    return TestRunSnapshot(status="failure", passed=False, oracle=OracleRun(passed=passed, failed=failed))


def test_the_status_shows_limit_remaining_rounds_and_reserve():
    board = _board(llm_calls=300, fixer_round_calls=[120, 100], reviewer_pass_calls=[12])

    status = BudgetTracker(board, LIMITS).status()

    assert status["llm_calls_limit"] == 500 and status["llm_calls_remaining"] == 200
    assert status["avg_calls_per_fixer_round"] == 110
    assert status["reserve"] == 22
    assert status["next_fixer_round_cap"] == 80


def test_before_any_review_the_reserve_uses_the_estimate():
    status = BudgetTracker(_board(llm_calls=480), LIMITS).status()

    assert status["reserve"] == 25 and status["next_fixer_round_cap"] == 0


def test_the_orchestrator_status_and_first_message_carry_the_budget():
    board = _board(llm_calls=40)
    ctx = OrchestratorToolContext(board=board, tracker=BudgetTracker(board, LIMITS))

    assert ctx.read_blackboard_status()["blackboard"]["budget"]["llm_calls_remaining"] == 460
    message = build_orchestrator_initial_message(board, LIMITS)
    assert '"llm_calls_limit": 500' in message and '"fixer_iterations_limit": 20' in message
    assert "max_retries" not in message


def test_run_fixer_is_refused_when_only_the_reserve_is_left(monkeypatch):
    board = _board(llm_calls=480, reviewer_pass_calls=[12])
    called = []
    monkeypatch.setattr("graph.orchestrator_tools.invoke_fixer", lambda *a, **k: called.append(k))
    ctx = OrchestratorToolContext(board=board, tracker=BudgetTracker(board, LIMITS))

    result = ctx.run_fixer()

    assert called == [] and result["error_code"] == "budget_reserve"
    assert board.stop_reason == "llm_reserve"


def test_run_fixer_caps_the_round_and_records_its_calls(monkeypatch):
    board = _board(llm_calls=100)
    seen = {}

    def fixer(board, tracker, **kwargs):
        seen.update(kwargs)
        board.llm_calls += 30
        board.proposed = ProposedPatchBatch(
            wave_id=1, fixer_summary="moved lm.py to any_llm", api_mappings={"litellm.completion": "any_llm.completion"},
            patches=[ProposedPatch(file_path="lm.py", unified_diff="@@\n-a\n+b\n", occurrence_ids=[], rationale="")],
        )
        return {"status": "ok", "patches": 1}

    monkeypatch.setattr("graph.orchestrator_tools.invoke_fixer", fixer)
    ctx = OrchestratorToolContext(board=board, tracker=BudgetTracker(board, LIMITS))

    result = ctx.run_fixer()

    assert seen["round_call_cap"] == 80
    assert board.fixer_round_calls == [30]
    assert result["budget"]["llm_calls_remaining"] == 370


def _round(oracle=0, suite=0, collection=0, remaining=None) -> RoundProgress:
    return RoundProgress(oracle_passed=oracle, suite_passed=suite, collection_errors=collection, remaining_removed=remaining)


def test_no_progress_for_k_rounds_stops_the_run(monkeypatch):
    board = _board(
        baseline=_oracle_snapshot(0, 21),
        round_progress=[_round(3, 40, 0, 0), _round(3, 40, 0, 0), _round(2, 38, 0, 0), _round(3, 40, 0, 0)],
    )
    monkeypatch.setattr("graph.orchestrator_tools.invoke_fixer", lambda *a, **k: pytest.fail("no new round"))
    ctx = OrchestratorToolContext(board=board, tracker=BudgetTracker(board, LIMITS))

    with pytest.raises(NoProgress):
        ctx.run_fixer()


def test_a_gain_within_k_rounds_keeps_the_run_going(monkeypatch):
    board = _board(baseline=_oracle_snapshot(0, 21), round_progress=[_round(0), _round(0), _round(1)])
    monkeypatch.setattr("graph.orchestrator_tools.invoke_fixer", lambda *a, **k: {"status": "ok", "patches": 0})
    ctx = OrchestratorToolContext(board=board, tracker=BudgetTracker(board, LIMITS))

    assert ctx.run_fixer()["status"] == "ok"


def test_a_test_round_records_its_oracle_passes(tmp_path, monkeypatch):
    from graph import utils as graph_utils

    board = _board()
    monkeypatch.setattr(
        graph_utils.execution, "run_tests",
        lambda *a, **k: {"status": "success", "passed": False, "raw_output": "=== oracle: x ===\n2 failed, 5 passed in 1s\n"
                         "=== project test suite ===\n1 passed in 1s\n", "timed_out": False},
    )

    graph_utils.run_migration_tests(board)

    assert board.oracle_passes == [5]
    assert board.round_progress == [RoundProgress(oracle_passed=5, suite_passed=1, collection_errors=0, remaining_removed=None)]


def test_rounds_that_clear_imports_count_as_progress_while_the_oracle_cannot_load():
    """dspy: the oracle loads only once every litellm import on `import dspy`'s path is gone."""
    blocked = TestRunSnapshot(status="failure", passed=False, collection_errors=25, oracle=OracleRun(passed=0, failed=1))
    board = _board(
        baseline=blocked,
        round_progress=[_round(0, 0, 25, 30), _round(0, 0, 25, 22), _round(0, 0, 25, 14), _round(0, 0, 18, 9)],
    )

    assert BudgetTracker(board, LIMITS).rounds_without_progress() == 0


def test_fewer_collection_errors_count_against_earlier_rounds_not_the_baseline():
    """dspy's baseline fails loading conftest, one error; the rounds then fail file by file, 75 down to 73."""
    conftest_failure = TestRunSnapshot(status="failure", passed=False, collection_errors=1, oracle=OracleRun(passed=0, failed=1))
    board = _board(baseline=conftest_failure, round_progress=[_round(0, 0, 75, 15), _round(0, 0, 74, 15), _round(0, 0, 73, 15)])

    assert BudgetTracker(board, LIMITS).rounds_without_progress() == 0


def test_more_project_tests_passing_is_progress():
    board = _board(baseline=_oracle_snapshot(0, 21), round_progress=[_round(0, 100), _round(0, 100), _round(0, 150)])

    assert BudgetTracker(board, LIMITS).rounds_without_progress() == 0


def test_rounds_that_improve_nothing_are_counted():
    board = _board(baseline=_oracle_snapshot(0, 21), round_progress=[_round(2, 50, 0, 3), _round(2, 49, 1, 3), _round(1, 50, 0, 4)])

    assert BudgetTracker(board, LIMITS).rounds_without_progress() == 2


def test_no_progress_ends_the_run_with_its_own_reason(monkeypatch):
    board = _board()

    class _Agent:
        def invoke(self, *_args, **_kwargs):
            board_in_run.running_subagent = None
            raise NoProgress(board_in_run, rounds=3)

    board_in_run = board
    monkeypatch.setattr("graph.deep_orchestrator.build_orchestrator_agent", lambda *a, **k: _Agent())
    monkeypatch.setattr("graph.deep_orchestrator.build_pipeline_callbacks", lambda **_kwargs: [])

    outcome = run_deep_orchestrator_node({"blackboard": board.model_dump(mode="json")})["outcome"]

    assert outcome["status"] == "abort" and outcome["stop_reason"] == "no_progress"
    assert "3 test rounds" in outcome["abort_reason"]


def test_the_budget_abort_keeps_the_end_of_the_test_output_and_the_running_subagent():
    from utils.budget_tracker import build_budget_abort_outcome

    board = _board(
        last_test=TestRunSnapshot(status="failure", passed=False, raw_output_tail="head\n" + "x" * 9000 + "\nLAST LINE"),
        running_subagent="fixer-agent",
    )

    outcome = build_budget_abort_outcome(board, kind="llm_calls", limits=LIMITS)

    assert outcome.test_summary.endswith("LAST LINE") and len(outcome.test_summary) == 8000
    assert outcome.running_subagent == "fixer-agent"


class _ReadingForever:
    """A migrator that only reads: each model call is one read, until the cap ends the loop."""

    #: The fixer agent's graph nodes: one model call passes the four that are not `__start__`.
    nodes = dict.fromkeys(("__start__", "model", "tools", "ModelCallCap.before_model", "RepeatedFailingCallGuard.after_model"))

    def __init__(self, cap: ModelCallCap, *, edit_in_repair: bool):
        self.cap = cap
        self.edit_in_repair = edit_in_repair
        self.runs: list[list] = []

    def stream(self, inputs, _config, *, stream_mode=None):
        history = [m if not isinstance(m, dict) else HumanMessage(content=m["content"]) for m in inputs["messages"]]
        self.runs.append(history)
        n = 0
        while self.cap.before_model({"messages": history}, None) is None:
            n += 1
            if len(self.runs) > 1 and self.edit_in_repair:
                content = '{"status": "success", "file_path": "a.py", "unified_diff": "@@\\n-a\\n+b\\n"}'
                call = {"name": "compute_diff", "args": {"file_path": "a.py", "old_string": "a", "new_string": "b"}, "id": f"e{n}"}
                history = history + [AIMessage(content="", tool_calls=[call]), ToolMessage(content=content, tool_call_id=f"e{n}", name="compute_diff"), AIMessage(content="done")]
                yield {"messages": history}
                return
            call = {"name": "read_file", "args": {"file_path": "a.py"}, "id": f"r{len(self.runs)}-{n}"}
            history = history + [AIMessage(content="", tool_calls=[call]), ToolMessage(content="{}", tool_call_id=call["id"], name="read_file")]
            yield {"messages": history}
        yield {"messages": history + [AIMessage(content="Stopped: round cap")]}


def test_the_round_cap_ends_reading_and_forces_the_repair_turn_for_edits():
    cap = ModelCallCap(10, held_back=3)
    agent = _ReadingForever(cap, edit_in_repair=True)

    messages = _invoke_migrator_collecting_messages(agent, "task", {}, cap=cap)

    assert len(agent.runs) == 2 and "compute_diff now" in agent.runs[1][-1].content
    assert cap.calls <= 10
    assert len(collect_migrator_findings(messages)["essential_tool_outputs"]) == 1


def test_the_cap_holds_back_calls_for_the_repair_turn_and_stops_it_too():
    cap = ModelCallCap(10, held_back=3)
    agent = _ReadingForever(cap, edit_in_repair=False)

    _invoke_migrator_collecting_messages(agent, "task", {}, cap=cap)

    assert cap.calls == 10
    assert sum(1 for m in agent.runs[1] if isinstance(m, AIMessage) and m.tool_calls) == 7


def test_the_cap_ends_a_real_agent_loop():
    from langchain.agents import create_agent
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.tools import tool

    @tool
    def read_file(file_path: str) -> str:
        """Reads."""
        return "content"

    class ReadingModel(GenericFakeChatModel):
        def bind_tools(self, tools, **kwargs):
            return self

    replies = iter(
        AIMessage(content="", id=f"m{n}", tool_calls=[{"name": "read_file", "args": {"file_path": f"f{n}"}, "id": f"c{n}"}])
        for n in range(50)
    )
    cap = ModelCallCap(4)
    agent = create_agent(model=ReadingModel(messages=replies), tools=[read_file], middleware=[cap])

    result = agent.invoke({"messages": [HumanMessage(content="task")]}, {"recursion_limit": 100})

    assert cap.calls == 4 and cap.hit
    assert sum(1 for m in result["messages"] if isinstance(m, ToolMessage)) == 4
    assert result["messages"][-1].content.startswith("Stopped: this round's 4 model calls")


def _snapshot(oracle_passed: int, oracle_failed: int, suite_passed: int) -> TestRunSnapshot:
    return TestRunSnapshot(status="failure", passed=False, passed_tests=suite_passed,
                           oracle=OracleRun(passed=oracle_passed, failed=oracle_failed))


def test_once_the_oracle_is_full_more_passing_suite_tests_are_progress():
    # dolphinscheduler pilot 3: the oracle reached 44 of 44, then the suite went from 175 to 330 passing tests.
    board = _board(baseline=_snapshot(0, 44, 0), round_progress=[_round(43, 0), _round(44, 0), _round(44, 175), _round(44, 328)])

    assert BudgetTracker(board, LIMITS).rounds_without_progress() == 0


def test_rounds_that_improve_neither_the_oracle_nor_the_suite_are_counted():
    board = _board(baseline=_snapshot(0, 44, 0), round_progress=[_round(44, 300), _round(44, 300), _round(44, 299), _round(43, 300)])

    assert BudgetTracker(board, LIMITS).rounds_without_progress() == 3


def test_a_test_round_records_its_suite_passes(tmp_path, monkeypatch):
    from graph import utils as graph_utils

    board = _board()
    monkeypatch.setattr(
        graph_utils.execution, "run_tests",
        lambda *a, **k: {"status": "success", "passed": False, "raw_output": "=== oracle: x ===\n2 failed, 5 passed in 1s\n"
                         "=== project test suite ===\n1 failed, 7 passed in 1s\n", "timed_out": False},
    )

    graph_utils.run_migration_tests(board)

    assert [(r.oracle_passed, r.suite_passed) for r in board.round_progress] == [(5, 7)]


def test_the_repair_turn_has_the_steps_for_all_its_held_back_calls():
    # dolphinscheduler pilots: each fixer call passes 4 graph steps, so a repair limit of 12 stopped after 3 edits.
    import json

    from langchain.agents import create_agent
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.tools import tool

    from utils.agent_middleware import RepeatedFailingCallGuard

    @tool
    def read_file(file_path: str) -> str:
        """Reads."""
        return "content"

    @tool
    def compute_diff(file_path: str, old_string: str, new_string: str) -> str:
        """Edits."""
        return json.dumps({"status": "success", "file_path": file_path, "unified_diff": f"@@\n-{old_string}\n+{new_string}\n"})

    class ScriptedModel(GenericFakeChatModel):
        def bind_tools(self, tools, **kwargs):
            return self

    reads = [AIMessage(content="", id=f"r{n}", tool_calls=[{"name": "read_file", "args": {"file_path": f"f{n}"}, "id": f"r{n}"}]) for n in range(4)]
    edits = [
        AIMessage(content="", id=f"e{n}", tool_calls=[{"name": "compute_diff", "args": {"file_path": f"f{n}.java", "old_string": "a", "new_string": "b"}, "id": f"e{n}"}])
        for n in range(20)
    ]
    cap = ModelCallCap(10, held_back=6)
    agent = create_agent(
        model=ScriptedModel(messages=iter(reads + edits)), tools=[read_file, compute_diff],
        middleware=[RepeatedFailingCallGuard(), cap],
    )

    messages = _invoke_migrator_collecting_messages(agent, "task", {"recursion_limit": 100_000}, cap=cap)

    assert cap.calls == 10
    assert len(collect_migrator_findings(messages)["essential_tool_outputs"]) == 6
    assert messages[-1].content.startswith("Stopped: this round's 10 model calls")
