from pathlib import Path

import pytest

from evaluation.case_study.subject import (
    Subject,
    SubjectMeasurement,
    TierThresholds,
    assign_tier,
)

SUBJECT_TOML = """
id = "cs1"
repo_url = "https://example.invalid/acme/app"
base_commit = "abc123"
ecosystem = "maven"

[migration]
migration_type = "version"
migration_kind = "version_minimal"
outgoing = ["javax.servlet"]
sbom_source = "sboms/source.json"
sbom_target = "sboms/target.json"

[context]
stars = 2
archived = true

[build]
dockerfile = "docker/Dockerfile"
test_command = "mvn -q -o verify"
"""


def test_load_resolves_relative_paths_against_the_subject_file(tmp_path: Path) -> None:
    path = tmp_path / "cs1.toml"
    path.write_text(SUBJECT_TOML, encoding="utf-8")

    subject = Subject.load(path)

    assert subject.id == "cs1"
    assert subject.migration.sbom_source == (tmp_path / "sboms" / "source.json").resolve()
    assert subject.build.dockerfile == (tmp_path / "docker" / "Dockerfile").resolve()
    assert subject.build.test_timeout_s == 900
    assert subject.context.archived is True


def test_substitution_requires_both_library_names(tmp_path: Path) -> None:
    text = SUBJECT_TOML.replace('migration_type = "version"', 'migration_type = "substitution"').replace(
        'migration_kind = "version_minimal"', 'migration_kind = "substitution"'
    )
    path = tmp_path / "cs.toml"
    path.write_text(text, encoding="utf-8")

    with pytest.raises(ValueError, match="source_libraries and target_libraries"):
        Subject.load(path)


def _measurement(files: int, r: int) -> SubjectMeasurement:
    return SubjectMeasurement(subject_id="s", files_total=files, r_size=r, files_in_r=1, api_breadth=1)


@pytest.mark.parametrize(
    "files, r, tier",
    [
        (30, 5, "easy"),
        (70, 40, "easy"),
        (71, 5, "medium"),
        (30, 41, "medium"),
        (700, 200, "medium"),
        (30, 201, "hard"),
        (701, 5, "hard"),
    ],
)
def test_tier_is_the_higher_of_files_and_call_sites(files: int, r: int, tier: str) -> None:
    assert assign_tier(_measurement(files, r), TierThresholds()) == tier


def test_measurement_round_trips_through_json(tmp_path: Path) -> None:
    m = _measurement(12, 3)
    m.write(tmp_path / "m.json")
    assert SubjectMeasurement.read(tmp_path / "m.json") == m


def _with_scope(tmp_path: Path, scope: str) -> Subject:
    path = tmp_path / "cs.toml"
    path.write_text(SUBJECT_TOML.replace('outgoing = ["javax.servlet"]', f'outgoing = ["javax.servlet"]\nscope = {scope}'), encoding="utf-8")
    return Subject.load(path)


def test_scope_limits_r_to_the_named_directories(tmp_path: Path) -> None:
    migration = _with_scope(tmp_path, '["acme", "src/app/server/"]').migration

    assert migration.in_scope("acme/acme/client.py")
    assert migration.in_scope("src/app/server/routers/a.py")
    assert not migration.in_scope("acme-plugins/x.py")
    assert not migration.in_scope("src/app/deployers/server/app.py")


def test_empty_scope_is_the_whole_repository(tmp_path: Path) -> None:
    path = tmp_path / "cs.toml"
    path.write_text(SUBJECT_TOML, encoding="utf-8")

    assert Subject.load(path).migration.in_scope("anything/at/all.java")


@pytest.mark.parametrize("bad", ['["/abs/path"]', '["../outside"]', '["a/../b"]'])
def test_scope_must_stay_inside_the_repository(tmp_path: Path, bad: str) -> None:
    with pytest.raises(ValueError, match="scope"):
        _with_scope(tmp_path, bad)


def test_a_changed_usage_query_changes_the_measurement_key(tmp_path: Path, monkeypatch) -> None:
    """R_pre is cached by this key; the Java query gained annotations without a re-measure."""
    from candidate_retrieval.ecosystems import MavenEcosystem

    subject = _with_scope(tmp_path, "[]")
    before = subject.measurement_key()
    monkeypatch.setattr(MavenEcosystem, "codeql_query", lambda self, prefixes: "select 1")

    assert subject.measurement_key() != before
