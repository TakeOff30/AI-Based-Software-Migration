"""Stratify a single-agent baseline run by task difficulty.

Upstream ``calc_metrics.py`` writes only an overall ``{"pass@1", "prec@1"}``, but
it prints one JSON object per repo to stdout. Capture that::

    uv run python src/evaluation/calc_metrics.py -i $TASKS -e $EXP | tee $EXP/per_repo.jsonl

and this module joins it against the task file to produce the Easy / Medium /
Hard breakdown the multi-agent results are reported in. Upstream stays the
source of truth for the numbers; this only regroups them.

Several experiment directories may be passed, so a campaign that was resumed
into fresh directories still scores as one run.
"""

import argparse
import json
from pathlib import Path

from baseline.tasks import DEFAULT_TASKS, DIFFICULTIES, escaped_name, load_tasks
from evaluation.metrics import prec_for

PER_REPO_FILENAME = "per_repo.jsonl"


def load_per_repo(experiment_dirs: list[Path]) -> dict[str, dict]:
    """Read the per-repo JSON lines captured from calc_metrics.py stdout.

    Later directories win, so a re-run of a repo supersedes its earlier attempt.
    """
    records: dict[str, dict] = {}
    for experiment_dir in experiment_dirs:
        per_repo = experiment_dir / PER_REPO_FILENAME
        if not per_repo.exists():
            continue
        for line in per_repo.read_text().splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            if "repo_name" in payload:
                records[payload["repo_name"]] = _normalize(payload)
    return records


def _normalize(payload: dict) -> dict:
    return {
        "passed": bool(payload.get("is_test_success")),
        "prec": float(payload.get("prec") or 0.0),
        "num_llm_calls": payload.get("num_llm_calls"),
        "total_input_tokens": payload.get("total_input_tokens"),
        "total_output_tokens": payload.get("total_output_tokens"),
    }


def score_from_artifacts(experiment_dirs: list[Path], tasks: dict[str, dict]) -> dict[str, dict]:
    """Recompute pass/prec straight from the experiment artifacts.

    Fallback for when ``calc_metrics.py`` aborts: it opens the log and patch of
    every repo unguarded, so one repo whose docker build failed takes the whole
    scoring run down with a FileNotFoundError. Test files need no filtering here
    because ``get_patch.sh`` already excluded them from the model patch.
    """
    records: dict[str, dict] = {}
    for experiment_dir in experiment_dirs:
        for repo_name in tasks:
            escaped = escaped_name(repo_name)
            gold_path = experiment_dir / "asset" / "gold_patch" / f"{escaped}.patch"
            model_path = experiment_dir / "diff_patch" / "main" / f"{escaped}.patch"
            if not gold_path.exists() or not model_path.exists():
                continue
            records[repo_name] = {
                "passed": (experiment_dir / "flag" / f"success_{escaped}.txt").exists(),
                "prec": prec_for(gold_path.read_text(), model_path.read_text()),
                "num_llm_calls": None,
                "total_input_tokens": None,
                "total_output_tokens": None,
            }
    return records


def summarize(records: dict[str, dict], tasks: dict[str, dict]) -> dict:
    """Aggregate per-repo records over every task, overall and per difficulty.

    Denominators are task counts, matching upstream's ``total_repos``: a task
    with no record scores zero and is also counted under ``missing`` so the
    number stays interpretable.
    """
    groups: dict[str, list[str]] = {"overall": list(tasks)}
    for difficulty in DIFFICULTIES:
        groups[difficulty] = [r for r, t in tasks.items() if t.get("difficulty") == difficulty]

    summary = {"groups": {}, "totals": _totals(records)}
    for name, repos in groups.items():
        summary["groups"][name] = _aggregate(records, repos)
    return summary


def _aggregate(records: dict[str, dict], repos: list[str]) -> dict:
    total = len(repos)
    present = [records[r] for r in repos if r in records]
    if total == 0:
        return {"tasks": 0, "missing": 0, "pass_at_1": 0.0, "prec_at_1": 0.0}
    return {
        "tasks": total,
        "missing": total - len(present),
        "pass_at_1": round(sum(1 for r in present if r["passed"]) / total, 4),
        "prec_at_1": round(sum(r["prec"] for r in present) / total, 4),
    }


def _totals(records: dict[str, dict]) -> dict:
    def total(key: str) -> int:
        return sum(r[key] for r in records.values() if r.get(key))

    return {
        "llm_calls": total("num_llm_calls"),
        "input_tokens": total("total_input_tokens"),
        "output_tokens": total("total_output_tokens"),
    }


def format_table(summary: dict, label: str) -> str:
    header = f"{label:22} {'tasks':>6} {'missing':>8} {'pass@1':>8} {'prec@1':>8}"
    rows = [header, "-" * len(header)]
    for name in ("overall", *DIFFICULTIES):
        group = summary["groups"][name]
        rows.append(
            f"{name:22} {group['tasks']:>6} {group['missing']:>8} "
            f"{group['pass_at_1'] * 100:>7.1f}% {group['prec_at_1'] * 100:>7.1f}%"
        )
    totals = summary["totals"]
    rows.append("")
    rows.append(
        f"llm calls {totals['llm_calls']}  "
        f"input tokens {totals['input_tokens']}  output tokens {totals['output_tokens']}"
    )
    return "\n".join(rows)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("-i", "--tasks", type=Path, default=DEFAULT_TASKS,
                        help="Task JSONL the run was scored against.")
    parser.add_argument("-e", "--experiment-dir", type=Path, action="append", required=True,
                        help="Experiment directory. Repeat to merge a resumed campaign.")
    parser.add_argument("--label", default="baseline", help="Name for the table header.")
    parser.add_argument("--from-artifacts", action="store_true",
                        help="Recompute from flag/ and diff_patch/ instead of per_repo.jsonl.")
    parser.add_argument("--json", type=Path, default=None, help="Also write the summary here.")
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    tasks = load_tasks(args.tasks)
    records = (
        score_from_artifacts(args.experiment_dir, tasks)
        if args.from_artifacts
        else load_per_repo(args.experiment_dir)
    )
    summary = summarize(records, tasks)

    print(format_table(summary, args.label))
    if args.json:
        args.json.write_text(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
