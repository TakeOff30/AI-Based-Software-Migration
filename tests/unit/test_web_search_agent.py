"""The web-search agent reports a failure instead of inventing research it never did."""

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from graph import orchestrator_delegate as od
from graph.orchestrator_tools import OrchestratorToolContext
from models import Blackboard
from tests.conftest import minimal_migration_spec
from utils.budget_tracker import BudgetTracker


class _ToolModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def test_a_provider_that_keeps_failing_ends_the_search_with_an_error(monkeypatch):
    """Gemini turns came back with finish_reason 'error' until the retries ran out; the repair
    turn then asked for JSON and the model wrote two generic notes without one search."""
    failed = AIMessage(content="", response_metadata={"finish_reason": "error"})
    invented = AIMessage(content='{"notes": [{"package_name": "httpx", "breaking_change": "httpx replaces requests", "source": "memory"}], "summary": "s"}')
    monkeypatch.setattr(od, "make_chat_model", lambda **kwargs: _ToolModel(messages=iter([failed] * 3 + [invented] * 3)))
    monkeypatch.setattr("utils.agent_middleware.time.sleep", lambda seconds: None)
    board = Blackboard(spec=minimal_migration_spec())
    tools = OrchestratorToolContext(board=board, tracker=BudgetTracker(board))

    result = tools.run_web_search(target_packages="httpx")

    assert result["status"] == "error"
    assert board.knowledge == []


def test_a_substitution_is_researched_without_changelogs():
    """Offered fetch_changelog on tweepy, Gemini sent 757 calls in one turn, mostly changelogs
    with invented version pairs (requests 2.34.2 -> 0.28.1), and the turn failed after 173 s."""
    from graph.subagents.web_search import WebSearchToolContext, web_search_tools

    substitution = {tool.name for tool in web_search_tools(WebSearchToolContext(), "substitution")}
    version = {tool.name for tool in web_search_tools(WebSearchToolContext(), "version")}

    assert substitution == {"web_search", "read_page"}
    assert version == {"fetch_changelog", "web_search", "read_page"}


def test_an_agent_stopped_for_repeating_a_read_still_hands_in_its_digest(monkeypatch):
    from tools import knowledge

    monkeypatch.setattr(knowledge, "_fetch_page_text", lambda url: "client.sign(uri)\n")
    read = {"name": "read_page", "args": {"url": "https://oauthlib.readthedocs.io/en/latest/oauth1/client.html"}}
    digest = {"notes": [{"package_name": "oauthlib", "old_api": "requests_oauthlib.OAuth1", "new_api": "oauthlib.oauth1.Client.sign",
                         "breaking_change": "sign the request yourself", "example": "uri, headers, body = client.sign(uri)",
                         "source": read["args"]["url"], "confidence": "high"}], "summary": "sign with oauthlib"}
    replies = [AIMessage(content="", tool_calls=[{**read, "id": f"r{n}"}]) for n in range(3)]
    replies.append(AIMessage(content="", tool_calls=[{"name": "ResearchDigest", "args": digest, "id": "d"}]))
    replies.append(AIMessage(content="done"))
    monkeypatch.setattr(od, "make_chat_model", lambda **kwargs: _ToolModel(messages=iter(replies)))
    board = Blackboard(spec=minimal_migration_spec())

    result = OrchestratorToolContext(board=board, tracker=BudgetTracker(board)).run_web_search(target_packages="oauthlib")

    assert result["status"] == "ok" and result["summary"] == "sign with oauthlib"
    assert board.knowledge[0].example == "uri, headers, body = client.sign(uri)"


def test_a_substitution_digest_may_only_name_the_libraries_the_developer_chose():
    """Gemini kept recommending authlib, which neither SBOM contains, and keeping requests-oauthlib."""
    import pytest
    from pydantic import ValidationError

    from models import ResearchDigest
    from models.research import research_digest_for

    schema = research_digest_for(["httpx", "oauthlib"])
    note = {"package_name": "authlib", "breaking_change": "use authlib", "source": "https://docs.authlib.org"}

    with pytest.raises(ValidationError):
        schema.model_validate({"notes": [note], "summary": "s"})
    digest = schema.model_validate({"notes": [{**note, "package_name": "oauthlib"}], "summary": "s"})
    assert ResearchDigest.model_validate_json(digest.model_dump_json()).notes[0].package_name == "oauthlib"
    assert schema.model_json_schema()["$defs"]["ApiMigrationNote"]["properties"]["package_name"]["enum"] == ["httpx", "oauthlib"]


def test_the_web_search_agent_of_a_substitution_answers_in_the_restricted_schema(monkeypatch):
    import pytest

    captured = {}

    class _Built(Exception):
        pass

    def fake_create_agent(**kwargs):
        captured.update(kwargs)
        raise _Built

    monkeypatch.setattr(od, "create_agent", fake_create_agent)
    spec = minimal_migration_spec().model_copy(update={
        "migration_type": "substitution", "source_libraries": ["requests"], "target_libraries": ["httpx"]})
    board = Blackboard(spec=spec)
    with pytest.raises(_Built):
        od.invoke_web_search(board, BudgetTracker(board))

    from pydantic import ValidationError

    [answer] = [tool for tool in captured["tools"] if tool.name == "ResearchDigest"]
    schema = answer.args_schema
    note = {"package_name": "authlib", "breaking_change": "b", "source": "s"}
    with pytest.raises(ValidationError):
        schema.model_validate({"notes": [note], "summary": "s"})
    assert schema.model_validate({"notes": [{**note, "package_name": "httpx"}], "summary": "s"})
