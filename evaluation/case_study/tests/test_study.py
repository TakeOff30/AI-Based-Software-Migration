import json
from pathlib import Path

import pytest

from evaluation.case_study.study import (
    Journal,
    StudyConfig,
    StudyConfigMismatch,
    dirty_diff,
    freeze_or_verify,
    save_dirty_diff,
    subject_digest,
)
from evaluation.case_study.subject import Subject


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


def _subject_files(tmp_path: Path) -> Path:
    folder = tmp_path / "subjects"
    (folder / "app" / "oracle").mkdir(parents=True)
    for name in ("sbom_source.json", "sbom_target.json"):
        (folder / "app" / name).write_text('{"components": []}', encoding="utf-8")
    (folder / "app" / "setup.patch").write_text("--- a\n+++ a\n", encoding="utf-8")
    (folder / "app" / "Dockerfile").write_text("FROM python:3.12\n", encoding="utf-8")
    (folder / "app" / "oracle" / "test_oracle.py").write_text("def test_x():\n    assert 1\n", encoding="utf-8")
    path = folder / "app.toml"
    path.write_text('''
id = "app"
repo_url = "https://example.invalid/acme/app"
base_commit = "abc"
ecosystem = "pypi"
[migration]
migration_type = "version"
migration_kind = "version_minimal"
outgoing = ["jwt"]
sbom_source = "app/sbom_source.json"
sbom_target = "app/sbom_target.json"
[build]
dockerfile = "app/Dockerfile"
setup_patches = ["app/setup.patch"]
oracle_dir = "app/oracle"
''', encoding="utf-8")
    return path


@pytest.mark.parametrize("changed", ["app/setup.patch", "app/Dockerfile", "app/sbom_target.json", "app/oracle/test_oracle.py"])
def test_the_subject_digest_covers_every_referenced_file(tmp_path: Path, changed: str) -> None:
    path = _subject_files(tmp_path)
    before = subject_digest(Subject.load(path), path)

    with (path.parent / changed).open("a", encoding="utf-8") as handle:
        handle.write("\n# changed\n")

    assert subject_digest(Subject.load(path), path) != before


def test_snapshot_mode_sampling_and_cli_caps_are_held_fixed(tmp_path: Path) -> None:
    freeze_or_verify(tmp_path, _config())

    with pytest.raises(StudyConfigMismatch) as excinfo:
        freeze_or_verify(tmp_path, _config(snapshot_mode="live", sampling={"gemini-cli": {"temperature": 1.0}},
                                           max_turns=10, cli_timeout_s=60, pipeline_dirty_diff_sha256="abc"))

    message = str(excinfo.value)
    for name in ("snapshot_mode", "sampling", "max_turns", "cli_timeout_s", "pipeline_dirty_diff_sha256"):
        assert f"{name}:" in message


def test_a_dirty_tree_is_saved_with_its_hash(tmp_path: Path) -> None:
    import subprocess

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    for args in (["init", "-q"], ["add", "-A"], ["-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "-m", "i"]):
        subprocess.run(["git", *args], cwd=repo, check=True)
    (repo / "a.py").write_text("x = 2\n", encoding="utf-8")
    (repo / "new.py").write_text("y = 1\n", encoding="utf-8")

    text = dirty_diff(repo)
    digest = save_dirty_diff(tmp_path / "study", text)

    assert "+x = 2" in text and "+y = 1" in text
    assert (tmp_path / "study" / f"pipeline_dirty-{digest[:12]}.diff").read_text(encoding="utf-8") == text
