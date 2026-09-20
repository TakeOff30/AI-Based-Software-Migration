import json
from uuid import uuid4

from candidate_retrieval.snapshot import ManifestRecorder, RunManifest, SnapshotMode


def recorder(**kwargs) -> ManifestRecorder:
    defaults = dict(snapshot_id="2026-09-13", mode=SnapshotMode.REPLAY, model="test-model")
    defaults.update(kwargs)
    return ManifestRecorder(**defaults)


class TestRecording:
    def test_captures_prompts_and_responses_not_just_counts(self):
        rec = recorder()

        rec.record_llm(stage="api_mapper", prompt="map these", response="{...}", elapsed_s=1.5)

        manifest = rec.finish()
        assert len(manifest.llm_calls) == 1
        call = manifest.llm_calls[0]
        assert (call.stage, call.prompt, call.response) == ("api_mapper", "map these", "{...}")
        assert call.elapsed_s == 1.5

    def test_captures_tool_calls_in_order(self):
        rec = recorder()

        rec.record_tool(name="web_search", tool_input={"query": "a"}, output={"total": 1})
        rec.record_tool(name="get_document", tool_input={"doc_id": "x"}, output={"text": "t"})

        assert [c.name for c in rec.finish().tool_calls] == ["web_search", "get_document"]

    def test_errors_are_kept_so_a_degraded_run_is_visible(self):
        rec = recorder()

        rec.record_error("orchestrator returned no structured output")

        assert rec.finish().errors == ["orchestrator returned no structured output"]


class TestManifestContent:
    def test_pins_the_inputs_a_reader_needs_to_reproduce_the_run(self):
        rec = recorder(corpus_id="pypi/2026-09-13", ranking_weights={"vd_cvss": 0.5})
        rec.set_store_hashes({"osv": "a" * 64})

        manifest = rec.finish()

        assert manifest.snapshot_id == "2026-09-13"
        assert manifest.mode == SnapshotMode.REPLAY
        assert manifest.corpus_id == "pypi/2026-09-13"
        assert manifest.model == "test-model"
        assert manifest.store_hashes == {"osv": "a" * 64}
        assert manifest.ranking_weights == {"vd_cvss": 0.5}
        assert manifest.finished_at >= manifest.started_at

    def test_writes_readable_json(self, tmp_path):
        rec = recorder()
        rec.record_llm(stage="s", prompt="p", response="r", elapsed_s=0.1)

        path = rec.write(tmp_path / "run.json")

        loaded = json.loads(path.read_text(encoding="utf-8"))
        assert loaded["mode"] == "replay"
        assert loaded["llm_calls"][0]["prompt"] == "p"
        assert RunManifest.model_validate(loaded).llm_calls[0].response == "r"


class TestCallbackHandler:
    def test_llm_start_and_end_are_paired_into_one_call(self):
        rec = recorder()
        handler = rec.callback_handler(stage="orchestrator")
        run_id = uuid4()

        handler.on_llm_start({}, ["the prompt"], run_id=run_id)
        handler.on_llm_end(_FakeLLMResult("the answer"), run_id=run_id)

        manifest = rec.finish()
        assert len(manifest.llm_calls) == 1
        assert manifest.llm_calls[0].prompt == "the prompt"
        assert manifest.llm_calls[0].response == "the answer"
        assert manifest.llm_calls[0].stage == "orchestrator"

    def test_concurrent_runs_do_not_mix_prompts(self):
        rec = recorder()
        handler = rec.callback_handler(stage="s")
        first, second = uuid4(), uuid4()

        handler.on_llm_start({}, ["first prompt"], run_id=first)
        handler.on_llm_start({}, ["second prompt"], run_id=second)
        handler.on_llm_end(_FakeLLMResult("second answer"), run_id=second)
        handler.on_llm_end(_FakeLLMResult("first answer"), run_id=first)

        pairs = {(c.prompt, c.response) for c in rec.finish().llm_calls}
        assert pairs == {("first prompt", "first answer"), ("second prompt", "second answer")}

    def test_an_llm_end_without_a_start_is_still_recorded(self):
        rec = recorder()
        handler = rec.callback_handler(stage="s")

        handler.on_llm_end(_FakeLLMResult("orphan"), run_id=uuid4())

        assert rec.finish().llm_calls[0].prompt == ""

    def test_tool_calls_go_through_the_same_handler(self):
        rec = recorder()
        handler = rec.callback_handler(stage="s")
        run_id = uuid4()

        handler.on_tool_start({"name": "web_search"}, "pandas alternatives", run_id=run_id)
        handler.on_tool_end("{'total': 3}", run_id=run_id)

        tool_call = rec.finish().tool_calls[0]
        assert tool_call.name == "web_search"
        assert tool_call.tool_input == "pandas alternatives"
        assert tool_call.output == "{'total': 3}"


class _FakeLLMResult:
    """Shape of `langchain_core.outputs.LLMResult` the handler reads."""

    def __init__(self, text: str):
        self.generations = [[type("Gen", (), {"text": text})()]]
