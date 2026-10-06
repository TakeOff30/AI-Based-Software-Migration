import json
from pathlib import Path

import pytest

from evaluation.case_study.study import (
    Journal,
    StudyConfig,
    StudyConfigMismatch,
    freeze_or_verify,
)


def _config(**overrides) -> StudyConfig:
    base = dict(
        study_id="s1",
        pipeline_git_sha="deadbeef",
        pipeline_dirty=False,
        model="m",
        provider="openai",
        temperatures={"migrate_code": 0.1, "validate_migration": 0.0},
        max_retries=5,
        code_retrieval_limits={"max_occurrences": 80},
        snapshot_id="2026-09-18",
        prompt_hashes={"code_migrator.md": "h1"},
        subject_hashes={"cs1": "s1"},
    )
    base.update(overrides)
    return StudyConfig(**base)


def test_first_run_freezes_and_identical_run_passes(tmp_path: Path) -> None:
    frozen = freeze_or_verify(tmp_path, _config())
    again = freeze_or_verify(tmp_path, _config(started_at="later", served_model="m-2026"))
    assert again.study_id == frozen.study_id
    assert (tmp_path / "study.json").exists()


def test_changed_held_fixed_field_is_refused_and_named(tmp_path: Path) -> None:
    freeze_or_verify(tmp_path, _config())

    with pytest.raises(StudyConfigMismatch) as excinfo:
        freeze_or_verify(tmp_path, _config(model="other", max_retries=3))

    message = str(excinfo.value)
    assert "model:" in message and "max_retries:" in message


def test_budget_and_round_early_stop_are_held_fixed(tmp_path: Path) -> None:
    freeze_or_verify(tmp_path, _config())

    with pytest.raises(StudyConfigMismatch) as excinfo:
        freeze_or_verify(tmp_path, _config(budget_limits={"llm_calls_limit": 50, "fixer_iterations_limit": 5}, round_maxfail=10,
                                           agent_limits={"fixer_num_predict": 16384},
                                           environment_profile={"LLM_REASONING": "true"}, llm_reasoning="on"))

    message = str(excinfo.value)
    assert "budget_limits" in message and "round_maxfail" in message and "agent_limits" in message
    assert "environment_profile" in message and "llm_reasoning" in message


def test_changed_subject_file_is_refused_but_new_subjects_are_added(tmp_path: Path) -> None:
    freeze_or_verify(tmp_path, _config())

    grown = freeze_or_verify(tmp_path, _config(subject_hashes={"cs1": "s1", "cs2": "s2"}))
    assert grown.subject_hashes == {"cs1": "s1", "cs2": "s2"}

    with pytest.raises(StudyConfigMismatch, match="subject cs1"):
        freeze_or_verify(tmp_path, _config(subject_hashes={"cs1": "changed"}))


def test_journal_appends_one_json_line_per_event(tmp_path: Path) -> None:
    journal = Journal(tmp_path)
    journal.log("rerun", subject="cs1", rep=2, reason="docker daemon restart")
    journal.log("note", text="pilot done")

    lines = (tmp_path / "journal.jsonl").read_text().splitlines()
    assert [json.loads(l)["event"] for l in lines] == ["rerun", "note"]
    assert json.loads(lines[0])["reason"] == "docker daemon restart"
