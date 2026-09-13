import subprocess
from pathlib import Path

import pytest

import graph.code_retriever_node as node
from models import SBOMDiff, VersionChange
from models.input_layer import MigrationSpec
from models.pipeline_state import PipelineState

SOURCE = """import bs4
import requests


def parse(markup):
    return bs4.BeautifulSoup(markup)


def fetch(url):
    return requests.get(url)
"""


def build_state(tmp_path: Path, **spec_kwargs) -> PipelineState:
    (tmp_path / "app.py").write_text(SOURCE, encoding="utf-8")
    defaults = dict(
        migration_type="version",
        sbom_diff=SBOMDiff(
            upgraded={
                "beautifulsoup4": VersionChange(from_version="4.9.0", to_version="4.12.0"),
                "requests": VersionChange(from_version="2.25.0", to_version="2.31.0"),
            }
        ),
        source_repo_path=tmp_path,
        target_repo_path=tmp_path,
        test_command="{python} -m pytest",
        python_version="3.12",
    )
    defaults.update(spec_kwargs)
    return PipelineState(migration_spec=MigrationSpec(**defaults))


def row(tmp_path: Path, line: int, member: str) -> dict[str, str]:
    return {
        "filePath": str(tmp_path / "app.py"),
        "startLine": str(line),
        "endLine": str(line),
        "memberName": member,
    }


@pytest.fixture(autouse=True)
def codeql_on_path(monkeypatch):
    monkeypatch.setattr(node.shutil, "which", lambda _: "/opt/codeql/codeql")


def stub_codeql(monkeypatch, *, rows_by_import, calls, build_error=None):
    class FakeAnalyzer:
        def __init__(self, ecosystem, *, output_dir):
            self.output_dir = Path(output_dir)

        def create_database(self, repo_path):
            calls.setdefault("build", []).append((str(repo_path), self.output_dir))
            if build_error is not None:
                raise build_error
            return "/db/repo-db"

        def query(self, prefixes, db_path, *, label):
            calls.setdefault("query", []).append((label, db_path))
            result = rows_by_import.get(label, [])
            if isinstance(result, Exception):
                raise result
            return result

    monkeypatch.setattr(node, "CodeQLAnalyzer", FakeAnalyzer)
    return calls


def test_database_is_built_once_and_queried_per_import_name(tmp_path, monkeypatch):
    calls: dict = {}
    stub_codeql(
        monkeypatch,
        rows_by_import={
            "bs4": [row(tmp_path, 6, "BeautifulSoup")],
            "requests": [row(tmp_path, 10, "get")],
        },
        calls=calls,
    )

    result = node.code_retriever_node(build_state(tmp_path))

    assert len(calls["build"]) == 1
    assert calls["build"][0][0] == str(tmp_path.resolve())
    # Sorted by distribution name: beautifulsoup4 -> bs4, then requests.
    assert [library for library, _ in calls["query"]] == ["bs4", "requests"]
    assert {db for _, db in calls["query"]} == {"/db/repo-db"}

    manifest = result["occurrence_manifest"]
    assert set(manifest.packages_found) == {"beautifulsoup4", "requests"}


def test_returns_only_the_manifest(tmp_path, monkeypatch):
    stub_codeql(monkeypatch, rows_by_import={"bs4": [row(tmp_path, 6, "BeautifulSoup")]}, calls={})

    result = node.code_retriever_node(build_state(tmp_path))

    assert list(result) == ["occurrence_manifest"]
    occurrence = result["occurrence_manifest"].occurrences[0]
    assert occurrence.package_name == "beautifulsoup4"
    assert occurrence.api_call == "BeautifulSoup"
    assert occurrence.snippet == "    return bs4.BeautifulSoup(markup)"


def test_substitution_scans_only_the_source_library(tmp_path, monkeypatch):
    calls: dict = {}
    stub_codeql(monkeypatch, rows_by_import={"yaml": []}, calls=calls)

    node.code_retriever_node(
        build_state(
            tmp_path,
            migration_type="substitution",
            source_library="PyYAML",
            target_library="ruamel.yaml",
        )
    )

    assert [library for library, _ in calls["query"]] == ["yaml"]


def test_no_changed_packages_skips_the_database_build(tmp_path, monkeypatch):
    calls: dict = {}
    stub_codeql(monkeypatch, rows_by_import={}, calls=calls)

    manifest = node.code_retriever_node(
        build_state(tmp_path, sbom_diff=SBOMDiff())
    )["occurrence_manifest"]

    assert manifest.empty is True
    assert "build" not in calls


def test_zero_rows_yields_an_empty_manifest(tmp_path, monkeypatch):
    stub_codeql(monkeypatch, rows_by_import={"bs4": [], "requests": []}, calls={})

    manifest = node.code_retriever_node(build_state(tmp_path))["occurrence_manifest"]

    assert manifest.empty is True
    assert manifest.occurrences == []
    assert manifest.search_summary


def test_one_failing_package_does_not_lose_the_others(tmp_path, monkeypatch):
    stub_codeql(
        monkeypatch,
        rows_by_import={
            "bs4": subprocess.CalledProcessError(1, "codeql", stderr="boom"),
            "requests": [row(tmp_path, 10, "get")],
        },
        calls={},
    )

    manifest = node.code_retriever_node(build_state(tmp_path))["occurrence_manifest"]

    assert list(manifest.packages_found) == ["requests"]
    assert "Query failures: beautifulsoup4." in manifest.search_summary


def test_missing_codeql_cli_raises_before_any_subprocess(tmp_path, monkeypatch):
    calls: dict = {}
    stub_codeql(monkeypatch, rows_by_import={}, calls=calls)
    monkeypatch.setattr(node.shutil, "which", lambda _: None)

    with pytest.raises(RuntimeError, match="codeql is not installed"):
        node.code_retriever_node(build_state(tmp_path))

    assert calls == {}


def test_database_build_failure_raises_and_skips_queries(tmp_path, monkeypatch):
    calls: dict = {}
    stub_codeql(
        monkeypatch,
        rows_by_import={},
        calls=calls,
        build_error=subprocess.CalledProcessError(1, "codeql", stderr="extraction failed"),
    )

    with pytest.raises(RuntimeError, match="extraction failed"):
        node.code_retriever_node(build_state(tmp_path))

    assert "query" not in calls


def test_temporary_output_dir_is_removed(tmp_path, monkeypatch):
    calls: dict = {}
    stub_codeql(monkeypatch, rows_by_import={"bs4": [], "requests": []}, calls=calls)

    node.code_retriever_node(build_state(tmp_path))

    output_dir = calls["build"][0][1]
    assert not output_dir.exists()


def test_configured_output_dir_is_kept(tmp_path, monkeypatch):
    calls: dict = {}
    stub_codeql(monkeypatch, rows_by_import={"bs4": [], "requests": []}, calls=calls)
    kept = tmp_path / "artifacts"
    monkeypatch.setenv("CODEQL_OUTPUT_DIR", str(kept))

    node.code_retriever_node(build_state(tmp_path))

    assert calls["build"][0][1] == kept
    assert kept.exists()
