"""Web search Deep Agents subagent (ResearchDigest → blackboard knowledge)."""

from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass, field
from typing import Any

from langchain_core.tools import StructuredTool

from graph.blackboard_utils import merge_research
from graph.subagent_results import parse_subagent_structured_output
from models import Blackboard, ResearchDigest
from system_prompts import web_search_system_prompt
from tools import knowledge
from utils.agent_utils import tool_guard


_DEFAULT_NUM_PREDICT = 32768


def web_search_num_predict() -> int | None:
    """Max generated tokens for web-search-agent LLM calls (``WEB_SEARCH_NUM_PREDICT``).

    The only capped agent: summarising raw web text, it is the one that loops (a
    131,072-token turn of 549 s, 3,917 of them reasoning; earlier a 31k one). The cap
    sits well above its legitimate turns (under 12k) and reasoning counts against it.
    """
    raw = os.getenv("WEB_SEARCH_NUM_PREDICT", str(_DEFAULT_NUM_PREDICT)).strip()
    if not raw or raw.lower() in ("none", "off"):
        return None
    return int(raw)

WEB_SEARCH_AGENT_NAME = "web-search-agent"


@dataclass(frozen=True)
class WebSearchLimits:
    """Hard per-handoff budgets; the agent is told to write its digest once one is spent."""

    max_searches: int = 6
    max_pages: int = 3
    max_consecutive_errors: int = 2
    page_max_chars: int = 6000

    @classmethod
    def from_env(cls) -> "WebSearchLimits":
        return cls(
            max_searches=int(os.getenv("WEB_SEARCH_MAX_SEARCHES", cls.max_searches)),
            max_pages=int(os.getenv("WEB_SEARCH_MAX_PAGES", cls.max_pages)),
            max_consecutive_errors=int(
                os.getenv("WEB_SEARCH_MAX_CONSECUTIVE_ERRORS", cls.max_consecutive_errors)
            ),
            page_max_chars=int(os.getenv("WEB_SEARCH_PAGE_MAX_CHARS", cls.page_max_chars)),
        )


def _normalize_query(query: str) -> str:
    return " ".join(query.lower().split())


def _changelog_window(content: str, from_version: str, to_version: str, max_chars: int) -> tuple[str, bool]:
    """Excerpt starting where the version range first appears (changelogs list newest first)."""
    positions = [p for p in (content.find(to_version), content.find(from_version)) if p >= 0]
    rest = content[min(positions):] if positions else content
    return rest[:max_chars], len(rest) > max_chars


