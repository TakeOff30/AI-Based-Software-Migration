from pathlib import Path

_PROMPT_DIR = Path(__file__).parent


def _load(name: str) -> str:
    return (_PROMPT_DIR / f"{name}.md").read_text()


keyword_extractor_system_prompt = _load("keyword_extractor")
library_search_system_prompt = _load("library_search")
orchestrator_system_prompt = _load("orchestrator")
