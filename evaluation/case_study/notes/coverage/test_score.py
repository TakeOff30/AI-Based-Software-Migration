"""Run with: uv run --with coverage pytest evaluation/case_study/notes/coverage -o addopts="""
from pathlib import Path

from score import lightning_test_files, uncovered_sites

SOURCE = """\
from lightning import pytorch as pl


def predict(
    model,
    trainer: pl.Trainer,
):
    preds = trainer.predict(
        model,
        dataloaders=None,
    )
    return preds


class Model(
    pl.LightningModule
):
    pass
"""


def score(tmp_path: Path, executed: set[int], sites: list[tuple[int, int]]) -> list[tuple[str, int, int]]:
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text(SOURCE)
    rows = [("pkg/mod.py", start, end) for start, end in sites]
    return uncovered_sites(rows, {"pkg/mod.py": executed}, tmp_path)


def test_site_on_parameter_line_counts_when_its_def_ran(tmp_path):
    assert score(tmp_path, executed={4}, sites=[(6, 6)]) == []


def test_site_on_inner_argument_line_counts_when_the_call_ran(tmp_path):
    assert score(tmp_path, executed={8}, sites=[(9, 9)]) == []


def test_site_on_class_base_line_counts_when_the_class_statement_ran(tmp_path):
    assert score(tmp_path, executed={15}, sites=[(16, 16)]) == []


def test_site_whose_statement_did_not_run_is_uncovered(tmp_path):
    assert score(tmp_path, executed={1, 4, 15}, sites=[(8, 8), (12, 12)]) == [
        ("pkg/mod.py", 8, 8),
        ("pkg/mod.py", 12, 12),
    ]


def test_file_never_executed_leaves_all_its_sites_uncovered(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text(SOURCE)
    assert uncovered_sites([("pkg/mod.py", 1, 1)], {}, tmp_path) == [("pkg/mod.py", 1, 1)]


def test_lightning_test_files_flags_direct_lightning_use_only(tmp_path):
    tests = tmp_path / "tests"
    (tests / "unit").mkdir(parents=True)
    (tests / "unit" / "test_a.py").write_text("from lightning.pytorch import Trainer\n")
    (tests / "unit" / "test_b.py").write_text("import pytorch_lightning as pl\n")
    (tests / "unit" / "test_c.py").write_text("def test_x(pl):\n    pl.Trainer(max_epochs=1)\n")
    (tests / "unit" / "test_d.py").write_text("from anomalib.engine import Engine\n")
    (tests / "unit" / "helper.py").write_text("import lightning\n")
    assert lightning_test_files(tmp_path) == {"tests/unit/test_a.py", "tests/unit/test_b.py", "tests/unit/test_c.py"}