@dataclass
class WebSearchToolContext:
    """State of one web-search handoff; its bound methods are the agent's tools.

    Budgets are enforced here rather than left to the prompt: without them the agent
    re-worded failing queries until the recursion limit discarded all its notes.
    """

    limits: WebSearchLimits = field(default_factory=WebSearchLimits.from_env)
    searches_used: int = 0
    pages_used: int = 0
    consecutive_errors: int = 0
    seen_queries: set[str] = field(default_factory=set)
    pages: dict[str, dict[str, Any]] = field(default_factory=dict)
    # One AI turn may issue parallel tool calls, which ToolNode runs on threads.
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def _stop(self, status: str, reason: str) -> dict[str, Any]:
        return {
            "status": status,
            "message": f"{reason} Do not call more tools: write the ResearchDigest now with the notes you have.",
        }

    def _take_page(self) -> dict[str, Any] | None:
        with self._lock:
            if self.pages_used >= self.limits.max_pages:
                return self._stop("budget_exhausted", f"Page budget of {self.limits.max_pages} is used up.")
            self.pages_used += 1
        return None

    @tool_guard
    def web_search(self, query: str, max_results: int = 5) -> dict[str, Any]:
        """Search the web for release notes, migration guides and API change discussions.

        Combine the package name, the old API name and a migration keyword, e.g.
        'pandas DataFrame.append removed replacement'. Never repeat or re-word a query that
        returned nothing or an error.
        """
        with self._lock:
            if self.searches_used >= self.limits.max_searches:
                return self._stop("budget_exhausted", f"Search budget of {self.limits.max_searches} is used up.")
            if self.consecutive_errors >= self.limits.max_consecutive_errors:
                return self._stop("search_unavailable", "Web search is failing on this host.")
            self.searches_used += 1
            normalized = _normalize_query(query)
            if normalized in self.seen_queries:
                return {"status": "duplicate_query", "message": "This query was already run; use its results."}
            self.seen_queries.add(normalized)
        result = knowledge.web_search(query, max_results)
        with self._lock:
            self.consecutive_errors = self.consecutive_errors + 1 if result.get("status") == "error" else 0
        return result

    @tool_guard
    def read_page(self, url: str) -> dict[str, Any]:
        """Read the text of one page from a web_search result (release notes, migration guide).

        Read only a page whose snippet shows it answers a focus API; the text is truncated.
        """
        with self._lock:
            if url in self.pages:
                return self.pages[url]
        stopped = self._take_page()
        if stopped:
            return stopped
        text = knowledge.fetch_page_text(url)
        if text is None:
            return {"status": "error", "message": f"Could not read {url}."}
        page = {
            "status": "success",
            "url": url,
            "text": text[: self.limits.page_max_chars],
            "truncated": len(text) > self.limits.page_max_chars,
        }
        with self._lock:
            self.pages[url] = page
        return page

    @tool_guard
    def fetch_changelog(self, package_name: str, from_version: str, to_version: str) -> dict[str, Any]:
        """Fetch the package's changelog from its PyPI project URLs, from the version range on.

        Call it at most once per package. The excerpt starts where the versions first appear.
        """
        stopped = self._take_page()
        if stopped:
            return stopped
        result = knowledge.fetch_changelog(package_name, from_version, to_version)
        content = result.get("changelog_content")
        if isinstance(content, str):
            excerpt, truncated = _changelog_window(content, from_version, to_version, self.limits.page_max_chars)
            result = {**result, "changelog_content": excerpt, "truncated": truncated}
        return result


def web_search_tools(ctx: WebSearchToolContext) -> list[StructuredTool]:
    return [
        StructuredTool.from_function(ctx.fetch_changelog),
        StructuredTool.from_function(ctx.web_search),
        StructuredTool.from_function(ctx.read_page),
    ]


def build_web_search_subagent() -> dict[str, Any]:
    return {
        "name": WEB_SEARCH_AGENT_NAME,
        "description": (
            "Fetches changelogs and web guidance for upgraded packages. "
            "Returns ResearchDigest with ApiMigrationNote entries."
        ),
        "system_prompt": web_search_system_prompt,
        "tools": web_search_tools(WebSearchToolContext()),
        "response_format": ResearchDigest,
    }


def build_web_search_task(
    board: Blackboard,
    *,
    target_packages: list[str] | None = None,
    focus_apis: list[str] | None = None,
    orchestrator_instructions: str | None = None,
) -> str:
    spec = board.spec.model_dump(mode="json")
    packages = target_packages or sorted(board.spec.sbom_diff.all_changed_packages)
    if board.manifest is not None and not target_packages:
        packages = list(
            dict.fromkeys([*packages, *board.manifest.uncovered_packages])
        )
    payload = {
        "migration_spec": spec,
        "target_packages": packages,
        "focus_apis": focus_apis or [],
        "existing_knowledge": [n.model_dump(mode="json") for n in board.knowledge],
        "manifest_packages_found": (
            board.manifest.packages_found if board.manifest else {}
        ),
        "orchestrator_instructions": orchestrator_instructions,
    }
    return json.dumps(payload, indent=2, default=str)


def apply_web_search_result(board: Blackboard, task_tool_content: str) -> ResearchDigest:
    digest = parse_subagent_structured_output(task_tool_content, ResearchDigest)
    merge_research(board, digest)
    return digest
