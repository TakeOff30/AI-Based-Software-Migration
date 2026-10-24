from pathlib import Path

import pytest

from evaluation.case_study.study import (
    StudyConfig,
    StudyConfigMismatch,
    freeze_or_verify,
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


def test_every_changed_held_fixed_field_is_refused_and_named(tmp_path: Path) -> None:
    freeze_or_verify(tmp_path, _config())
    changed = dict(
        model="other", max_retries=3, budget_limits={"llm_calls_limit": 50, "fixer_iterations_limit": 5}, round_maxfail=10,
        agent_limits={"fixer_num_predict": 16384}, environment_profile={"LLM_REASONING": "true"}, llm_reasoning="on",
        snapshot_mode="live", sampling={"gemini-cli": {"temperature": 1.0}}, max_turns=10, cli_timeout_s=60,
        pipeline_dirty_diff_sha256="abc",
    )

    with pytest.raises(StudyConfigMismatch) as excinfo:
        freeze_or_verify(tmp_path, _config(**changed))

    message = str(excinfo.value)
    for name in changed:
        assert f"{name}:" in message


def test_changed_subject_file_is_refused_but_new_subjects_are_added(tmp_path: Path) -> None:
    freeze_or_verify(tmp_path, _config())

    grown = freeze_or_verify(tmp_path, _config(subject_hashes={"cs1": "s1", "cs2": "s2"}))
    assert grown.subject_hashes == {"cs1": "s1", "cs2": "s2"}

    with pytest.raises(StudyConfigMismatch, match="subject cs1"):
        freeze_or_verify(tmp_path, _config(subject_hashes={"cs1": "changed"}))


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


@pytest.mark.parametrize(("changed", "counts"), [
    ("app/setup.patch", True), ("app/Dockerfile", True), ("app/oracle/test_oracle.py", True),
    # SBOMs are derived from the base commit, the setup patches and sbom_command, so they stay out.
    ("app/sbom_target.json", False),
])
def test_the_subject_digest_covers_every_input_file_but_not_the_derived_sboms(tmp_path: Path, changed: str, counts: bool) -> None:
    path = _subject_files(tmp_path)
    before = subject_digest(Subject.load(path), path)

    with (path.parent / changed).open("a", encoding="utf-8") as handle:
        handle.write("\n# changed\n")

    assert (subject_digest(Subject.load(path), path) != before) is counts
