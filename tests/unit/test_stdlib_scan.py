"""Stdlib scan plan: one query over the stdlib modules the repo imports."""

from pathlib import Path

from graph.api_status import InterpreterJudge
from graph.stdlib_scan import StdlibScanPlanner, imported_top_level_modules
from models import SBOMDiff, VersionChange
from models.input_layer import MigrationSpec

SOURCE = """import os, sys
import collections.abc
from collections import Mapping
from imp import load_source
import requests
from . import sibling
"""


class FakeInterpreter:
    def __init__(self, by_version, resolving=None):
        self.by_version = by_version
        self.resolving = resolving or {}

    def paths(self, version):
        return self.by_version.get(version)

    def resolves(self, version, paths):
        known = self.resolving.get(version)
        return None if known is None else {p: p in known for p in paths}


def judge(by_version, change=("3.6.4", "3.12.11"), resolving=None):
    return InterpreterJudge(FakeInterpreter(by_version, resolving), VersionChange(from_version=change[0], to_version=change[1]))


def spec(tmp_path: Path, **overrides) -> MigrationSpec:
    (tmp_path / "app.py").write_text(SOURCE, encoding="utf-8")
    (tmp_path / ".venv" / "lib").mkdir(parents=True, exist_ok=True)
    (tmp_path / ".venv" / "lib" / "vendored.py").write_text("import asyncio\n", encoding="utf-8")
    (tmp_path / "broken.py").write_text("def (:\n", encoding="utf-8")
    kwargs = dict(
        migration_type="version",
        sbom_diff=SBOMDiff(upgraded={"python": VersionChange(from_version="3.6.4", to_version="3.12.11")}),
        source_repo_path=tmp_path,
        target_repo_path=tmp_path,
        test_command="{python} -m pytest",
        python_version="3.12",
    )
    kwargs.update(overrides)
    return MigrationSpec(**kwargs)


def test_imported_modules_skip_virtualenvs_relative_imports_and_unparsable_files(tmp_path):
    spec(tmp_path)
    assert imported_top_level_modules(tmp_path) == {"os", "sys", "collections", "imp", "requests"}


def test_plan_covers_the_imported_stdlib_modules_in_one_query(tmp_path):
    plan = StdlibScanPlanner(judge({"3.12.11": {"os.path.join"}, "3.6.4": {"imp.load_source"}})).plan(spec(tmp_path))

    assert plan.basis == "imports" and plan.covered
    # `imp` is gone from today's stdlib list; the old surface still knows it. `requests` is not stdlib.
    assert plan.modules == ("collections", "imp", "os", "sys")
    assert "4 imported stdlib modules (collections, imp, os, sys)" in plan.note()


def test_without_a_new_interpreter_nothing_is_scanned(tmp_path):
    plan = StdlibScanPlanner(judge({})).plan(spec(tmp_path))
    assert plan.basis == "unavailable" and not plan.covered and plan.modules == ()
    assert "skipped" in plan.note()

    plan = StdlibScanPlanner(None).plan(spec(tmp_path))
    assert plan.basis == "unavailable"


def test_no_interpreter_change_means_no_plan(tmp_path):
    diff = SBOMDiff(upgraded={"requests": VersionChange(from_version="2.25.0", to_version="2.31.0")})
    plan = StdlibScanPlanner(judge({"3.12.11": set()})).plan(spec(tmp_path, sbom_diff=diff))
    assert plan.basis == "none" and plan.note() == ""
