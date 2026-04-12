from pathlib import Path

_PROMPT_DIR = Path(__file__).parent


def _load(name: str) -> str:
    return (_PROMPT_DIR / f"{name}.md").read_text()


root_agent_system_prompt = _load("root_agent")
code_retriever_system_prompt = _load("code_retriever")
manifest_formatter_system_prompt = _load("manifest_formatter")
code_migrator_system_prompt = _load("code_migrator")
migration_plan_formatter_system_prompt = _load("migration_plan_formatter")
migration_executor_system_prompt = _load("migration_executor")
execution_report_formatter_system_prompt = _load("execution_report_formatter")
migration_validator_system_prompt = _load("migration_validator")
