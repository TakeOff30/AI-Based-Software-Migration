"""Audit trail for one candidate-retrieval run.

Reproducibility has a floor that LLM sampling cannot break: whatever the model
returned, the run must stay *auditable*. The manifest records what data the run
read (store hashes, corpus), what the model was asked and answered, and which
tools it called, so any candidate can be traced back to its evidence.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from pydantic import BaseModel, Field

from candidate_retrieval.snapshot.store import SnapshotMode

logger = logging.getLogger(__name__)


class LLMCall(BaseModel):
    stage: str
    prompt: str
    response: str
    elapsed_s: float | None = None


class ToolCallRecord(BaseModel):
    name: str
    tool_input: Any = None
    output: Any = None


class RunManifest(BaseModel):
    snapshot_id: str
    mode: SnapshotMode
    #: None when the run used no LLM, which is the default.
    model: str | None = None
    started_at: datetime
    finished_at: datetime
    corpus_id: str | None = None
    store_hashes: dict[str, str] = Field(default_factory=dict)
    ranking_weights: dict[str, float] = Field(default_factory=dict)
    llm_calls: list[LLMCall] = Field(default_factory=list)
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


def _now() -> datetime:
    return datetime.now(timezone.utc)


class ManifestRecorder:
    """Collects a run's activity and renders it as a `RunManifest`."""

    def __init__(
        self,
        *,
        snapshot_id: str,
        mode: SnapshotMode,
        model: str | None = None,
        corpus_id: str | None = None,
        ranking_weights: dict[str, float] | None = None,
    ):
        self._snapshot_id = snapshot_id
        self._mode = mode
        self._model = model
        self._corpus_id = corpus_id
        self._ranking_weights = dict(ranking_weights or {})
        self._store_hashes: dict[str, str] = {}
        self._llm_calls: list[LLMCall] = []
        self._tool_calls: list[ToolCallRecord] = []
        self._errors: list[str] = []
        self._started_at = _now()

    def set_store_hashes(self, hashes: dict[str, str]) -> None:
        self._store_hashes = dict(hashes)

    def record_llm(self, *, stage: str, prompt: str, response: str, elapsed_s: float | None = None) -> None:
        self._llm_calls.append(
            LLMCall(stage=stage, prompt=prompt, response=response, elapsed_s=elapsed_s)
        )

    def record_tool(self, *, name: str, tool_input: Any, output: Any) -> None:
        self._tool_calls.append(ToolCallRecord(name=name, tool_input=tool_input, output=output))

    def record_error(self, message: str) -> None:
        logger.warning("Run manifest error: %s", message)
        self._errors.append(message)

    def callback_handler(self, *, stage: str) -> "ManifestCallbackHandler":
        return ManifestCallbackHandler(self, stage=stage)

    def finish(self) -> RunManifest:
        return RunManifest(
            snapshot_id=self._snapshot_id,
            mode=self._mode,
            model=self._model,
            corpus_id=self._corpus_id,
            started_at=self._started_at,
            finished_at=_now(),
            store_hashes=self._store_hashes,
            ranking_weights=self._ranking_weights,
            llm_calls=self._llm_calls,
            tool_calls=self._tool_calls,
            errors=self._errors,
        )

    def write(self, path: Path | str) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(json.loads(self.finish().model_dump_json()), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        logger.info("Run manifest written to %s", target)
        return target


class ManifestCallbackHandler(BaseCallbackHandler):
    """Feeds LangChain's callbacks into a `ManifestRecorder`.

    Starts and ends are paired by LangChain's `run_id`, so nested or concurrent
    agent calls never mix one prompt with another's response.
    """

    def __init__(self, recorder: ManifestRecorder, *, stage: str):
        self._recorder = recorder
        self._stage = stage
        self._pending_prompts: dict[UUID, str] = {}
        self._pending_tools: dict[UUID, tuple[str, Any]] = {}

    def on_llm_start(self, serialized, prompts, *, run_id=None, **kwargs) -> None:
        self._pending_prompts[run_id] = prompts[0] if prompts else ""

    def on_llm_end(self, response, *, run_id=None, **kwargs) -> None:
        self._recorder.record_llm(
            stage=self._stage,
            prompt=self._pending_prompts.pop(run_id, ""),
            response=_first_generation_text(response),
        )

    def on_llm_error(self, error, *, run_id=None, **kwargs) -> None:
        self._pending_prompts.pop(run_id, None)
        self._recorder.record_error(f"{self._stage} LLM error: {error}")

    def on_tool_start(self, serialized, input_str, *, run_id=None, **kwargs) -> None:
        name = (serialized or {}).get("name", "unknown")
        self._pending_tools[run_id] = (name, input_str)

    def on_tool_end(self, output, *, run_id=None, **kwargs) -> None:
        name, tool_input = self._pending_tools.pop(run_id, ("unknown", None))
        self._recorder.record_tool(name=name, tool_input=tool_input, output=output)

    def on_tool_error(self, error, *, run_id=None, **kwargs) -> None:
        name, _ = self._pending_tools.pop(run_id, ("unknown", None))
        self._recorder.record_error(f"{name} tool error: {error}")


def _first_generation_text(response: Any) -> str:
    generations = getattr(response, "generations", None) or []
    for batch in generations:
        for generation in batch:
            text = getattr(generation, "text", None)
            if text:
                return text
    return ""
