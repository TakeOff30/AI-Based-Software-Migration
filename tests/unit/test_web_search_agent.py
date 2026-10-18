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

    schema = research_digest_for(["httpx", "oauthlib"], modules=["httpx", "oauthlib"])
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


def test_a_note_that_routes_through_another_library_is_dropped_whatever_package_it_names():
    """Gemini 3.1 Flash-Lite filed `authlib.integrations.httpx_client.OAuth1Client` under
    package_name "oauthlib", which the package enum allowed. Refusing the whole digest lost its
    valid notes too, so only the offending notes are dropped, and the answer says which."""
    from models.research import research_digest_for

    schema = research_digest_for(["httpx", "oauthlib"], modules=["httpx", "oauthlib"])
    base = {"package_name": "oauthlib", "breaking_change": "b", "source": "https://docs.authlib.org"}
    allowed = {**base, "new_api": "oauthlib.oauth1.Client.sign",
               "example": "import json\nimport httpx\nfrom oauthlib.oauth1 import Client\n\nclass OAuth1(httpx.Auth): ..."}
    notes = [
        {**base, "new_api": "authlib.integrations.httpx_client.OAuth1Client"},
        {**base, "example": "from authlib.integrations.httpx_client import OAuth1Client\n"},
        allowed,
        {**base, "new_api": "Client.sign"},
    ]

    digest, feedback = schema.model_validate({"notes": notes, "summary": "s"}).accept()

    assert [n.new_api for n in digest.notes] == ["oauthlib.oauth1.Client.sign", "Client.sign"]
    assert "authlib" in feedback and "2 notes" in feedback


def test_the_answer_tool_tells_the_model_which_notes_it_dropped():
    from graph.orchestrator_delegate import _answer_tool
    from models.research import research_digest_for

    schema = research_digest_for(["httpx", "oauthlib"], modules=["httpx", "oauthlib"])
    tool = _answer_tool(schema)
    note = {"package_name": "oauthlib", "breaking_change": "b", "source": "s",
            "new_api": "authlib.integrations.httpx_client.OAuth1Client"}

    message = tool.invoke({"type": "tool_call", "id": "a", "name": tool.name,
                           "args": {"notes": [note], "summary": "s"}})

    assert "authlib" in message.content and "call ResearchDigest again" in message.content
    assert message.artifact.notes == []


def _search_then_digest(query: str) -> list[AIMessage]:
    search = {"name": "web_search", "args": {"query": query}, "id": "s"}
    digest = {"notes": [], "summary": "no engine answered"}
    return [
        AIMessage(content="", tool_calls=[search]),
        AIMessage(content="", tool_calls=[{"name": "ResearchDigest", "args": digest, "id": "d"}]),
        AIMessage(content="done"),
    ]


def test_research_without_one_answered_search_is_reported_unavailable_and_may_be_retried(monkeypatch):
    """The dspy run's outage came back as `status: ok, notes: 0` and the prompt said not to retry."""
    from tools import knowledge

    monkeypatch.setattr(knowledge, "web_search", lambda query, max_results=5: {"status": "unavailable", "message": "blocked"})
    replies = _search_then_digest("any_llm completion") + _search_then_digest("any_llm completion")
    monkeypatch.setattr(od, "make_chat_model", lambda **kwargs: _ToolModel(messages=iter(replies)))
    board = Blackboard(spec=minimal_migration_spec())
    tools = OrchestratorToolContext(board=board, tracker=BudgetTracker(board))

    first = tools.run_web_search(target_packages="httpx")
    second = tools.run_web_search(target_packages="httpx")

    assert first["status"] == "research_unavailable" and first["successful_searches"] == 0
    assert second["status"] == "research_unavailable"
    assert board.research_unavailable == 2


def test_research_with_an_answered_search_is_ok_even_without_notes(monkeypatch):
    from tools import knowledge

    monkeypatch.setattr(knowledge, "web_search", lambda query, max_results=5: {"status": "success", "results": [], "total": 0})
    monkeypatch.setattr(od, "make_chat_model", lambda **kwargs: _ToolModel(messages=iter(_search_then_digest("q"))))
    board = Blackboard(spec=minimal_migration_spec())

    result = OrchestratorToolContext(board=board, tracker=BudgetTracker(board)).run_web_search(target_packages="httpx")

    assert result["status"] == "ok" and result["notes"] == 0
    assert (result["successful_searches"], result["empty_searches"]) == (0, 1)


def test_a_substitution_task_names_the_target_documentation(monkeypatch):
    from graph.subagents.web_search import build_web_search_task
    from models.input_layer import MigrationSpec, SBOMDiff
    from tools import knowledge
    import json

    monkeypatch.setattr(
        knowledge,
        "fetch_release_docs",
        lambda name, version: {"description": "...", "project_urls": {"Documentation": "https://mozilla-ai.github.io/any-llm/"}},
    )
    spec = MigrationSpec(
        migration_type="substitution", sbom_diff=SBOMDiff(added={"any-llm-sdk": "1.12.1"}, removed={"litellm": "1.70.0"}),
        source_repo_path="/tmp/s", target_repo_path="/tmp/t", test_command="pytest", python_version="3.12",
        source_libraries=["litellm"], target_libraries=["any-llm-sdk"],
    )

    payload = json.loads(build_web_search_task(Blackboard(spec=spec)))

    assert payload["target_documentation"] == [
        {
            "package": "any-llm-sdk",
            "version": "1.12.1",
            "readme": "read_package_readme('any-llm-sdk')",
            "urls": ["https://pypi.org/project/any-llm-sdk/1.12.1/", "https://mozilla-ai.github.io/any-llm/"],
        }
    ]
