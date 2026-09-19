"""System prompts, in two sets.

``current`` is the set wired for the CodeQL retriever and the verbatim plan builder.
``legacy`` is the pre-CodeQL set (kept under ``legacy/``) so the earlier multi-agent
system can be benchmarked unchanged. A prompt without a legacy file is shared.
"""

import os
from pathlib import Path

_PROMPT_DIR = Path(__file__).parent
PROMPT_SET_ENV = "PROMPT_SET"
PROMPT_SETS = ("current", "legacy")


def resolve_prompt_set(name: str | None = None) -> str:
    chosen = (name or os.getenv(PROMPT_SET_ENV) or "current").strip().lower()
    if chosen not in PROMPT_SETS:
        raise ValueError(f"{PROMPT_SET_ENV}={chosen!r} is not one of {', '.join(PROMPT_SETS)}")
    return chosen


def load_prompt(name: str, prompt_set: str | None = None) -> str:
    chosen = resolve_prompt_set(prompt_set)
    if chosen != "current":
        variant = _PROMPT_DIR / chosen / f"{name}.md"
        if variant.exists():
            return variant.read_text()
    return (_PROMPT_DIR / f"{name}.md").read_text()


def _load(name: str) -> str:
    return load_prompt(name)


code_retriever_system_prompt = _load("code_retriever")
manifest_formatter_system_prompt = _load("manifest_formatter")
code_migrator_system_prompt = _load("code_migrator")
migration_executor_system_prompt = _load("migration_executor")
execution_report_formatter_system_prompt = _load("execution_report_formatter")
migration_validator_system_prompt = _load("migration_validator")


#: Ablation switch: "0" keeps the baseline test output (and the manifest rows it
#: hints) out of the migrator prompt, so the manifest's own contribution can be measured.
BASELINE_IN_PROMPT_ENV = "MIGRATOR_BASELINE_IN_PROMPT"


def baseline_in_prompt_enabled() -> bool:
    return os.getenv(BASELINE_IN_PROMPT_ENV, "1").strip().lower() not in {"0", "false", "no", "off"}
