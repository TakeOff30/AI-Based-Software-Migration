"""Record/replay of the web-search agent's lookups, for reproducible benchmark runs.

`WEB_SEARCH_CACHE_MODE=record` keeps every search result, page and changelog the agent
read under `WEB_SEARCH_CACHE_DIR`; `replay` serves only those and answers anything else with
status `not_recorded`, so a replayed run sees the same web and never reaches the network.
"""

from __future__ import annotations

import os

from candidate_retrieval.snapshot import SnapshotMode, SnapshotStore
from tools import knowledge
from tools.search_backend import LiveDDGSBackend, RecordedSearchBackend, set_search_backend

CACHE_MODE_ENV = "WEB_SEARCH_CACHE_MODE"
CACHE_DIR_ENV = "WEB_SEARCH_CACHE_DIR"
DEFAULT_CACHE_DIR = "snapshots"
SNAPSHOT_ID = "web_search"


def configure_web_research_from_env() -> SnapshotMode:
    """Wire the search backend and the page/changelog cache to one store; live leaves both alone."""
    mode = SnapshotMode((os.getenv(CACHE_MODE_ENV) or SnapshotMode.LIVE.value).strip().lower())
    if mode is SnapshotMode.LIVE:
        return mode
    store = SnapshotStore(
        root=os.getenv(CACHE_DIR_ENV) or DEFAULT_CACHE_DIR,
        snapshot_id=SNAPSHOT_ID,
        mode=mode,
    )
    # In replay the store answers from disk or raises, so the live backend is never called.
    set_search_backend(RecordedSearchBackend(LiveDDGSBackend(), store))
    knowledge.configure(cache=store)
    return mode
