"""Before the orchestrator starts, the target library is read from the test environment and reaches every prompt."""

import json
import sys
from pathlib import Path

import pytest

from graph.deep_orchestrator import build_orchestrator_initial_message, pending_work
from graph.orchestrator_delegate import _digest_schema
from graph.subagents.fixer import build_fixer_task
from graph.target_library_node import TargetInspectionError, target_library_node, target_library_workdir
from models import Blackboard
from models.input_layer import MigrationSpec, SBOMDiff
from models.research import TargetLibrary
from tests.unit.test_target_inspection import _make_distribution
from tools.installed_packages import register_installed_packages
from tools.staged_workspace import StagedWorkspace
from tools.target_inspection import TargetInspection


def _spec(tmp_path: Path, **overrides) -> MigrationSpec:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    fields = dict(
        migration_type="substitution",
        sbom_diff=SBOMDiff(added={"any-llm-sdk": "1.12.1"}, removed={"litellm": "1.70.0"}),
        source_repo_path=tmp_path / "source",
        target_repo_path=repo,
        test_command="pytest",
        python_version="3.12",
        source_libraries=["litellm"],
        target_libraries=["any-llm-sdk"],
    )
    return MigrationSpec(**{**fields, **overrides})


@pytest.fixture
def inspected(tmp_path, monkeypatch) -> Blackboard:
    _make_distribution(tmp_path / "site")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path / "site"))
    spec = _spec(tmp_path, python_executable=Path(sys.executable))
    result = target_library_node({"blackboard": Blackboard(spec=spec).model_dump(mode="json")})
    yield Blackboard.model_validate(result["blackboard"])
    register_installed_packages(spec.target_repo_path, None)


def test_the_node_records_the_import_root_surface_and_files(inspected):
    [library] = inspected.target_libraries

    assert library.import_roots == ["any_llm"] and library.installed_version == "1.12.1"
    assert "def completion(model: str, messages: list" in library.listing
    assert Path(inspected.target_packages_dir, "any_llm", "api.py").is_file()
    assert inspected.target_inspection_note is None


def test_the_fixer_can_read_the_installed_files_after_the_node(inspected):
    names = {tool.name for tool in StagedWorkspace(inspected.spec.target_repo_path).tools()}

    assert "read_installed_package_file" in names


def test_without_a_known_environment_the_node_says_so(tmp_path):
    result = target_library_node({"blackboard": Blackboard(spec=_spec(tmp_path)).model_dump(mode="json")})
    board = Blackboard.model_validate(result["blackboard"])

    assert board.target_libraries == [] and "not inspected" in board.target_inspection_note


def test_a_version_migration_is_left_alone(tmp_path):
    spec = _spec(tmp_path, migration_type="version", source_libraries=[], target_libraries=[])

    assert target_library_node({"blackboard": Blackboard(spec=spec).model_dump(mode="json")}) == {}


LIBRARY = TargetLibrary(
    distribution="any-llm-sdk",
    requested_version="1.12.1",
    installed_version="1.12.1",
    import_roots=["any_llm"],
    listing="any-llm-sdk 1.12.1: import any_llm\nany_llm\n  def completion(model, messages)",
    summary="any-llm-sdk 1.12.1: import any_llm\nany_llm\n  def completion(model, messages)",
)


def test_the_orchestrator_is_told_the_import_root_and_the_surface(tmp_path):
    board = Blackboard(spec=_spec(tmp_path), target_libraries=[LIBRARY], target_packages_dir="/tmp/packages")

    message = build_orchestrator_initial_message(board)

    assert message.startswith("Replace litellm with any-llm-sdk (import any_llm).")
    assert "def completion(model, messages)" in message


def test_the_fixer_task_carries_the_surface_and_the_members_that_do_not_exist(tmp_path):
    board = Blackboard(
        spec=_spec(tmp_path),
        target_libraries=[LIBRARY],
        nonexistent_target_members=["any_llm.text_completion does not exist in any-llm-sdk 1.12.1 (dspy/clients/lm.py:12)"],
        fixer_directives="tests/test_lm.py::test_x failed",
    )

    payload = json.loads(build_fixer_task(board))

    assert payload["migration_spec"]["target_library"]["import_roots"] == {"any-llm-sdk": ["any_llm"]}
    assert "def completion" in payload["migration_spec"]["target_library"]["surface"]
    assert payload["fixer_directives"].startswith("tests/test_lm.py::test_x failed")
    assert "any_llm.text_completion does not exist" in payload["fixer_directives"]


def test_members_that_do_not_exist_are_pending_work(tmp_path):
    board = Blackboard(spec=_spec(tmp_path), nonexistent_target_members=["any_llm.x does not exist in any-llm-sdk 1.12.1 (a.py:1)"])
    board.manifest = None

    assert "does not have" in pending_work(board)


def test_research_notes_that_import_the_real_root_are_kept(tmp_path):
    """The digest dropped every correct `any_llm` note: it expected the guessed `any_llm_sdk`."""
    board = Blackboard(spec=_spec(tmp_path), target_libraries=[LIBRARY])
    note = {"package_name": "any-llm-sdk", "breaking_change": "use completion", "new_api": "any_llm.completion",
            "example": "from any_llm import completion", "source": "https://pypi.org/project/any-llm-sdk/1.12.1/"}
    wrong = {**note, "new_api": "any_llm_sdk.completion", "example": "from any_llm_sdk import completion"}

    digest, feedback = _digest_schema(board).model_validate({"notes": [note, wrong], "summary": "s"}).accept()

    assert [n.new_api for n in digest.notes] == ["any_llm.completion"]
    assert "any_llm_sdk" in feedback and "import any_llm" in feedback


def test_the_inspection_folder_sits_next_to_the_repository(tmp_path):
    """A Docker daemon outside the harness container can mount only paths it shares; the repo's folder is one."""
    spec = _spec(tmp_path)

    workdir = target_library_workdir(spec)

    assert workdir.parent == Path(spec.target_repo_path).resolve().parent
    assert not workdir.is_relative_to(Path(spec.target_repo_path).resolve())


def test_a_failed_inspection_stops_the_run_when_the_spec_requires_it(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "graph.target_library_node.inspect_target_libraries",
        lambda environment, versions, workdir: TargetInspection(error="python: can't open file '/inspect/x.py'"),
    )
    spec = _spec(tmp_path, python_executable=Path(sys.executable), require_target_inspection=True)

    with pytest.raises(TargetInspectionError, match="can't open file"):
        target_library_node({"blackboard": Blackboard(spec=spec).model_dump(mode="json")})


def test_a_failed_inspection_is_only_a_note_otherwise(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "graph.target_library_node.inspect_target_libraries",
        lambda environment, versions, workdir: TargetInspection(error="boom"),
    )
    spec = _spec(tmp_path, python_executable=Path(sys.executable))

    result = target_library_node({"blackboard": Blackboard(spec=spec).model_dump(mode="json")})

    assert "boom" in Blackboard.model_validate(result["blackboard"]).target_inspection_note
