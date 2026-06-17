"""CLI entry invoked by FreshBrew ``PipelineAgent`` (runs in the pipeline uv env)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from evaluation.freshbrew_adapter import build_migration_spec  # noqa: E402
from main import run_pipeline  # noqa: E402
from models import MigrationOutcome  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Run agentic migration pipeline on a FreshBrew task repo.")
    parser.add_argument("--repo-path", type=Path, required=True, help="FreshBrew workspace directory (cloned repo).")
    parser.add_argument("--target-jdk", type=int, required=True, help="Target JDK version for migration.")
    parser.add_argument(
        "--source-jdk",
        type=int,
        default=None,
        help="Assumed source JDK for synthetic SBOMDiff (default: 8).",
    )
    args = parser.parse_args()

    spec = build_migration_spec(
        args.repo_path,
        args.target_jdk,
        source_jdk=args.source_jdk if args.source_jdk is not None else "8",
    )
    outcome = run_pipeline(spec)
    payload = outcome.model_dump(mode="json") if isinstance(outcome, MigrationOutcome) else {"status": None}
    print(json.dumps(payload))
    # Exit 0 when the pipeline finished and returned an outcome (success or abort).
    # Non-zero is reserved for crashes before an outcome is produced.
    return 0 if isinstance(outcome, MigrationOutcome) else 1


if __name__ == "__main__":
    sys.exit(main())
