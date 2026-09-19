"""Which code reviewer answers `run_code_reviewer`: the CodeQL scan or the ReAct agent."""

from __future__ import annotations

import os

CODE_RETRIEVER_ENV = "CODE_RETRIEVER"
RETRIEVER_CODEQL = "codeql"
RETRIEVER_LLM = "llm"
_RETRIEVERS = (RETRIEVER_CODEQL, RETRIEVER_LLM)


def resolve_code_retriever(name: str | None = None) -> str:
    """`codeql` (default) or `llm`, from the argument or ``CODE_RETRIEVER``."""
    chosen = (name or os.getenv(CODE_RETRIEVER_ENV) or RETRIEVER_CODEQL).strip().lower()
    if chosen not in _RETRIEVERS:
        raise ValueError(f"{CODE_RETRIEVER_ENV}={chosen!r} is not one of {', '.join(_RETRIEVERS)}")
    return chosen
