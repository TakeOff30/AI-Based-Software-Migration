"""The migrator's first-run prompt carries the baseline failures it must fix."""

from pathlib import Path

from graph import code_migrator_node as cmn
from models import CodeOccurrence, OccurrenceManifest
from models.migration_validator.test_failure import TestFailure as FailureRow
from models.pipeline_state import PipelineState

from tests.conftest import minimal_migration_spec, retry_validation_report

BASELINE_OUTPUT = (
    "collected 1 item / 1 error\n"
    "pyxl2json/pyxl2json.py:57: in <module>\n"
    "    def _read_head(ws:openpyxl.worksheet.Worksheet, data_range):\n"
    "E   AttributeError: module 'openpyxl.worksheet' has no attribute 'Worksheet'\n"
)


def _state(validation_report=None, baseline=BASELINE_OUTPUT) -> PipelineState:
    return PipelineState(
        migration_spec=minimal_migration_spec(
            source_repo_path=Path("/tmp/s"), target_repo_path=Path("/tmp/t")
        ),
        baseline_test_report={"status": "success", "passed": False, "raw_output": baseline},
        validation_report=validation_report,
    )


def test_first_run_prompt_includes_the_baseline_failure_output():
    message = cmn._build_user_message(_state())

    assert "Baseline test run" in message
    assert "module 'openpyxl.worksheet' has no attribute 'Worksheet'" in message


def test_retry_prompt_relies_on_the_validation_report_instead():
    report = retry_validation_report(
        failures=[FailureRow(error_type="E", error_message="m", traceback="",
                             suggested_fix=None, files_to_inspect=[])],
        iteration=1,
        raw_output="raw",
    )
    message = cmn._build_user_message(_state(validation_report=report))

    assert "Baseline test run" not in message
    assert "Previous ValidationReport" in message


def test_baseline_excerpt_keeps_head_and_tail_of_long_output():
    raw = "HEAD\n" + ("x" * 100 + "\n") * 500 + "TAIL\n"
    excerpt = cmn._baseline_excerpt(raw, head_chars=200, tail_chars=200)

    assert excerpt.startswith("HEAD")
    assert excerpt.rstrip().endswith("TAIL")
    assert "truncated" in excerpt
    assert len(excerpt) < 600


def _manifest_state(**kwargs) -> PipelineState:
    state = _state(**kwargs)
    state.occurrence_manifest = OccurrenceManifest(
        occurrences=[
            CodeOccurrence(
                file_path="/tmp/t/pyxl2json/pyxl2json.py",
                line_start=57,
                line_end=57,
                snippet="def _read_head(ws:openpyxl.worksheet.Worksheet, data_range):",
                package_name="openpyxl",
                api_call="Worksheet",
            )
        ],
        search_summary="CodeQL scan.",
        empty=False,
    )
    return state


def test_first_run_message_renders_the_manifest_by_file_and_marks_members_the_baseline_names(
    monkeypatch,
):
    monkeypatch.delenv(cmn.BASELINE_IN_PROMPT_ENV, raising=False)
    message = cmn._build_user_message(_manifest_state())

    assert "## pyxl2json/pyxl2json.py  (/tmp/t/pyxl2json/pyxl2json.py)" in message
    assert "unknown*  openpyxl.Worksheet  L57" in message
    assert '"occurrences": [' not in message


def test_baseline_ablation_switch_drops_the_baseline_section_and_the_markers(monkeypatch):
    monkeypatch.setenv(cmn.BASELINE_IN_PROMPT_ENV, "0")

    assert cmn.baseline_in_prompt_enabled() is False
    message = cmn._build_user_message(_manifest_state())

    assert "Baseline test run" not in message
    assert "unknown*" not in message
    assert "unknown   openpyxl.Worksheet  L57" in message


def test_legacy_prompt_set_keeps_the_json_manifest(monkeypatch):
    monkeypatch.setenv("PROMPT_SET", "legacy")
    message = cmn._build_user_message(_manifest_state())

    assert '"occurrences": [' in message
    assert "## pyxl2json" not in message
