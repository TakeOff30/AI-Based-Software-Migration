"""The pipeline reports each test run to the callbacks without putting it in an agent's context."""

from typing import Any

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.runnables import RunnableLambda

from models.testing import TestRunSnapshot
from utils.pipeline_callbacks import TEST_RUN_EVENT, emit_test_run


class _Events(BaseCallbackHandler):
    def __init__(self) -> None:
        self.events: list[tuple[str, Any]] = []

    def on_custom_event(self, name, data, **kwargs) -> None:
        self.events.append((name, data))


def test_a_test_run_inside_a_run_reaches_the_callbacks_with_its_whole_output():
    snapshot = TestRunSnapshot(status="failure", passed=False, raw_output_tail="25 failed")
    listener = _Events()

    RunnableLambda(lambda _: emit_test_run(snapshot, "E   TypeError\n25 failed")).invoke(None, {"callbacks": [listener]})

    assert listener.events == [(TEST_RUN_EVENT, {"raw_output": "E   TypeError\n25 failed", "passed": False})]


def test_a_test_run_outside_a_run_is_not_an_error():
    emit_test_run(TestRunSnapshot(status="success", passed=True), "")
