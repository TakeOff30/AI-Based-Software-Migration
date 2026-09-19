from deepagents import create_deep_agent
from langchain_core.tools import StructuredTool

from candidate_retrieval.graph.middleware import ToolAllowlistMiddleware
from candidate_retrieval.models import QueryWebFindings, WebCandidateSet
from candidate_retrieval.system_prompts import (
    library_search_system_prompt,
    orchestrator_system_prompt,
)
from tools import knowledge
from utils.chat_models import make_chat_model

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


#: The orchestrator delegates and nothing else. Deep Agents otherwise injects a
#: filesystem and todo toolkit, leaving `task` one of eight offered tools.
ORCHESTRATOR_TOOLS = {"task"}

#: The subagent searches and reads pages; it has no reason to touch a filesystem.
LIBRARY_SEARCH_TOOLS = {"web_search", "get_document"}


def build_orchestrator():
    """Discovery only: the orchestrator names and labels candidates, it never ranks.

    Ranking is a deterministic function of security metrics computed downstream, so
    the agent is given no security input and cannot influence the final order.
    """
    return create_deep_agent(
        model=make_chat_model(temperature=0.1),
        system_prompt=orchestrator_system_prompt,
        subagents=[library_search_subagent],
        response_format=WebCandidateSet,
        middleware=[ToolAllowlistMiddleware(ORCHESTRATOR_TOOLS)],
        name="candidate_retrieval_orchestrator",
    )
