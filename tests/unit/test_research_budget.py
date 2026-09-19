"""Lookup tools stop answering after a fixed number of calls per migrator run."""

from utils.research_budget import ResearchBudget


def web_search(query: str, max_results: int = 5) -> dict:
    """Search the web."""
    return {"status": "success", "query": query}


def fetch_changelog(package_name: str) -> dict:
    """Fetch a changelog."""
    return {"status": "success", "package": package_name}


def test_calls_pass_through_until_the_shared_budget_is_spent():
    budget = ResearchBudget(max_calls=3)
    search = budget.wrap(web_search)
    changelog = budget.wrap(fetch_changelog)

    assert search("a")["status"] == "success"
    assert changelog("numpy")["status"] == "success"
    assert search("b")["status"] == "success"

    exhausted = search("c")
    assert exhausted["status"] == "budget_exhausted"
    assert "3" in exhausted["message"]
    assert budget.spent == 3


def test_wrapped_tool_keeps_its_name_signature_and_docstring():
    import inspect

    wrapped = ResearchBudget(max_calls=1).wrap(web_search)

    assert wrapped.__name__ == "web_search"
    assert wrapped.__doc__ == "Search the web."
    assert list(inspect.signature(wrapped).parameters) == ["query", "max_results"]


def test_each_budget_instance_counts_independently():
    first, second = ResearchBudget(max_calls=1), ResearchBudget(max_calls=1)
    first.wrap(web_search)("a")

    assert second.wrap(web_search)("a")["status"] == "success"
    assert first.wrap(web_search)("a")["status"] == "budget_exhausted"


def test_reset_refills_the_budget_for_tools_already_wrapped():
    budget = ResearchBudget(max_calls=1)
    search = budget.wrap(web_search)
    search("a")
    assert search("b")["status"] == "budget_exhausted"

    budget.reset(max_calls=2)

    assert search("c")["status"] == "success"
    assert search("d")["status"] == "success"
    assert search("e")["status"] == "budget_exhausted"
