from pathlib import Path
from typing import Any

from models import ExecutionReport, PatchResult
from models.pipeline_state import PipelineState
from tools import diff_tools, write_tools


def _is_test_file(path: Path) -> bool:
    return path.name.startswith("test_") or path.name.endswith("_test.py")


def _resolve_patch_path(file_path: str, target_root: Path, source_root: Path) -> Path:
    """
    Normalize patch paths coming from formatter/model output.
    Supports benchmark-style paths like /workspace/repos/target/... (or without
    the leading slash) by remapping them onto the current runtime workspace roots.
    """
    normalized = file_path.replace("\\", "/")
    candidate = Path(file_path).expanduser()

    if not candidate.is_absolute():
        source_prefix_rel = "workspace/repos/source/"
        target_prefix_rel = "workspace/repos/target/"
        if normalized.startswith(target_prefix_rel):
            suffix = normalized[len(target_prefix_rel):]
            return (target_root.parent / suffix).resolve()
        if normalized.startswith(source_prefix_rel):
            suffix = normalized[len(source_prefix_rel):]
            return (source_root.parent / suffix).resolve()
        return (target_root / candidate).resolve()

    resolved_candidate = candidate.resolve()
    try:
        resolved_candidate.relative_to(target_root)
        return resolved_candidate
    except ValueError:
        pass

    try:
        resolved_candidate.relative_to(source_root)
        return resolved_candidate
    except ValueError:
        pass

    source_prefix = "/workspace/repos/source/"
    target_prefix = "/workspace/repos/target/"
    if normalized.startswith(target_prefix):
        suffix = normalized[len(target_prefix):]
        return (target_root.parent / suffix).resolve()
    if normalized.startswith(source_prefix):
        suffix = normalized[len(source_prefix):]
        return (source_root.parent / suffix).resolve()
    return resolved_candidate


def execute_migration_node(state: PipelineState) -> dict[str, Any]:
    """Deterministically apply every patch from `migration_plan`."""
    plan = state.migration_plan
    spec = state.migration_spec
    if plan is None:
        report = ExecutionReport(results=[], iteration=state.retry_count)
        return {"execution_report": report}

    source_repo_path = str(spec.source_repo_path)
    source_root = spec.source_repo_path.resolve()
    target_root = spec.target_repo_path.resolve()

    results: list[PatchResult] = []
    for patch in plan.patches:
        file_path = str(patch.file_path)
        resolved_path = _resolve_patch_path(file_path, target_root, source_root)
        effective_file_path = str(resolved_path)

        try:
            resolved_path.relative_to(source_root)
            results.append(
                PatchResult(
                    file_path=effective_file_path,
                    status="skipped",
                    error="Skipped path inside source repository.",
                )
            )
            continue
        except ValueError:
            pass

        try:
            resolved_path.relative_to(target_root)
        except ValueError:
            results.append(
                PatchResult(
                    file_path=effective_file_path,
                    status="failed",
                    error="Refused to write outside target repository.",
                )
            )
            continue

        if _is_test_file(resolved_path):
            results.append(
                PatchResult(
                    file_path=effective_file_path,
                    status="skipped",
                    error="Skipped test file patch.",
                )
            )
            continue

        write_tools.ensure_directory(str(resolved_path.parent))

        if patch.new_content:
            tool_result = write_tools.write_file(
                effective_file_path, patch.new_content, source_repo_path
            )
            if tool_result.get("status") == "success":
                results.append(
                    PatchResult(
                        file_path=effective_file_path,
                        status="applied",
                        bytes_written=tool_result.get("bytes_written"),
                    )
                )
            else:
                results.append(
                    PatchResult(
                        file_path=effective_file_path,
                        status="failed",
                        error=tool_result.get("message", "Unknown write_file error."),
                    )
                )
            continue

        if patch.unified_diff:
            tool_result = diff_tools.apply_diff(
                effective_file_path, patch.unified_diff, source_repo_path
            )
            if tool_result.get("status") == "success":
                bytes_written = resolved_path.stat().st_size if resolved_path.exists() else None
                results.append(
                    PatchResult(
                        file_path=effective_file_path,
                        status="applied",
                        bytes_written=bytes_written,
                    )
                )
            else:
                results.append(
                    PatchResult(
                        file_path=effective_file_path,
                        status="failed",
                        error=tool_result.get("message", "Unknown apply_diff error."),
                    )
                )
            continue

        results.append(
            PatchResult(
                file_path=effective_file_path,
                status="failed",
                error="Patch has neither new_content nor unified_diff.",
            )
        )

    report = ExecutionReport(results=results, iteration=plan.iteration)
    return {"execution_report": report}
