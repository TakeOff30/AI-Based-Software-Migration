import json

from graph.subagents.fixer import apply_fixer_result, build_fixer_task
from graph.subgraphs.fixer_graph import fixer_migrator_tools
from models import Blackboard, ProposedPatch, ProposedPatchBatch
from models.research import ApiMigrationNote
from tests.conftest import minimal_migration_spec


def test_build_fixer_task_includes_knowledge_directives_and_wave_id():
    board = Blackboard(
        spec=minimal_migration_spec(),
        knowledge=[
            ApiMigrationNote(
                package_name="pandas",
                old_api="read_csv",
                new_api="read_csv",
                breaking_change="signature change",
                source="web_search",
            )
        ],
        fixer_directives="Fix serializers only",
        wave=2,
    )
    task = build_fixer_task(board)
    assert "Fix serializers only" in task
    assert "pandas" in task
    assert '"wave_id": 3' in task


def test_apply_fixer_result_merges_proposed_batch():
    board = Blackboard(spec=minimal_migration_spec(), wave=1)
    batch = ProposedPatchBatch(
        patches=[
            ProposedPatch(
                file_path="/tmp/target/app.py",
                unified_diff="--- a\n+++ b\n",
                occurrence_ids=["app.py:10"],
                rationale="Update import",
            )
        ],
        wave_id=2,
        fixer_summary="One file",
    )
    apply_fixer_result(board, json.dumps(batch.model_dump(mode="json")))
    assert board.proposed is not None
    assert board.proposed.wave_id == 2
    assert board.wave == 2
    assert len(board.proposed.patches) == 1


def test_fixer_migrator_tools_exclude_web_and_changelog():
    names = {t.name for t in fixer_migrator_tools()}
    assert "read_file" in names
    assert "compute_diff" in names
    assert "web_search" not in names
    assert "fetch_changelog" not in names
