"""Reading the TimeMachine-bench task file.

The upstream baseline scripts all take the same ``-i <tasks.jsonl>``, so this is
the one place that knows the task record's shape.
"""

import json
from pathlib import Path

# The submodule's copy is the source of truth for baseline runs; it is
# byte-identical to evaluation/data/timemachine-bench-verified.jsonl.
DEFAULT_TASKS = Path(
    "benchmark/timemachine-bench/benchmark/data/v1/timemachine-bench-verified.jsonl"
)

DIFFICULTIES = ("Easy", "Medium", "Hard")


def load_tasks(path: Path) -> dict[str, dict]:
    """Map repo_name to its task record, preserving file order."""
    tasks = {}
    for line in path.read_text().splitlines():
        if line.strip():
            task = json.loads(line)
            tasks[task["repo_name"]] = task
    return tasks


def escaped_name(repo_name: str) -> str:
    """The on-disk form upstream uses for per-repo artifacts."""
    return repo_name.replace("/", "__")


def parse_test_files(task: dict) -> set[str]:
    """Repo-relative paths the benchmark declares as test files.

    Upstream ``get_patch.sh`` drops exactly these before diffing, so they must
    stay out of the precision denominator on both sides of the comparison.
    """
    return {part.strip() for part in (task.get("test_files") or "").split(",") if part.strip()}


def test_files_by_repo(tasks: dict[str, dict]) -> dict[str, set[str]]:
    return {repo: parse_test_files(task) for repo, task in tasks.items()}
