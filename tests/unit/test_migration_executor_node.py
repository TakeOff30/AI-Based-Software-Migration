from pathlib import Path

from graph.migration_executor_node import execute_migration_node
from models import FilePatch, MigrationPlan, MigrationSpec, SBOMDiff
from models.pipeline_state import PipelineState
from tools.diff_tools import compute_diff


def _build_state(
    source_root: Path,
    target_root: Path,
    plan: MigrationPlan,
) -> PipelineState:
    spec = MigrationSpec(
        migration_type="version",
        sbom_diff=SBOMDiff(),
        source_repo_path=source_root,
        target_repo_path=target_root,
        test_command="echo test",
        python_version="3.12",
    )
    return PipelineState(migration_spec=spec, migration_plan=plan)


def test_executor_applies_unified_diff(tmp_path: Path):
    source_root = tmp_path / "source"
    target_root = tmp_path / "target"
    source_root.mkdir()
    target_root.mkdir()

    target_file = target_root / "pkg" / "mod.py"
    target_file.parent.mkdir(parents=True)
    original = "old = 1\n"
    modified = "new = 2\n"
    target_file.write_text(original, encoding="utf-8")

    diff = compute_diff(original, modified, str(target_file))
    plan = MigrationPlan(
        patches=[
            FilePatch(
                file_path=str(target_file),
                unified_diff=diff["unified_diff"],
                occurrences_addressed=["old = 1"],
                rationale="replace assignment",
            )
        ],
        iteration=1,
    )
    state = _build_state(source_root, target_root, plan)

    out = execute_migration_node(state)
    report = out["execution_report"]

    assert target_file.read_text(encoding="utf-8") == modified
    assert report.all_applied is True
    assert report.results[0].status == "applied"


def test_executor_fails_on_empty_unified_diff(tmp_path: Path):
    source_root = tmp_path / "source"
    target_root = tmp_path / "target"
    source_root.mkdir()
    target_root.mkdir()

    target_file = target_root / "pkg" / "mod.py"
    target_file.parent.mkdir(parents=True)
    target_file.write_text("x = 1\n", encoding="utf-8")

    plan = MigrationPlan(
        patches=[
            FilePatch(
                file_path=str(target_file),
                unified_diff="",
                occurrences_addressed=[],
                rationale="noop",
            )
        ],
        iteration=1,
    )
    state = _build_state(source_root, target_root, plan)

    out = execute_migration_node(state)
    report = out["execution_report"]

    assert report.all_applied is False
    assert report.results[0].status == "failed"
    assert "empty unified_diff" in (report.results[0].error or "")


def test_executor_remaps_benchmark_style_target_paths(tmp_path: Path):
    source_root = tmp_path / "workspace" / "repos" / "source" / "demo_repo"
    target_root = tmp_path / "workspace" / "repos" / "target" / "demo_repo"
    source_root.mkdir(parents=True)
    target_root.mkdir(parents=True)

    target_file = target_root / "pkg" / "mod.py"
    target_file.parent.mkdir(parents=True)
    original = "old = 1\n"
    modified = "new = 2\n"
    target_file.write_text(original, encoding="utf-8")
    diff = compute_diff(original, modified, str(target_file))

    plan = MigrationPlan(
        patches=[
            FilePatch(
                file_path="/workspace/repos/target/demo_repo/pkg/mod.py",
                unified_diff=diff["unified_diff"],
                occurrences_addressed=["old = 1"],
                rationale="replace assignment",
            )
        ],
        iteration=1,
    )
    state = _build_state(source_root, target_root, plan)

    out = execute_migration_node(state)
    report = out["execution_report"]

    assert target_file.read_text(encoding="utf-8") == modified
    assert report.all_applied is True
    assert report.results[0].status == "applied"
    assert report.results[0].file_path == str(target_file.resolve())


def test_executor_remaps_relative_benchmark_style_target_paths(tmp_path: Path):
    """Patch path without leading '/' should still be remapped correctly."""
    source_root = tmp_path / "workspace" / "repos" / "source" / "demo_repo"
    target_root = tmp_path / "workspace" / "repos" / "target" / "demo_repo"
    source_root.mkdir(parents=True)
    target_root.mkdir(parents=True)

    target_file = target_root / "pkg" / "mod.py"
    target_file.parent.mkdir(parents=True)
    original = "old = 1\n"
    modified = "new = 2\n"
    target_file.write_text(original, encoding="utf-8")
    diff = compute_diff(original, modified, str(target_file))

    plan = MigrationPlan(
        patches=[
            FilePatch(
                file_path="workspace/repos/target/demo_repo/pkg/mod.py",
                unified_diff=diff["unified_diff"],
                occurrences_addressed=["old = 1"],
                rationale="replace assignment",
            )
        ],
        iteration=1,
    )
    state = _build_state(source_root, target_root, plan)

    out = execute_migration_node(state)
    report = out["execution_report"]

    assert target_file.read_text(encoding="utf-8") == modified
    assert report.all_applied is True
    assert report.results[0].status == "applied"
    assert report.results[0].file_path == str(target_file.resolve())


def test_executor_skips_java_test_tree_for_maven_specs(tmp_path: Path):
    source_root = tmp_path / "source"
    target_root = tmp_path / "target"
    source_root.mkdir()
    target_root.mkdir()
    helper = target_root / "src" / "test" / "java" / "Helper.java"
    helper.parent.mkdir(parents=True)
    helper.write_text("class Helper {}\n", encoding="utf-8")
    diff = compute_diff("class Helper {}\n", "class Helper2 {}\n", str(helper))
    plan = MigrationPlan(
        patches=[FilePatch(file_path=str(helper), unified_diff=diff["unified_diff"],
                           occurrences_addressed=[], rationale="r")],
        iteration=1,
    )
    spec = MigrationSpec(
        migration_type="version", ecosystem="maven", sbom_diff=SBOMDiff(),
        source_repo_path=source_root, target_repo_path=target_root,
        test_command="mvn verify", python_version="-",
    )

    report = execute_migration_node(PipelineState(migration_spec=spec, migration_plan=plan))["execution_report"]

    assert report.results[0].status == "skipped"
    assert helper.read_text(encoding="utf-8") == "class Helper {}\n"
