from deepagents import create_deep_agent
from langchain_core.tools import StructuredTool

from candidate_retrieval.models import QueryWebFindings, WebCandidateSet
from candidate_retrieval.system_prompts import (
    library_search_system_prompt,
    orchestrator_system_prompt,
)
from tools import knowledge
from utils.agent_utils import make_chat_ollama

#: `get_document` only resolves against a frozen corpus; in live mode it reports
#: an error, which is the correct signal to the agent that snippets are all it has.
_SEARCH_TOOLS = [
    StructuredTool.from_function(knowledge.web_search),
    StructuredTool.from_function(knowledge.get_document),
]

library_search_subagent = {
    "name": "library_search",
    "description": (
        "Searches for substitute libraries, migration targets and security-patched "
        "versions for one orchestrator-assigned angle. Returns package names, a "
        "relation label and the evidence ids that support each name."
    ),
    "system_prompt": library_search_system_prompt,
    "tools": _SEARCH_TOOLS,
    "response_format": QueryWebFindings,
}


def build_orchestrator():
    """Discovery only: the orchestrator names and labels candidates, it never ranks.

    Ranking is a deterministic function of security metrics computed downstream, so
    the agent is given no security input and cannot influence the final order.
    """
    return create_deep_agent(
        model=make_chat_ollama(temperature=0.1),
        system_prompt=orchestrator_system_prompt,
        subagents=[library_search_subagent],
        response_format=WebCandidateSet,
        name="candidate_retrieval_orchestrator",
    )
