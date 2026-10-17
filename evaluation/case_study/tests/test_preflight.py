"""A Maven subject's environment is checked on its tree, in its image, with its scope modules."""

import json
import subprocess
from pathlib import Path

from evaluation.case_study import preflight
from evaluation.case_study.subject import Subject

SUBJECTS = Path(__file__).resolve().parents[1] / "subjects"


def test_a_maven_subject_is_checked_on_its_tree_and_gets_its_target_root(tmp_path: Path, monkeypatch):
    subject = Subject.load(SUBJECTS / "dolphinscheduler.toml")
    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs["input"]))
        reply = {"target_roots": {"com.fasterxml.jackson.core:jackson-databind": ["com.fasterxml.jackson.databind"]}, "problems": []}
        return subprocess.CompletedProcess(command, 0, stdout="[INFO] noise\n" + json.dumps(reply) + "\n", stderr="")

    monkeypatch.setattr(preflight.subprocess, "run", fake_run)

    check = preflight.check_environment(subject, "case_study_x", tmp_path)

    assert check.ok and check.import_roots == ["com.fasterxml.jackson.databind"]
    command, script = calls[0]
    assert f"{tmp_path.resolve()}:/app" in command and "python" not in command
    assert command[-3:] == ["com.fasterxml.jackson.core:jackson-databind", "com.alibaba:fastjson", ",".join(subject.migration.scope)]
    assert "dependency:tree" in script
