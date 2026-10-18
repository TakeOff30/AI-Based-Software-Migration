"""The apply step lets test edits through only under the run's test-edit policy and oracle check."""

from __future__ import annotations

from pathlib import Path

import pytest

import graph.utils as gu
from graph.test_edit_gate import TestEditGate, restore_pytest_section
from models import Blackboard, MigrationSpec, PatchResult, PatchReview, ProposedPatch, ProposedPatchBatch, SBOMDiff
from models.patching import PatchReviewItem
from models.testing import TestRunSnapshot
from tests.conftest import minimal_migration_spec
from tools.diff_tools import compute_diff
from utils.budget_tracker import BudgetLimits, BudgetTracker

ORIGINAL_TEST = (
    "from myapp import app\n\n"
    "def test_create_item():\n"
    "    client = app.test_client()\n"
    "    r = client.post('/items', json={'a': 1})\n"
    "    assert r.get_json() == {'a': 1}\n"
)
HARNESS_EDIT = ORIGINAL_TEST.replace(
    "from myapp import app", "from django.test import Client"
).replace("app.test_client()", "Client()").replace("r.get_json()", "r.json()")
ORACLE_EDIT = HARNESS_EDIT.replace("== {'a': 1}", "== {'a': 2}")


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, Path]:
    source, target = tmp_path / "source", tmp_path / "target"
    for root in (source, target):
        (root / "tests").mkdir(parents=True)
        (root / "app.py").write_text("a = 1\n", encoding="utf-8")
        (root / "tests" / "test_app.py").write_text(ORIGINAL_TEST, encoding="utf-8")
    return source, target


def _patch(path: Path, new_content: str) -> ProposedPatch:
    diff = compute_diff(str(path), original_content=path.read_text(encoding="utf-8"), modified_content=new_content)
    return ProposedPatch(file_path=str(path), unified_diff=diff["unified_diff"], occurrence_ids=[], rationale="t")


def _board(repo: tuple[Path, Path], policy: str, *contents: tuple[str, str], decision: str = "approve") -> Blackboard:
    source, target = repo
    spec = minimal_migration_spec(source_repo_path=source, target_repo_path=target).model_copy(
        update={"test_edit_policy": policy}
    )
    patches = [_patch(target / rel, content) for rel, content in contents]
    return Blackboard(
        spec=spec,
        proposed=ProposedPatchBatch(patches=patches, wave_id=1),
        last_review=PatchReview(
            items=[
                PatchReviewItem(file_path=p.file_path, decision=decision, scope_ok=True, minimal_ok=True,
                                revise_instructions="nit" if decision == "revise" else None)
                for p in patches
            ],
            batch_decision=decision,
            reviewer_summary="ok",
        ),
    )


def _test_file(repo: tuple[Path, Path]) -> str:
    return (repo[1] / "tests" / "test_app.py").read_text(encoding="utf-8")


def test_forbid_refuses_test_patch_and_applies_production_patch(repo):
    board = _board(repo, "forbid", ("app.py", "a = 2\n"), ("tests/test_app.py", HARNESS_EDIT))

    report = gu.apply_proposed_batch(board)

    assert [r.status for r in report.results] == ["applied", "rejected"]
    assert (repo[1] / "app.py").read_text(encoding="utf-8") == "a = 2\n"
    assert _test_file(repo) == ORIGINAL_TEST
    [record] = board.test_edit_log
    assert (record.verdict, record.wave, record.file_path) == ("forbidden", 1, "tests/test_app.py")


def test_harness_only_accepts_harness_edit(repo):
    board = _board(repo, "harness_only", ("tests/test_app.py", HARNESS_EDIT))

    report = gu.apply_proposed_batch(board)

    assert [r.status for r in report.results] == ["applied"]
    assert _test_file(repo) == HARNESS_EDIT
    [record] = board.test_edit_log
    assert record.verdict == "accepted" and record.reasons == []
    assert "Client()" in record.diff


def test_harness_only_reverts_oracle_edit_and_records_reason(repo):
    board = _board(repo, "harness_only", ("app.py", "a = 2\n"), ("tests/test_app.py", ORACLE_EDIT))

    report = gu.apply_proposed_batch(board)

    assert [r.status for r in report.results] == ["applied", "rejected"]
    assert _test_file(repo) == ORIGINAL_TEST
    [record] = board.test_edit_log
    assert record.verdict == "rejected"
    assert record.reasons == ["assert_changed"]
    assert "{'a': 1}" in report.results[1].error


