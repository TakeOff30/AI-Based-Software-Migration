"""Side-by-side report for benchmark runs that differ in one setting (e.g. the retriever).

    uv run python -m evaluation.compare_retrievers \
        --run codeql=evaluation/results/run_<ts>_<model>_codeql.jsonl \
        --run llm=evaluation/results/run_<ts>_<model>_llm.jsonl

Runs are compared on the tasks every run completed, so a longer run does not win
on volume alone; pass ``--all-tasks`` to summarise each file in full instead.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from evaluation.metrics import load_results, summarize_run

_ROWS: tuple[tuple[str, str], ...] = (
    ("tasks", "total"),
    ("passed (docker)", "passed"),
    ("pass@1", "pass_at_1.overall"),
    ("prec@1", "prec_at_1.overall"),
    ("errors", "errors"),
    ("retrieval precision", "retrieval.precision"),
    ("retrieval recall", "retrieval.recall"),
    ("removed rows", "retrieval.removed_rows"),
    ("removed precision", "retrieval.removed_precision"),
    ("removed recall", "retrieval.removed_recall"),
    ("empty manifests", "retrieval.empty_manifests"),
    ("mean occurrences", "mean_occurrences"),
    ("mean iterations", "mean_iterations"),
    ("mean llm calls", "mean_llm_calls"),
    ("mean seconds/task", "mean_duration_seconds"),
)


def common_task_results(runs: dict[str, list[dict]]) -> dict[str, list[dict]]:
    """Restrict every run to the repos present in all of them."""
    shared = set.intersection(*({r["repo_name"] for r in rows} for rows in runs.values()))
    return {
        label: [r for r in rows if r["repo_name"] in shared] for label, rows in runs.items()
    }


def build_comparison(runs: dict[str, list[dict]]) -> dict[str, dict]:
    return {label: summarize_run(rows) for label, rows in runs.items()}


def _lookup(summary: dict, dotted: str):
    value = summary
    for part in dotted.split("."):
        value = value.get(part) if isinstance(value, dict) else None
    return value


def _cell(value) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.3f}".rstrip("0").rstrip(".")
    return str(value)


def render_table(comparison: dict[str, dict]) -> str:
    labels = list(comparison)
    width = max(len(name) for name, _ in _ROWS)
    col = max(8, *(len(label) for label in labels))
    lines = [f"{'metric':<{width}}  " + "  ".join(f"{label:>{col}}" for label in labels)]
    lines.append("-" * len(lines[0]))
    for name, key in _ROWS:
        cells = "  ".join(f"{_cell(_lookup(comparison[label], key)):>{col}}" for label in labels)
        lines.append(f"{name:<{width}}  {cells}")
    return "\n".join(lines)


def _task_cells(row: dict | None) -> str:
    if row is None:
        return f"{'-':>6} {'-':>6} {'-':>4} {'-':>3} {'-':>5} {'-':>3}"
    if row.get("error"):
        verdict = "ERR"
    elif row.get("docker_recheck_passed"):
        verdict = "pass"
    else:
        verdict = "FAIL"
    secs = row.get("duration_seconds")
    removed = sum(1 for o in row.get("occurrences") or [] if o.get("api_status") == "removed")
    return (
        f"{verdict:>6} {_cell(round(secs) if secs is not None else None):>6} "
        f"{_cell(row.get('occurrence_count')):>4} {_cell(row.get('pipeline_iterations')):>3} "
        f"{_cell(row.get('pipeline_llm_calls')):>5} {removed:>3}"
    )


def render_per_task_table(runs: dict[str, list[dict]]) -> str:
    """One line per task; per run: verdict, seconds, occurrences, iterations, LLM calls, removed rows."""
    labels = list(runs)
    by_repo = {label: {r["repo_name"]: r for r in rows} for label, rows in runs.items()}
    repos = sorted({repo for rows in by_repo.values() for repo in rows})
    width = max((len(r) for r in repos), default=4)
    group = 6 + 1 + 6 + 1 + 4 + 1 + 3 + 1 + 5 + 1 + 3
    lines = [f"{'task':<{width}}  " + "  ".join(f"{label:^{group}}" for label in labels)]
    lines.append(
        f"{'':<{width}}  "
        + "  ".join(f"{'result':>6} {'secs':>6} {'occ':>4} {'it':>3} {'calls':>5} {'rem':>3}" for _ in labels)
    )
    for repo in repos:
        cells = "  ".join(_task_cells(by_repo[label].get(repo)) for label in labels)
        lines.append(f"{repo:<{width}}  {cells}")
    return "\n".join(lines)


def _parse_run(arg: str) -> tuple[str, Path]:
    label, sep, path = arg.partition("=")
    if not sep or not label or not path:
        raise argparse.ArgumentTypeError(f"expected LABEL=PATH, got {arg!r}")
    return label, Path(path)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--run", action="append", required=True, type=_parse_run, metavar="LABEL=PATH")
    parser.add_argument("--all-tasks", action="store_true", help="do not restrict to shared tasks")
    parser.add_argument("--per-task", action="store_true", help="also print one line per task")
    args = parser.parse_args(argv)

    runs = {label: load_results(path) for label, path in args.run}
    if not args.all_tasks:
        runs = common_task_results(runs)
    print(render_table(build_comparison(runs)))
    if args.per_task:
        print()
        print(render_per_task_table(runs))


if __name__ == "__main__":
    main()
