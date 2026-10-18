"""The fixer and reviewer read the installed target library, and cannot edit it or leave it."""

from pathlib import Path

import pytest

from tools.installed_packages import InstalledPackageView, installed_package_tools, register_installed_packages
from tools.staged_workspace import StagedWorkspace


@pytest.fixture
def view_root(tmp_path) -> Path:
    root = tmp_path / "packages"
    (root / "any_llm").mkdir(parents=True)
    (root / "any_llm" / "__init__.py").write_text("from any_llm.api import completion\n", encoding="utf-8")
    (root / "any_llm" / "api.py").write_text(
        "".join(f"# line {n}\n" for n in range(1, 500)) + "def completion(model, messages, *, provider=None):\n    pass\n",
        encoding="utf-8",
    )
    (tmp_path / "secret.txt").write_text("API_KEY=x", encoding="utf-8")
    return root


@pytest.fixture
def repo(tmp_path) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    yield path
    register_installed_packages(path, None)


def test_the_view_lists_reads_and_greps_the_installed_files(view_root):
    view = InstalledPackageView(view_root)

    assert view.list_installed_package("any_llm")["files"] == ["__init__.py", "api.py"]
    read = view.read_installed_package_file("any_llm/api.py", start_line=499, end_line=500)
    assert read["content"] == "# line 499\ndef completion(model, messages, *, provider=None):\n"
    found = view.grep_installed_packages("def completion")
    assert found["status"] == "success" and found["total_matches"] == 1


def test_grep_searches_the_java_sources_of_a_maven_target(view_root):
    # dolphinscheduler pilot 3: grep for ALLOW_TRAILING_COMMA searched only .py files and found nothing.
    feature = view_root / "com" / "fasterxml" / "jackson" / "core" / "json" / "JsonReadFeature.java"
    feature.parent.mkdir(parents=True)
    feature.write_text("public enum JsonReadFeature {\n    ALLOW_TRAILING_COMMA(false, JsonParser.Feature.ALLOW_TRAILING_COMMA),\n}\n")

    found = InstalledPackageView(view_root).grep_installed_packages("ALLOW_TRAILING_COMMA")

    assert found["total_matches"] == 1


def test_a_read_returns_a_bounded_window(view_root):
    read = InstalledPackageView(view_root).read_installed_package_file("any_llm/api.py")

    assert read["returned_lines"] == "1-400"


def test_paths_outside_the_view_are_refused(view_root):
    view = InstalledPackageView(view_root)

    assert view.read_installed_package_file("../secret.txt")["reason"] == "outside_installed_packages"
    assert view.list_installed_package("/etc")["reason"] == "outside_installed_packages"


def test_the_fixer_gets_the_view_only_when_one_is_registered_for_its_repository(repo, view_root):
    before = {tool.name for tool in StagedWorkspace(repo).tools()}
    register_installed_packages(repo, view_root)
    after = {tool.name for tool in StagedWorkspace(repo).tools()}

    assert before == {"list_files", "read_file", "grep_files", "compute_diff"}
    assert after == before | {"list_installed_package", "read_installed_package_file", "grep_installed_packages"}


def test_the_view_has_no_tool_that_writes(repo, view_root):
    register_installed_packages(repo, view_root)

    names = {tool.name for tool in installed_package_tools(repo)}

    assert names == {"list_installed_package", "read_installed_package_file", "grep_installed_packages"}
    assert all("any_llm/" in tool.description for tool in installed_package_tools(repo))
