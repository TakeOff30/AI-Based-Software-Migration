import subprocess

from candidate_retrieval.ecosystems import PackageRef, PyPIEcosystem
from candidate_retrieval.main import recorded_codeql_rows
from candidate_retrieval.snapshot import SnapshotMode, SnapshotStore

ROWS = [{"filePath": "/repo/app.py", "startLine": "1", "endLine": "1", "memberName": "safe_load"}]
PYYAML = PackageRef("pypi", "pyyaml", "5.4")


class CountingAnalyzer:
    def __init__(self):
        self.calls = 0

    def analyse(self, repo, prefixes, *, label):
        self.calls += 1
        return ROWS


def committed_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("import yaml\n")
    for args in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True)
    return repo


def store(tmp_path, mode):
    return SnapshotStore(root=tmp_path / "store", snapshot_id="s1", mode=mode)


def test_replay_serves_the_recorded_rows_without_running_codeql(tmp_path):
    repo = committed_repo(tmp_path)
    analyzer = CountingAnalyzer()

    recorded = recorded_codeql_rows(analyzer, PyPIEcosystem(), PYYAML, repo, store(tmp_path, SnapshotMode.RECORD))
    replayed = recorded_codeql_rows(analyzer, PyPIEcosystem(), PYYAML, repo, store(tmp_path, SnapshotMode.REPLAY))

    assert recorded == replayed == ROWS
    assert analyzer.calls == 1


def test_a_repo_with_uncommitted_changes_is_analysed_and_not_recorded(tmp_path):
    repo = committed_repo(tmp_path)
    (repo / "app.py").write_text("import yaml\nyaml.load\n")
    analyzer = CountingAnalyzer()
    record = store(tmp_path, SnapshotMode.RECORD)

    assert recorded_codeql_rows(analyzer, PyPIEcosystem(), PYYAML, repo, record) == ROWS
    assert analyzer.calls == 1
    assert record.content_hashes() == {}
