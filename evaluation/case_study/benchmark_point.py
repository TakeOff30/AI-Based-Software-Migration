"""Turn one TimeMachine-bench task into a subject file.

The benchmark task is the leftmost point of every cost curve: the distribution
the pipeline was tuned on, traced with the same instrumentation as the subjects.

    python -m evaluation.case_study.benchmark_point --repo owner/name --out evaluation/case_study/subjects
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from evaluation import sbom_adapter, task_loader
from evaluation.timemachine_runner import TASKS_JSONL
from utils.code_retrieval import import_name_for


def _cyclonedx(versions: dict[str, str]) -> dict:
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "components": [
            {"type": "library", "name": name, "version": version, "purl": f"pkg:pypi/{name}@{version}"}
            for name, version in sorted(versions.items())
        ],
    }


def _toml_list(values: list[str]) -> str:
    return "[" + ", ".join(json.dumps(v) for v in values) + "]"


def write_subject(task: dict, out_dir: Path, *, subject_id: str | None = None) -> Path:
    """Write <id>.toml plus its SBOMs, Dockerfile and setup patches; return the toml path."""
    repo = task["repo_name"]
    sid = subject_id or ("bench_" + repo.replace("/", "_").replace(".", "_").replace("-", "_").lower())
    assets = out_dir / sid
    assets.mkdir(parents=True, exist_ok=True)

    diff = sbom_adapter.build_sbom_diff_from_task(task)
    source = {name: change.from_version for name, change in diff.upgraded.items()} | diff.removed
    target = {name: change.to_version for name, change in diff.upgraded.items()} | diff.added
    (assets / "sbom_source.json").write_text(json.dumps(_cyclonedx(source), indent=2), encoding="utf-8")
    (assets / "sbom_target.json").write_text(json.dumps(_cyclonedx(target), indent=2), encoding="utf-8")
    (assets / "Dockerfile").write_text(task["dockerfile"], encoding="utf-8")

    patches: list[str] = []
    for name in ("patch", "test_patch"):
        text = task.get(name) or ""
        if text.strip():
            (assets / f"{name}.diff").write_text(text, encoding="utf-8")
            patches.append(f"{sid}/{name}.diff")

    outgoing = sorted({import_name_for(name) for name in diff.all_changed_packages if name != "python"})
    modules = ", ".join(task.get("related_modules") or []) if isinstance(task.get("related_modules"), list) else str(task.get("related_modules") or "")
    toml = f'''# Generated from TimeMachine-bench task {repo}: the leftmost point of the cost curves.
id = "{sid}"
repo_url = "{task["repo_url"]}"
base_commit = "{task["commit_hash"]}"
ecosystem = "pypi"

[migration]
migration_type = "version"
migration_kind = "version_minimal"
outgoing = {_toml_list(outgoing) if outgoing else '["__interpreter_only__"]'}
sbom_source = "{sid}/sbom_source.json"
sbom_target = "{sid}/sbom_target.json"

[context]
notes = "TimeMachine-bench {task.get("difficulty", "")}; related modules: {modules}"

[build]
dockerfile = "{sid}/Dockerfile"
workdir = "{task_loader_workdir(task)}"
test_command = ""
test_timeout_s = 600
setup_patches = {_toml_list(patches)}
'''
    path = out_dir / f"{sid}.toml"
    path.write_text(toml, encoding="utf-8")
    return path


def task_loader_workdir(task: dict) -> str:
    from evaluation.timemachine_runner import _parse_workdir

    return _parse_workdir(task["dockerfile"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", required=True, help="repo_name of the task, e.g. owner/name")
    parser.add_argument("--tasks", type=Path, default=TASKS_JSONL)
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parent / "subjects")
    parser.add_argument("--id", default=None, help="Subject id (default derived from the repo name)")
    args = parser.parse_args(argv)
    tasks = {t["repo_name"]: t for t in task_loader.load_tasks(args.tasks)}
    if args.repo not in tasks:
        parser.error(f"{args.repo} is not in {args.tasks}")
    path = write_subject(tasks[args.repo], args.out, subject_id=args.id)
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
