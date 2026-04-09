from pathlib import Path

_PROMPT_DIR = Path(__file__).parent


def _load(name: str) -> str:
    return (_PROMPT_DIR / f"{name}.md").read_text()


root_agent_system_prompt = _load("root_agent")
code_retriever_system_prompt = _load("code_retriever")
code_migrator_system_prompt = _load("code_migrator")
migration_executor_system_prompt = _load("migration_executor")
migration_validator_system_prompt = _load("migration_validator")
