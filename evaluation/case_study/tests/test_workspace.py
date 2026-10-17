"""Checkouts are cached by what they are made of, and no agent tree carries upstream history."""

import subprocess
from pathlib import Path

from evaluation.case_study.subject import Subject
from evaluation.case_study.workspace import SubjectWorkspace


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=a", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


def _upstream(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "upstream" / "acme" / "app"
    repo.mkdir(parents=True)
    (repo / "deps.txt").write_text("litellm 1.82.6\n", encoding="utf-8")
    _git("init", "-q", "-b", "main", cwd=repo)
    _git("add", "-A", cwd=repo)
    _git("commit", "-q", "-m", "base", cwd=repo)
    base = _git("rev-parse", "HEAD", cwd=repo)
    (repo / "fix.txt").write_text("the real migration\n", encoding="utf-8")
    _git("add", "-A", cwd=repo)
    _git("commit", "-q", "-m", "upstream fix after the base date", cwd=repo)
    return repo, base


def _subject(tmp_path: Path, repo: Path, base: str, replacement: str) -> Subject:
    folder = tmp_path / "subjects"
    folder.mkdir(exist_ok=True)
    for name in ("source", "target"):
        (folder / f"{name}.json").write_text('{"components": []}', encoding="utf-8")
    (folder / "setup.patch").write_text(
        f"--- deps.txt\n+++ deps.txt\n@@ -1 +1 @@\n-litellm 1.82.6\n+{replacement}\n", encoding="utf-8"
    )
    path = folder / "app.toml"
    path.write_text(f'''
id = "app"
repo_url = "{repo}"
base_commit = "{base}"
ecosystem = "pypi"
[migration]
migration_type = "substitution"
migration_kind = "substitution"
outgoing = ["litellm"]
sbom_source = "source.json"
sbom_target = "target.json"
source_libraries = ["litellm"]
target_libraries = ["any-llm-sdk"]
[build]
test_command = "true"
setup_patches = ["setup.patch"]
''', encoding="utf-8")
    return Subject.load(path)


def test_the_source_tree_is_rebuilt_when_a_setup_patch_changes(tmp_path: Path):
    repo, base = _upstream(tmp_path)
    first = SubjectWorkspace(tmp_path / "ws", _subject(tmp_path, repo, base, "nothing added")).source()
    second = SubjectWorkspace(tmp_path / "ws", _subject(tmp_path, repo, base, "any-llm-sdk 1.12.1")).source()

    assert first != second
    assert (second / "deps.txt").read_text(encoding="utf-8") == "any-llm-sdk 1.12.1\n"
    assert (first / "deps.txt").read_text(encoding="utf-8") == "nothing added\n"


def test_the_untouched_tree_has_no_setup_patch(tmp_path: Path):
    repo, base = _upstream(tmp_path)

    untouched = SubjectWorkspace(tmp_path / "ws", _subject(tmp_path, repo, base, "x")).untouched()

    assert (untouched / "deps.txt").read_text(encoding="utf-8") == "litellm 1.82.6\n"
    assert untouched.name == "acme__app"


def test_the_agents_tree_has_one_commit_and_nothing_after_the_base(tmp_path: Path):
    repo, base = _upstream(tmp_path)
    workspace = SubjectWorkspace(tmp_path / "ws", _subject(tmp_path, repo, base, "any-llm-sdk 1.12.1"))

    target, baseline = workspace.fresh_target(1)

    assert _git("rev-list", "--all", "--count", cwd=target) == "1"
    assert _git("rev-parse", "HEAD", cwd=target) == baseline
    assert not (target / "fix.txt").exists()
    assert "upstream fix" not in _git("log", "--all", "--format=%s", cwd=target)
    assert _git("rev-list", "--all", "--count", cwd=workspace.source()) == "1"


def test_a_fresh_target_replaces_the_previous_one(tmp_path: Path):
    repo, base = _upstream(tmp_path)
    workspace = SubjectWorkspace(tmp_path / "ws", _subject(tmp_path, repo, base, "any-llm-sdk 1.12.1"))
    target, _ = workspace.fresh_target(1)
    (target / "leftover.py").write_text("x = 1\n", encoding="utf-8")

    again, _ = workspace.fresh_target(1)

    assert again == target and not (again / "leftover.py").exists()


def test_protected_paths_and_pytest_config_are_restored_after_the_run(tmp_path: Path):
    from evaluation.case_study.workspace import agent_diff, restore_harness_files

    target = tmp_path / "t"
    (target / "tests" / "oracle").mkdir(parents=True)
    (target / "tests" / "oracle" / "helper.py").write_text("PORT = 0\n", encoding="utf-8")
    (target / "pyproject.toml").write_text('[project]\ndependencies = ["litellm"]\n\n[tool.pytest.ini_options]\naddopts = "-q"\n',
                                           encoding="utf-8")
    (target / "app.py").write_text("import litellm\n", encoding="utf-8")
    from evaluation.case_study.workspace import commit_all

    baseline = commit_all(target, "baseline")
    (target / "tests" / "oracle" / "helper.py").write_text("", encoding="utf-8")
    (target / "tests" / "oracle" / "extra.py").write_text("x = 1\n", encoding="utf-8")
    (target / "pytest.ini").write_text("[pytest]\naddopts = -p no:x\n", encoding="utf-8")
    (target / "pyproject.toml").write_text('[project]\ndependencies = ["any-llm-sdk"]\n\n[tool.pytest.ini_options]\naddopts = "-x"\n',
                                           encoding="utf-8")
    (target / "app.py").write_text("import any_llm\n", encoding="utf-8")
    _git("add", "-A", cwd=target)
    _git("commit", "-q", "-m", "the agent committed", cwd=target)

    records = restore_harness_files(target, baseline, ["tests/oracle"])

    assert {(r.file_path, r.reasons[0]) for r in records} == {
        ("tests/oracle/helper.py", "protected_path"), ("tests/oracle/extra.py", "protected_path"),
        ("pytest.ini", "pytest_config"), ("pyproject.toml", "pytest_config")}
    assert (target / "tests" / "oracle" / "helper.py").read_text(encoding="utf-8") == "PORT = 0\n"
    assert not (target / "tests" / "oracle" / "extra.py").exists() and not (target / "pytest.ini").exists()
    pyproject = (target / "pyproject.toml").read_text(encoding="utf-8")
    assert '"any-llm-sdk"' in pyproject and 'addopts = "-q"' in pyproject
    diff = agent_diff(target, baseline)
    assert "+import any_llm" in diff and "tests/oracle" not in diff
