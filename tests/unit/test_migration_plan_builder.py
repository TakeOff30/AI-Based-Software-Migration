"""`MigrationPlan` is assembled from compute_diff outputs verbatim, without a model."""

from pathlib import Path

import pytest

from graph import code_migrator_node as cmn
from graph.migration_plan_builder import MigrationPlanBuilder
from models import CodeOccurrence, FilePatch, MigrationPlan, OccurrenceManifest
from models.migration_validator.test_failure import TestFailure as FailureRow
from models.pipeline_state import PipelineState

from tests.conftest import minimal_migration_spec, retry_validation_report

TARGET = Path("/tmp/t")

# Context lines keep their leading space and the blank context line is a lone
# space: exactly the bytes a model-rewritten diff loses.
DIFF_URLS = (
    "--- a/tmp/t/config/urls.py\n"
    "+++ b/tmp/t/config/urls.py\n"
    "@@ -3,4 +3,4 @@\n"
    ' """\n'
    " \n"
    "-from django.conf.urls import url\n"
    "+from django.urls import re_path\n"
    " from django.conf import settings\n"
)
DIFF_VIEWS = (
    "--- a/tmp/t/app/views.py\n"
    "+++ b/tmp/t/app/views.py\n"
    "@@ -1 +1 @@\n"
    "-old\n"
    "+new\n"
)


def diff_output(
    file_path: str,
    unified_diff: str,
    *,
    status: str = "success",
    has_changes: bool = True,
    added: int = 1,
    removed: int = 1,
) -> dict:
    return {
        "name": "compute_diff",
        "content": {
            "status": status,
            "file_path": file_path,
            "has_changes": has_changes,
            "unified_diff": unified_diff,
            "diff": unified_diff,
            "lines_added": added,
            "lines_removed": removed,
            "error": None,
        },
    }


def occurrence(file_path: str, snippet: str, line: int = 1) -> CodeOccurrence:
    return CodeOccurrence(
        file_path=file_path,
        line_start=line,
        line_end=line,
        snippet=snippet,
        package_name="Django",
        api_call="url",
    )


def manifest(*occurrences: CodeOccurrence) -> OccurrenceManifest:
    return OccurrenceManifest(
        occurrences=list(occurrences), search_summary="s", empty=not occurrences
    )


def test_patches_carry_compute_diff_bytes_verbatim():
    plan = MigrationPlanBuilder().build(
        tool_outputs=[diff_output(str(TARGET / "config/urls.py"), DIFF_URLS)],
        manifest=None,
        previous_plan=None,
        iteration=1,
    )

    assert [p.file_path for p in plan.patches] == [str(TARGET / "config/urls.py")]
    assert plan.patches[0].unified_diff == DIFF_URLS
    assert plan.iteration == 1
    assert plan.patches[0].rationale


def test_last_compute_diff_per_file_wins_and_unchanged_files_are_dropped():
    urls = str(TARGET / "config/urls.py")
    views = str(TARGET / "app/views.py")
    plan = MigrationPlanBuilder().build(
        tool_outputs=[
            diff_output(urls, "--- stale\n+++ stale\n@@ -1 +1 @@\n-a\n+b\n"),
            diff_output(views, DIFF_VIEWS),
            diff_output(urls, DIFF_URLS),
            # The agent re-computed views.py against identical content: no patch.
            diff_output(views, "", has_changes=False, added=0, removed=0),
        ],
        manifest=None,
        previous_plan=None,
        iteration=1,
    )

    assert [p.file_path for p in plan.patches] == [urls]
    assert plan.patches[0].unified_diff == DIFF_URLS


def test_failed_outputs_and_test_files_are_excluded():
    plan = MigrationPlanBuilder().build(
        tool_outputs=[
            diff_output(str(TARGET / "app/views.py"), "", status="error"),
            diff_output(str(TARGET / "tests/test_views.py"), DIFF_VIEWS),
            diff_output(str(TARGET / "app/views_test.py"), DIFF_VIEWS),
            diff_output(str(TARGET / "app/test_helpers.py"), DIFF_VIEWS),
        ],
        manifest=None,
        previous_plan=None,
        iteration=1,
    )

    assert plan.patches == []


def test_only_occurrences_on_changed_lines_are_addressed_and_mappings_carry_over():
    # DIFF_URLS removes source line 5 of urls.py. The import on that line is
    # addressed; the `url(...)` call on line 35 the diff never touched is not,
    # even though it sits in the same file.
    urls = str(TARGET / "config/urls.py")
    previous = MigrationPlan(
        patches=[],
        iteration=1,
        api_mappings={"django.conf.urls.url": "django.urls.re_path"},
    )
    plan = MigrationPlanBuilder().build(
        tool_outputs=[diff_output(urls, DIFF_URLS)],
        manifest=manifest(
            occurrence(urls, "from django.conf.urls import url", line=5),
            occurrence(urls, "url(r'^swagger/$', ...)", line=35),
            occurrence(urls, "from django.conf.urls import url", line=5),
            occurrence(str(TARGET / "app/views.py"), "unrelated"),
        ),
        previous_plan=previous,
        iteration=2,
    )

    assert plan.patches[0].occurrences_addressed == ["from django.conf.urls import url"]
    assert plan.api_mappings == previous.api_mappings
    assert plan.total_occurrences_addressed == 1


@pytest.mark.parametrize(("vr_iter", "expect"), [(None, 1), (2, 4)])
def test_formatter_node_sets_iteration_from_validation_report(
    vr_iter: int | None, expect: int
) -> None:
    vr = None
    if vr_iter is not None:
        vr = retry_validation_report(
            failures=[
                FailureRow(
                    error_type="E",
                    error_message="m",
                    traceback="",
                    suggested_fix=None,
                    files_to_inspect=[],
                )
            ],
            iteration=vr_iter,
            raw_output="raw",
        )

    state = PipelineState(
        migration_spec=minimal_migration_spec(
            source_repo_path=Path("/tmp/s"), target_repo_path=TARGET
        ),
        migrator_findings={
            "essential_tool_outputs": [diff_output(str(TARGET / "x.py"), DIFF_VIEWS)]
        },
        validation_report=vr,
    )
    plan = cmn.migration_plan_formatter_node(state)["migration_plan"]

    assert isinstance(plan.patches[0], FilePatch)
    assert plan.patches[0].unified_diff == DIFF_VIEWS
    assert plan.iteration == expect
