"""State schema for the fixer LangGraph compiled subagent."""

from __future__ import annotations

from typing import Annotated, Any, TypedDict

from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages

from models.patching import ProposedPatchBatch


class FixerGraphState(TypedDict, total=False):
    """Must include ``messages`` for Deep Agents ``CompiledSubAgent``."""

    messages: Annotated[list[BaseMessage], add_messages]
    structured_response: ProposedPatchBatch | None
    migrator_findings: dict[str, Any] | None

    migration_spec: dict[str, Any]
    occurrence_manifest: dict[str, Any] | None
    knowledge: list[dict[str, Any]]
    prior_proposed: dict[str, Any] | None
    #: Patches of the previous batch that were not applied: staged before the round starts.
    carry_over: list[dict[str, Any]]
    #: Lines around the hunks the previous round applied, as the files are now; they count as read.
    edited_windows: list[dict[str, Any]]
    fixer_directives: str | None
    last_test: dict[str, Any] | None
    baseline: dict[str, Any] | None
    orchestrator_instructions: str | None
    wave_id: int
    subgraph_pass: int
    max_subgraph_retries: int
    #: Model calls the whole round may make (all passes); None leaves the round uncapped.
    round_call_cap: int | None
    round_calls_used: int
    round_cap_hit: bool
