#!/usr/bin/env python3
"""CLI wrapper to run FreshBrew evaluation with the agentic migration pipeline."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

_PIPELINE_ROOT = Path(os.environ.get("PIPELINE_PROJECT_ROOT", Path(__file__).resolve().parents[1]))
if str(_PIPELINE_ROOT) not in sys.path:
    sys.path.insert(0, str(_PIPELINE_ROOT))

from dotenv import load_dotenv

load_dotenv()

from evaluation.freshbrew.constants import FRESHBREW_ROOT, PIPELINE_REPO_ROOT
from evaluation.freshbrew.runner import run_freshbrew_evaluation


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run FreshBrew benchmark using the agentic migration pipeline as the agent."
    )
    parser.add_argument(
        "--jdk",
        "-j",
        type=int,
        required=True,
        help="Target JDK version (must match agent config and freshbrew-maven image tag).",
    )
    parser.add_argument(
        "--dataset",
        "-d",
        type=Path,
        default=FRESHBREW_ROOT / "data" / "migration_datasets" / "tiny_dataset.yaml",
        help="FreshBrew dataset YAML path.",
    )
    parser.add_argument(
        "--agent-config",
        "-a",
        type=Path,
        default=PIPELINE_REPO_ROOT / "evaluation" / "freshbrew" / "config" / "agentic_default_17.yaml",
        help="Agent configuration YAML (must set agent_type: agentic).",
    )
    parser.add_argument("--concurrency", "-c", type=int, default=1)
    parser.add_argument(
        "--timeout-seconds",
        type=int,
        default=int(os.environ.get("FRESHBREW_TIMEOUT_SECONDS", "1800")),
        help="FreshBrew per-job timeout in seconds (default: env FRESHBREW_TIMEOUT_SECONDS or 1800).",
    )
    parser.add_argument(
        "--num-examples",
        "-n",
        type=int,
        default=-1,
        help="Limit number of dataset examples (-1 = all).",
    )
    parser.add_argument(
        "--experiment-root",
        type=Path,
        default=FRESHBREW_ROOT / "data" / "experiments",
        help="Root directory for FreshBrew experiment output.",
    )
    parser.add_argument(
        "--experiment-name",
        type=str,
        default=None,
        help=(
            "Resume into an existing experiment directory under --experiment-root "
            "(e.g. 2026-06-10/20-13-32-intelligent-volhard). Omit to create a new run."
        ),
    )
    args = parser.parse_args()

    if str(FRESHBREW_ROOT) not in sys.path:
        sys.path.insert(0, str(FRESHBREW_ROOT))

    experiment_dir = run_freshbrew_evaluation(
        args.dataset.resolve(),
        args.agent_config.resolve(),
        target_jdk_version=args.jdk,
        concurrency=args.concurrency,
        timeout_seconds=args.timeout_seconds,
        max_examples=args.num_examples,
        experiment_root_dir=args.experiment_root.resolve(),
        experiment_name=args.experiment_name,
        pipeline_repo_root=PIPELINE_REPO_ROOT,
    )
    print(f"Experiment output dir: {experiment_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
