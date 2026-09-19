from pathlib import Path

_PROMPT_DIR = Path(__file__).parent


def _load(name: str) -> str:
    return (_PROMPT_DIR / f"{name}.md").read_text()


orchestrator_system_prompt = _load("orchestrator")
fixer_migrator_system_prompt = _load("fixer_migrator")
proposed_patch_formatter_system_prompt = _load("proposed_patch_formatter")
code_reviewer_system_prompt = _load("code_reviewer")
web_search_system_prompt = _load("web_search_agent")
patch_reviewer_system_prompt = _load("patch_reviewer")


def orchestrator_system_prompt_for(retriever: str) -> str:
    """Base orchestrator prompt plus the section describing the selected code reviewer.

    The `run_code_reviewer` tool is the same for both reviewers, but what it brings
    back and how far instructions reach differ, so the orchestrator is told which
    one it has (`system_prompts/orchestrator_reviewer_<retriever>.md`).
    """
    return orchestrator_system_prompt + "\n\n" + _load(f"orchestrator_reviewer_{retriever}")
