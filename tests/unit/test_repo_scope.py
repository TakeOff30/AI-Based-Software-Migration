"""The agents' file tools only reach the task repository."""

import pytest

from graph.subagents.patch_reviewer import patch_reviewer_tools
from graph.subgraphs.fixer_graph import fixer_migrator_tools
from tools.staged_workspace import StagedWorkspace
from tools.repo_scope import RepoScopedFileTools


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "target" / "owner__repo"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "models.py").write_text("from sqlalchemy.orm import relation\n")
    (tmp_path / "secret.txt").write_text("OPENROUTER_API_KEY=sk-test\n")
    return root


def _refused(result: dict) -> bool:
    return result["status"] == "error" and result["reason"] == "outside_repository"


def test_reads_inside_the_repository_by_absolute_or_repo_relative_path(repo):
    scope = RepoScopedFileTools(repo)

    assert "relation" in scope.read_file(str(repo / "pkg" / "models.py"))["content"]
    assert "relation" in scope.read_file("pkg/models.py")["content"]


@pytest.mark.parametrize("path", ["/proc/self/environ", "/etc/passwd", "../../secret.txt"])
def test_refuses_paths_outside_the_repository(repo, path):
    """The fixer read /etc/passwd and /proc/self/environ while looking for a deleted clone."""
    result = RepoScopedFileTools(repo).read_file(path)

    assert _refused(result)
    assert "content" not in result


def test_refuses_a_symlink_that_leaves_the_repository(repo):
    (repo / "pkg" / "link.txt").symlink_to(repo.parents[1] / "secret.txt")

    assert _refused(RepoScopedFileTools(repo).read_file("pkg/link.txt"))


def test_refuses_a_sibling_directory_sharing_the_prefix(repo):
    sibling = repo.parent / (repo.name + "-other")
    sibling.mkdir()
    (sibling / "x.py").write_text("x = 1\n")

    assert _refused(RepoScopedFileTools(repo).read_file(str(sibling / "x.py")))


def test_grep_and_compute_diff_are_confined_too(repo):
    scope = RepoScopedFileTools(repo)

    assert _refused(scope.grep_pattern("KEY", str(repo.parents[1])))
    assert scope.grep_pattern("relation", str(repo))["total_matches"] == 1
    assert _refused(scope.compute_diff(str(repo.parents[1] / "secret.txt"), "sk-test", "x"))
    diff = scope.compute_diff("pkg/models.py", "relation", "relationship")
    assert diff["status"] == "success" and "+from sqlalchemy.orm import relationship" in diff["unified_diff"]


def test_the_fixer_and_reviewer_tools_are_confined_to_their_repository(repo):
    for tools in (fixer_migrator_tools(StagedWorkspace(repo)), patch_reviewer_tools(repo)):
        read_file = next(t for t in tools if t.name == "read_file")
        assert _refused(read_file.invoke({"file_path": "/etc/passwd"}))
        assert "task repository" in read_file.description
    assert {t.name for t in fixer_migrator_tools(StagedWorkspace(repo))} == {"list_files", "read_file", "grep_files", "compute_diff"}
    assert {t.name for t in patch_reviewer_tools(repo)} == {"read_file", "grep_pattern"}


def test_git_metadata_is_refused_and_hidden(repo):
    (repo / ".git" / "logs").mkdir(parents=True)
    (repo / ".git" / "logs" / "HEAD").write_text("d0b89320 fix: move errors out of litellm relation\n")
    scope = RepoScopedFileTools(repo)

    assert scope.read_file(".git/logs/HEAD")["reason"] == "git_metadata"
    assert scope.list_files(".git")["reason"] == "git_metadata"
    assert ".git/" not in scope.list_files(".")["directories"]
    assert [m["file_path"] for m in scope.grep_pattern("relation", str(repo))["matches"]] == ["pkg/models.py"]
