from deepagents import create_deep_agent
from langchain_core.tools import StructuredTool

from candidate_retrieval.models import LibraryCandidateList, QueryWebFindings
from candidate_retrieval.system_prompts import (
    library_search_system_prompt,
    orchestrator_system_prompt,
)
from tools import knowledge
from utils.agent_utils import make_chat_ollama

web_search_tool = StructuredTool.from_function(knowledge.web_search)

library_search_subagent = {
    "name": "library_search",
    "description": (
        "Searches the web for Python library alternatives, migration targets, "
        "and security-patched versions. Returns structured library names and "
        "evidence URLs for one orchestrator-assigned search task."
    ),
    "system_prompt": library_search_system_prompt,
    "tools": [web_search_tool],
    "response_format": QueryWebFindings,
}


def build_orchestrator():
    return create_deep_agent(
        model=make_chat_ollama(temperature=0.1),
        system_prompt=orchestrator_system_prompt,
        subagents=[library_search_subagent],
        response_format=LibraryCandidateList,
        name="candidate_retrieval_orchestrator",
    )
