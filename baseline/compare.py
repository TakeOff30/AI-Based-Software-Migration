"""Compare the single-agent baseline against the multi-agent harness.

Both arms are scored over the same task file with the same definitions: pass@1
is a test container exiting 0, prec@1 is the overlap of edited source lines with
the gold patch, and both denominators are the task count. Pass the two sides in
as ``LABEL=PATH`` so the same model lines up across arms::

    uv run python -m baseline.compare -i $TASKS \\
        --baseline "Gemini 3.1 Pro=baseline/runs/gemini-pro/attempt1" \\
        --mas "Gemini 3.1 Pro=evaluation/results/run_20260911_101500_gemini-3.1-pro.jsonl"
"""

import argparse
import json
from collections import defaultdict
from pathlib import Path

from baseline.report import load_per_repo, summarize
from baseline.tasks import DEFAULT_TASKS, DIFFICULTIES, load_tasks, test_files_by_repo
from evaluation.metrics import prec_for, result_passed
from evaluation.results_jsonl import load_valid_result_dicts


def mas_records(results_paths: list[Path], tasks: dict[str, dict]) -> dict[str, dict]:
    """Per-repo pass/prec from multi-agent result JSONL files.

    Where a repo appears more than once the last record wins, matching how the
    baseline side merges a resumed campaign.
    """
    exclusions = test_files_by_repo(tasks)
    records: dict[str, dict] = {}
    for path in results_paths:
        for result in load_valid_result_dicts(path):
            repo_name = result.get("repo_name")
            if repo_name is None:
                continue
            gold_patch = result.get("gold_patch") or tasks.get(repo_name, {}).get("gold_patch", "")
            agent_diff = result.get("agent_diff") or ""
            records[repo_name] = {
                "passed": result_passed(result),
                "prec": (
                    prec_for(gold_patch, agent_diff, exclusions.get(repo_name, frozenset()))
                    if gold_patch and agent_diff
                    else 0.0
                ),
                "num_llm_calls": None,
                "total_input_tokens": None,
                "total_output_tokens": None,
            }
    return records


def _parse_labelled(values: list[str] | None) -> dict[str, list[Path]]:
    """Turn repeated ``LABEL=PATH`` options into {label: [path, ...]}."""
    grouped: dict[str, list[Path]] = defaultdict(list)
    for value in values or []:
        label, separator, path = value.partition("=")
        if not separator:
            raise SystemExit(f"expected LABEL=PATH, got {value!r}")
        grouped[label.strip()].append(Path(path.strip()))
    return dict(grouped)


def build_comparison(
    baseline_dirs: dict[str, list[Path]],
    mas_files: dict[str, list[Path]],
    tasks: dict[str, dict],
) -> dict:
    comparison = {}
    for label in list(baseline_dirs) + [m for m in mas_files if m not in baseline_dirs]:
        entry = {}
        if label in baseline_dirs:
            entry["baseline"] = summarize(load_per_repo(baseline_dirs[label]), tasks)
        if label in mas_files:
            entry["mas"] = summarize(mas_records(mas_files[label], tasks), tasks)
        comparison[label] = entry
    return comparison


def format_table(comparison: dict, metric: str) -> str:
    columns = ("overall", *DIFFICULTIES)
    header = f"{'model':24} {'arm':10}" + "".join(f"{c:>10}" for c in columns)
    rows = [f"{metric} (%)", header, "-" * len(header)]

    for label, entry in comparison.items():
        for arm in ("mas", "baseline"):
            if arm not in entry:
                continue
            cells = "".join(
                _cell(entry[arm]["groups"][c], f"{entry[arm]['groups'][c][metric] * 100:.1f}")
                for c in columns
            )
            rows.append(f"{label:24} {arm:10}{cells}")
        if "mas" in entry and "baseline" in entry:
            cells = "".join(
                _cell(entry["mas"]["groups"][c], f"{_delta(entry, c, metric):+.1f}")
                for c in columns
            )
            rows.append(f"{'':24} {'delta':10}{cells}")
        rows.append("")
    return "\n".join(rows)


def _cell(group: dict, value: str) -> str:
    """A stratum with no tasks shows a dash, so it is not read as a total failure."""
    return f"{value if group['tasks'] else '-':>9} "


def _delta(entry: dict, group: str, metric: str) -> float:
    return (entry["mas"]["groups"][group][metric] - entry["baseline"]["groups"][group][metric]) * 100


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("-i", "--tasks", type=Path, default=DEFAULT_TASKS)
    parser.add_argument("--baseline", action="append", metavar="LABEL=EXPERIMENT_DIR",
                        help="Baseline experiment dir. Repeat a label to merge dirs.")
    parser.add_argument("--mas", action="append", metavar="LABEL=RESULTS_JSONL",
                        help="Multi-agent results file. Repeat a label to merge files.")
    parser.add_argument("--json", type=Path, default=None, help="Also write the comparison here.")
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    tasks = load_tasks(args.tasks)
    comparison = build_comparison(
        _parse_labelled(args.baseline), _parse_labelled(args.mas), tasks
    )

    print(format_table(comparison, "pass_at_1"))
    print(format_table(comparison, "prec_at_1"))
    if args.json:
        args.json.write_text(json.dumps(comparison, indent=2))


if __name__ == "__main__":
    main()
