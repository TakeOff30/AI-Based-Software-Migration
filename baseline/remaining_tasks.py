"""Emit the tasks a baseline campaign has not finished yet.

The upstream scripts have no resume: ``run_solve_loop_openai.sh`` refuses to
start when ``$EXPERIMENT_DIR/log`` is non-empty, and simply moving that
directory aside would re-run finished repos against trees the previous attempt
already modified. The supported way back in is a fresh experiment directory fed
a shorter task file::

    uv run python -m baseline.remaining_tasks -i $TASKS -e $EXP > baseline/runs/remaining.jsonl

Original lines are copied through byte for byte, so the output is a valid task
file for every stage of the pipeline.
"""

import argparse
import json
import sys
from pathlib import Path

from baseline.tasks import DEFAULT_TASKS, escaped_name

# solve_openai.py prints one of these before exiting; a log without either was
# cut short by a crash or a kill, so its repo still needs running.
TERMINAL_MARKERS = ("##### Test Success #####", "##### Test Failed #####")


def is_finished(repo_name: str, experiment_dirs: list[Path]) -> bool:
    for experiment_dir in experiment_dirs:
        log_path = experiment_dir / "log" / f"log_{escaped_name(repo_name)}.txt"
        if log_path.exists() and any(m in log_path.read_text(errors="replace") for m in TERMINAL_MARKERS):
            return True
    return False


def remaining_lines(tasks_path: Path, experiment_dirs: list[Path]) -> list[str]:
    remaining = []
    for line in tasks_path.read_text().splitlines():
        if not line.strip():
            continue
        if not is_finished(json.loads(line)["repo_name"], experiment_dirs):
            remaining.append(line)
    return remaining


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("-i", "--tasks", type=Path, default=DEFAULT_TASKS)
    parser.add_argument("-e", "--experiment-dir", type=Path, action="append", required=True,
                        help="Experiment directory to treat as already run. Repeatable.")
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    lines = remaining_lines(args.tasks, args.experiment_dir)
    print(f"{len(lines)} task(s) remaining", file=sys.stderr)
    for line in lines:
        print(line)


if __name__ == "__main__":
    main()