def test_revert_restores_pre_apply_content_not_the_original(repo):
    test_file = repo[1] / "tests" / "test_app.py"
    test_file.write_text(HARNESS_EDIT, encoding="utf-8")
    board = _board(repo, "harness_only", ("tests/test_app.py", ORACLE_EDIT))

    gu.apply_proposed_batch(board)

    assert _test_file(repo) == HARNESS_EDIT


def test_rejection_reaches_fixer_directives_and_tests_still_run(repo, monkeypatch):
    board = _board(repo, "harness_only", ("app.py", "a = 2\n"), ("tests/test_app.py", ORACLE_EDIT))
    ran = []

    def passing_tests(b):
        ran.append(_test_file(repo))
        b.last_test = TestRunSnapshot(status="success", passed=True)
        return b.last_test

    monkeypatch.setattr(gu, "run_migration_tests", passing_tests)

    response = gu.apply_approved_batch_and_run_tests(board)

    assert ran == [ORIGINAL_TEST]
    assert response["tests_ran"] is True
    assert response["apply"]["rejected"] == 1
    assert response["next_action"] == "run_fixer"
    assert response["test_edit_gate"]["rejected"][0]["file_path"].endswith("tests/test_app.py")
    assert "Test-edit gate refused" in board.fixer_directives
    assert "assert_changed" in board.fixer_directives


def test_budget_fallback_cannot_bypass_the_gate(repo, monkeypatch):
    board = _board(repo, "forbid", ("tests/test_app.py", ORACLE_EDIT), decision="revise")
    board.fixer_iterations = 5
    monkeypatch.setattr(gu, "run_migration_tests", lambda b: TestRunSnapshot(status="success", passed=True))

    gu.run_budget_exhaustion_fallback(board, BudgetTracker(board, BudgetLimits(fixer_iterations_limit=5)))

    assert _test_file(repo) == ORIGINAL_TEST
    assert [r.verdict for r in board.test_edit_log] == ["forbidden"]


def test_harness_only_refuses_test_data_files(repo):
    data = repo[1] / "tests" / "expected.json"
    data.write_text('{"a": 1}\n', encoding="utf-8")
    board = _board(repo, "harness_only", ("tests/expected.json", '{"a": 2}\n'))

    report = gu.apply_proposed_batch(board)

    assert [r.status for r in report.results] == ["rejected"]
    assert data.read_text(encoding="utf-8") == '{"a": 1}\n'
    assert [r.verdict for r in board.test_edit_log] == ["forbidden"]


# --- library stand-ins, protected paths and pytest config ------------------------------------------

DATA = Path(__file__).parent / "data" / "dspy_fake_conftest"
PYPROJECT = (
    '[project]\nname = "app"\ndependencies = ["litellm>=1.64"]\n\n'
    '[tool.pytest.ini_options]\naddopts = "-q"\n\n[tool.ruff]\nline-length = 120\n'
)


@pytest.fixture
def subject_repo(tmp_path: Path) -> tuple[Path, Path]:
    source, target = tmp_path / "source", tmp_path / "target"
    for root in (source, target):
        (root / "app").mkdir(parents=True)
        (root / "app" / "__init__.py").write_text("", encoding="utf-8")
        (root / "tests" / "oracle").mkdir(parents=True)
        (root / "tests" / "conftest.py").write_text((DATA / "before.py.txt").read_text(encoding="utf-8"), encoding="utf-8")
        (root / "tests" / "oracle" / "fake_provider.py").write_text("PORT = 0\n", encoding="utf-8")
        (root / "pyproject.toml").write_text(PYPROJECT, encoding="utf-8")
        (root / "pytest.ini").write_text("[pytest]\naddopts = -q\n", encoding="utf-8")
        (root / "conftest.py").write_text("", encoding="utf-8")
    return source, target


