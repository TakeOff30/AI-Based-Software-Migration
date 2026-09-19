"""Assemble a `MigrationPlan` from the migrator's `compute_diff` outputs.

The diffs are copied byte-for-byte. A model re-emitting them drops the leading
space of unified-diff context lines, and `patch` then rejects the whole hunk
("malformed patch"); that failure mode is why no model sits in this step.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Mapping

from models import CodeOccurrence, FilePatch, MigrationPlan, OccurrenceManifest
from utils.unified_diff import changed_source_lines

_TEST_DIR_NAMES = frozenset({"test", "testing", "tests"})


def _is_test_file(path: Path) -> bool:
    if set(path.parts) & _TEST_DIR_NAMES:
        return True
    return path.name.startswith("test_") or path.name.endswith("_test.py")


class MigrationPlanBuilder:
    """Turn `compute_diff` tool outputs into validated `FilePatch` rows.

    Each file keeps only its last `compute_diff` call: that is the agent's final
    intent for the file, so an earlier draft is superseded and a final call that
    reports no changes withdraws the file from the plan.
    """

    def build(
        self,
        *,
        tool_outputs: Iterable[Mapping[str, Any]],
        manifest: OccurrenceManifest | None,
        previous_plan: MigrationPlan | None,
        iteration: int,
    ) -> MigrationPlan:
        final_by_file = self._last_output_per_file(tool_outputs)
        occurrences_by_file = manifest.occurrences_by_file if manifest else {}

        patches = [
            FilePatch(
                file_path=file_path,
                unified_diff=content["unified_diff"],
                occurrences_addressed=self._addressed_snippets(
                    occurrences_by_file.get(file_path, []), content["unified_diff"]
                ),
                rationale=self._rationale(file_path, content),
            )
            for file_path, content in final_by_file.items()
            if self._is_applicable(file_path, content)
        ]

        return MigrationPlan(
            patches=patches,
            iteration=iteration,
            api_mappings=dict(previous_plan.api_mappings) if previous_plan else {},
        )

    @staticmethod
    def _last_output_per_file(
        tool_outputs: Iterable[Mapping[str, Any]],
    ) -> dict[str, Mapping[str, Any]]:
        final: dict[str, Mapping[str, Any]] = {}
        for output in tool_outputs:
            if output.get("name") != "compute_diff":
                continue
            content = output.get("content")
            if not isinstance(content, Mapping) or not content.get("file_path"):
                continue
            file_path = str(content["file_path"])
            # Re-insert so dict order follows the agent's final touch per file.
            final.pop(file_path, None)
            final[file_path] = content
        return final

    @staticmethod
    def _is_applicable(file_path: str, content: Mapping[str, Any]) -> bool:
        if content.get("status") != "success" or not content.get("has_changes"):
            return False
        if not content.get("unified_diff"):
            return False
        return not _is_test_file(Path(file_path))

    @staticmethod
    def _addressed_snippets(occurrences: list[CodeOccurrence], unified_diff: str) -> list[str]:
        """Snippets of the manifest rows whose lines the diff actually changes."""
        changed = changed_source_lines(unified_diff)
        addressed: list[str] = []
        for occurrence in occurrences:
            on_changed_line = any(
                occurrence.line_start <= line <= occurrence.line_end for line in changed
            )
            if on_changed_line and occurrence.snippet not in addressed:
                addressed.append(occurrence.snippet)
        return addressed

    @staticmethod
    def _rationale(file_path: str, content: Mapping[str, Any]) -> str:
        return (
            f"compute_diff on {Path(file_path).name}: "
            f"+{content.get('lines_added', 0)}/-{content.get('lines_removed', 0)} lines."
        )
