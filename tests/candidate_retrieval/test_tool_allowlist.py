import logging

from candidate_retrieval.graph.middleware import ToolAllowlistMiddleware


class FakeTool:
    def __init__(self, name):
        self.name = name


class FakeRequest:
    def __init__(self, tools):
        self.tools = tools

    def override(self, *, tools):
        return FakeRequest(tools)


DEEPAGENTS_BUILTINS = ["edit_file", "glob", "grep", "ls", "read_file", "write_file", "write_todos"]


def request_with(names):
    return FakeRequest([FakeTool(n) for n in names])


def run(middleware, names):
    captured = {}

    def handler(request):
        captured["tools"] = [t.name for t in request.tools]
        return "response"

    result = middleware.wrap_model_call(request_with(names), handler)
    return captured["tools"], result


class TestToolAllowlist:
    def test_withholds_every_tool_outside_the_allow_list(self):
        """Deep Agents offers the orchestrator 8 tools; only `task` is its job."""
        offered, _ = run(
            ToolAllowlistMiddleware({"task"}), DEEPAGENTS_BUILTINS + ["task"]
        )

        assert offered == ["task"]

    def test_passes_the_response_through_untouched(self):
        _, result = run(ToolAllowlistMiddleware({"task"}), ["task"])

        assert result == "response"

    def test_keeps_every_allow_listed_tool(self):
        offered, _ = run(
            ToolAllowlistMiddleware({"web_search", "get_document"}),
            DEEPAGENTS_BUILTINS + ["web_search", "get_document"],
        )

        assert sorted(offered) == ["get_document", "web_search"]

    def test_an_empty_request_stays_empty(self):
        offered, _ = run(ToolAllowlistMiddleware({"task"}), [])

        assert offered == []

    def test_warns_when_an_allow_listed_tool_is_absent(self, caplog):
        """Otherwise a mis-built agent looks like a model that refuses to act."""
        with caplog.at_level(logging.WARNING):
            run(ToolAllowlistMiddleware({"task"}), DEEPAGENTS_BUILTINS)

        assert "not present in the request" in caplog.text
        assert "task" in caplog.text

    def test_dict_shaped_tools_are_matched_by_name(self):
        middleware = ToolAllowlistMiddleware({"task"})
        request = FakeRequest([{"name": "task"}, {"name": "read_file"}])

        captured = {}
        middleware.wrap_model_call(
            request, lambda r: captured.setdefault("tools", [t["name"] for t in r.tools])
        )

        assert captured["tools"] == ["task"]