def _gate(repo: tuple[Path, Path], policy: str = "harness_only") -> TestEditGate:
    source, target = repo
    spec = MigrationSpec(
        migration_type="substitution", sbom_diff=SBOMDiff(), source_repo_path=source, target_repo_path=target,
        test_command="pytest", python_version="3.12", test_edit_policy=policy, scan_prefixes=["litellm"],
        source_libraries=["litellm"], target_libraries=["any-llm-sdk"], target_import_roots=["any_llm"],
        protected_test_paths=["tests/oracle"],
    )
    return TestEditGate(spec, wave=1)


def _guard(gate: TestEditGate, path: Path, content: str):
    def write():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return PatchResult(file_path=str(path), status="applied")

    return gate.guard(path, "diff", write)


def test_the_fake_library_conftest_from_the_dspy_run_is_reverted(subject_repo):
    conftest = subject_repo[1] / "tests" / "conftest.py"
    gate = _gate(subject_repo)

    result = _guard(gate, conftest, (DATA / "after.py.txt").read_text(encoding="utf-8"))

    assert result.status == "rejected"
    assert conftest.read_text(encoding="utf-8") == (DATA / "before.py.txt").read_text(encoding="utf-8")
    [record] = gate.records
    assert record.verdict == "rejected"
    assert {"sys_modules_write", "module_type_stub", "library_patched_globally"} <= set(record.reasons)


@pytest.mark.parametrize("policy", ["forbid", "harness_only"])
def test_protected_paths_are_refused_under_every_policy(subject_repo, policy):
    helper = subject_repo[1] / "tests" / "oracle" / "fake_provider.py"
    gate = _gate(subject_repo, policy)

    result = _guard(gate, helper, "")

    assert result.status == "rejected" and helper.read_text(encoding="utf-8") == "PORT = 0\n"
    assert [(r.verdict, r.reasons) for r in gate.records] == [("forbidden", ["protected_path"])]


@pytest.mark.parametrize("relative", ["pytest.ini", "conftest.py", "tox.ini"])
def test_pytest_config_files_are_refused(subject_repo, relative):
    path = subject_repo[1] / relative
    before = path.read_text(encoding="utf-8") if path.exists() else None
    gate = _gate(subject_repo)

    result = _guard(gate, path, "[pytest]\naddopts = -p no:litellm\n")

    assert result.status == "rejected"
    assert (path.read_text(encoding="utf-8") if path.exists() else None) == before
    assert [r.reasons for r in gate.records] == [["pytest_config"]]


def test_a_pyproject_edit_that_touches_the_pytest_section_is_reverted(subject_repo):
    pyproject = subject_repo[1] / "pyproject.toml"
    gate = _gate(subject_repo)

    result = _guard(gate, pyproject, PYPROJECT.replace('addopts = "-q"', 'addopts = "-q --deselect tests/clients"'))

    assert result.status == "rejected" and pyproject.read_text(encoding="utf-8") == PYPROJECT
    assert [(r.verdict, r.reasons) for r in gate.records] == [("rejected", ["pytest_config"])]


def test_a_pyproject_dependency_edit_goes_through(subject_repo):
    pyproject = subject_repo[1] / "pyproject.toml"
    edited = PYPROJECT.replace("litellm>=1.64", "any-llm-sdk==1.12.1")
    gate = _gate(subject_repo)

    result = _guard(gate, pyproject, edited)

    assert result.status == "applied" and pyproject.read_text(encoding="utf-8") == edited
    assert gate.records == []


def test_git_metadata_is_never_written(subject_repo):
    gate = _gate(subject_repo)

    result = _guard(gate, subject_repo[1] / ".git" / "config", "[core]\n")

    assert result.status == "rejected" and not (subject_repo[1] / ".git").exists()
    assert [r.reasons for r in gate.records] == [["git_metadata"]]


def test_restore_pytest_section_keeps_the_rest_of_the_agents_edit():
    edited = PYPROJECT.replace("litellm>=1.64", "any-llm-sdk==1.12.1").replace('addopts = "-q"', 'addopts = "-x"')

    restored = restore_pytest_section("pyproject.toml", edited, PYPROJECT)

    assert 'addopts = "-q"' in restored and "any-llm-sdk==1.12.1" in restored and "line-length = 120" in restored


def test_java_agents_are_not_told_python_stand_in_rules():
    from graph.test_edit_gate import harness_rule

    assert "sys.modules" in harness_rule("pypi")
    assert "sys.modules" not in harness_rule("maven") and "add no skip" in harness_rule("maven")
