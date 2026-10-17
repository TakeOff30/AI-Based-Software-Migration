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


def _substitution(repo: Path, removed: dict[str, str], **kwargs):
    return _spec(repo, migration_type="substitution", source_libraries=["litellm"], target_libraries=["any-llm-sdk"],
                 sbom_diff=SBOMDiff(removed=removed, added={"any-llm-sdk": "1.12.1"}), **kwargs)


def test_a_removed_dependency_the_test_environment_still_has_brings_no_companion(tmp_path):
    """dspy: `packaging` left the runtime SBOM with litellm, but pytest needs it, so it stays installed."""
    repo = _repo(tmp_path)
    metadata = FakeMetadata({"numpy": {"packaging"}, "responses": {"requests"}})
    spec = _substitution(repo, {"litellm": "1.82.6", "packaging": "24.0", "requests": "2.32.3"})

    companions = TestCompanionFinder(metadata).find(spec, installed={"packaging", "numpy", "pytest"})

    assert [(c.import_root, c.depends_on) for c in companions] == [("responses", ["requests"])]


def test_without_the_environment_only_the_replaced_libraries_count(tmp_path):
    repo = _repo(tmp_path)
    metadata = FakeMetadata({"numpy": {"packaging"}, "responses": {"litellm"}})
    spec = _substitution(repo, {"litellm": "1.82.6", "packaging": "24.0"})

    companions = TestCompanionFinder(metadata).find(spec)

    assert [c.import_root for c in companions] == ["responses"]


def test_a_test_runner_is_never_a_companion(tmp_path):
    repo = _repo(tmp_path)
    metadata = FakeMetadata({"pytest": {"litellm"}})

    assert TestCompanionFinder(metadata).find(_substitution(repo, {"litellm": "1.82.6"})) == []
    assert "pytest" not in metadata.asked


def test_files_under_protected_test_paths_are_not_read(tmp_path):
    repo = _repo(tmp_path)
    (repo / "tests" / "oracle").mkdir()
    (repo / "tests" / "oracle" / "test_http.py").write_text("import respx\n")
    metadata = FakeMetadata({"respx": {"litellm"}})

    spec = _substitution(repo, {"litellm": "1.82.6"}, protected_test_paths=["tests/oracle"])

    assert TestCompanionFinder(metadata).find(spec) == []
