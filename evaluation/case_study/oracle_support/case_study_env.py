"""Is the test environment the one the study claims? Standard library only: it runs inside the subject image.

    python - '{"target_distributions": ["any-llm-sdk"], "source_distributions": ["litellm"],
               "source_import_roots": ["litellm"]}' < case_study_env.py

prints `{"target_roots": {"any-llm-sdk": ["any_llm"]}, "problems": [...]}`. The harness's preflight runs it
before any LLM call; the oracle's guard (`case_study_oracle_guard.py`) runs the same checks around each
oracle test. Import roots come from the installed distribution (`top_level.txt`, else the top-level names
in RECORD), never from its name: any-llm-sdk installs `any_llm`.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
import sys
from importlib import metadata


def import_roots(distribution: str) -> list[str]:
    dist = metadata.distribution(distribution)
    top_level = dist.read_text("top_level.txt")
    if top_level:
        return sorted({line.strip() for line in top_level.splitlines() if line.strip()})
    roots: set[str] = set()
    for file in dist.files or ():
        first = file.parts[0] if file.parts else ""
        if first in ("..", "__pycache__") or first.endswith((".dist-info", ".data", ".egg-info", ".pth")):
            continue
        name = first[:-3] if len(file.parts) == 1 and first.endswith(".py") else first if len(file.parts) > 1 else ""
        if name.isidentifier():
            roots.add(name)
    return sorted(roots)


def _distribution_files(dist: metadata.Distribution) -> set[str]:
    return {os.path.realpath(dist.locate_file(file)) for file in dist.files or ()}


def _target_problems(distribution: str, roots_by_dist: dict[str, list[str]]) -> list[str]:
    try:
        dist = metadata.distribution(distribution)
    except metadata.PackageNotFoundError:
        return [f"target {distribution} is not installed"]
    roots = import_roots(distribution)
    roots_by_dist[distribution] = roots
    if not roots:
        return [f"target {distribution}: no import root in top_level.txt or RECORD"]
    problems: list[str] = []
    files = _distribution_files(dist)
    for root in roots:
        try:
            module = sys.modules.get(root) or importlib.import_module(root)
        except Exception as exc:
            problems.append(f"import {root} ({distribution}) failed: {type(exc).__name__}: {exc}")
            continue
        location = getattr(module, "__file__", None)
        if not location or os.path.realpath(location) not in files:
            problems.append(f"{root} is not the installed {distribution}: loaded from {location or 'nowhere (no __file__)'}")
    return problems


def _source_problems(distributions: list[str], import_roots_: list[str]) -> list[str]:
    problems: list[str] = []
    for distribution in distributions:
        try:
            problems.append(f"source {distribution} {metadata.version(distribution)} is still installed")
        except metadata.PackageNotFoundError:
            pass
    for root in import_roots_:
        loaded = sorted(name for name in sys.modules if name == root or name.startswith(f"{root}."))
        if loaded:
            problems.append(f"source module(s) {loaded[:3]} are in sys.modules")
        elif importlib.util.find_spec(root) is not None:
            problems.append(f"source module {root} can still be imported")
    return problems


def check(spec: dict) -> dict:
    roots_by_dist: dict[str, list[str]] = {}
    problems: list[str] = []
    for distribution in spec.get("target_distributions", []):
        problems += _target_problems(distribution, roots_by_dist)
    problems += _source_problems(spec.get("source_distributions", []), spec.get("source_import_roots", []))
    return {"target_roots": roots_by_dist, "problems": problems}


if __name__ == "__main__":
    print(json.dumps(check(json.loads(sys.argv[1]))))
