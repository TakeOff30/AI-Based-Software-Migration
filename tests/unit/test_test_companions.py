"""Test companions: packages the tests import that cannot work once a removed package is gone."""

from __future__ import annotations

from pathlib import Path

from graph.test_companions import TestCompanionFinder, unconditional_requirements
from models import SBOMDiff
from tests.conftest import minimal_migration_spec

TEST_FILE = """\
import json
import pytest
import requests
import responses
import requests_mock
import numpy as np
import yaml
from app.client import fetch_user
from . import helpers
"""


class FakeMetadata:
    def __init__(self, requirements: dict[str, set[str] | None]) -> None:
        self._requirements = requirements
        self.asked: list[str] = []

    def requirements(self, distribution: str) -> set[str] | None:
        self.asked.append(distribution)
        return self._requirements.get(distribution)


METADATA = {
    "responses": {"requests", "urllib3", "pyyaml"},
    "requests-mock": {"requests"},
    "pytest": {"pluggy"},
    "numpy": set(),
    "pyyaml": set(),
}


def _repo(tmp_path: Path) -> Path:
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "__init__.py").write_text("")
    (tmp_path / "app" / "client.py").write_text("import requests\nimport responses\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_client.py").write_text(TEST_FILE)
    (tmp_path / "tests" / "test_broken.py").write_text("def test_(:\n")
    return tmp_path


def _spec(repo: Path, **kwargs):
    return minimal_migration_spec(source_repo_path=repo, target_repo_path=repo).model_copy(update=kwargs)


def test_finds_the_test_imports_that_depend_on_a_removed_package(tmp_path):
    repo = _repo(tmp_path)
    metadata = FakeMetadata(METADATA)
    spec = _spec(repo, migration_type="substitution", source_libraries=["requests"], target_libraries=["httpx"],
                 sbom_diff=SBOMDiff(removed={"requests": "2.32.3"}, added={"httpx": "0.28.1"}))

    companions = TestCompanionFinder(metadata).find(spec)

    assert [(c.import_root, c.distribution, c.depends_on) for c in companions] == [
        ("requests_mock", "requests-mock", ["requests"]),
        ("responses", "responses", ["requests"]),
    ]
    # Never asked: the stdlib, the project's own package, the removed package itself.
    assert not {"json", "app", "requests", "helpers"} & set(metadata.asked)
    assert "pyyaml" in metadata.asked


def test_no_removed_package_means_no_companions_and_no_lookups(tmp_path):
    repo = _repo(tmp_path)
    metadata = FakeMetadata(METADATA)
    spec = _spec(repo, sbom_diff=SBOMDiff(upgraded={}))

    assert TestCompanionFinder(metadata).find(spec) == []
    assert metadata.asked == []


def test_a_package_without_metadata_is_not_a_companion(tmp_path):
    repo = _repo(tmp_path)
    spec = _spec(repo, sbom_diff=SBOMDiff(removed={"requests": "2.32.3"}))

    companions = TestCompanionFinder(FakeMetadata({"requests-mock": {"requests"}})).find(spec)

    assert [c.import_root for c in companions] == ["requests_mock"]


def test_only_unconditional_requirements_count():
    requires_dist = [
        "requests (>=2.0)",
        "urllib3>=1.25.10",
        "PySocks!=1.5.7; extra == 'socks'",
        "typing-extensions; python_version < '3.8'",
        "not a requirement !!",
    ]
    assert unconditional_requirements(requires_dist) == {"requests", "urllib3", "typing-extensions"}
