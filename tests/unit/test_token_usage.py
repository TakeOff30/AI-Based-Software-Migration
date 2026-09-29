"""Token usage accounting across every chat-model call of a pipeline run."""

from uuid import uuid4

from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult

from models import Blackboard
from tests.conftest import minimal_migration_spec
from utils.pipeline_callbacks import build_pipeline_callbacks
from utils.token_usage import TokenUsageHandler


def _result(usage: dict | None) -> LLMResult:
    message = AIMessage(content="ok", usage_metadata=usage)
    return LLMResult(generations=[[ChatGeneration(message=message)]])


def test_accumulates_input_and_output_tokens_over_calls():
    board = Blackboard(spec=minimal_migration_spec())
    handler = TokenUsageHandler(board)

    handler.on_llm_end(_result({"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}), run_id=uuid4())
    handler.on_llm_end(_result({"input_tokens": 50, "output_tokens": 5, "total_tokens": 55}), run_id=uuid4())

    assert board.input_tokens == 150
    assert board.output_tokens == 25


def test_a_response_without_usage_metadata_adds_nothing():
    board = Blackboard(spec=minimal_migration_spec())

    TokenUsageHandler(board).on_llm_end(_result(None), run_id=uuid4())

    assert board.input_tokens == 0
    assert board.output_tokens == 0


def test_pipeline_callbacks_count_tokens_on_the_given_board():
    board = Blackboard(spec=minimal_migration_spec())

    handlers = build_pipeline_callbacks(board=board)

    assert any(isinstance(h, TokenUsageHandler) and h.board is board for h in handlers)


def test_concurrent_responses_are_all_counted():
    from concurrent.futures import ThreadPoolExecutor

    board = Blackboard(spec=minimal_migration_spec())
    handler = TokenUsageHandler(board)
    usage = {"input_tokens": 3, "output_tokens": 1, "total_tokens": 4}

    def burst(_):
        for _ in range(200):
            handler.on_llm_end(_result(usage), run_id=uuid4())

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(burst, range(8)))

    assert board.input_tokens == 8 * 200 * 3
    assert board.output_tokens == 8 * 200 * 1
