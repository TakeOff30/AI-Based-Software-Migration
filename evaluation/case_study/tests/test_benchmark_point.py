from pathlib import Path

from evaluation.case_study.benchmark_point import write_subject
from evaluation.case_study.subject import Subject

TASK = {
    "repo_name": "Acme/Tool-Kit",
    "repo_url": "https://github.com/Acme/Tool-Kit",
    "commit_hash": "abc",
    "dockerfile": "FROM python:3.12\nWORKDIR /app\nCOPY Acme__Tool-Kit /app\nCMD pytest\n",
    "patch": "--- requirements.txt\n+++ requirements.txt\n@@ -1 +1 @@\n-numpy==1.20.0\n+numpy\n",
    "test_patch": "",
    "dependency_versions": "numpy==2.0.0\n",
    "related_modules": "numpy",
    "difficulty": "Easy",
}


def test_generated_subject_loads_and_points_at_its_assets(tmp_path: Path) -> None:
    path = write_subject(TASK, tmp_path)
    subject = Subject.load(path)

    assert subject.id == "bench_acme_tool_kit"
    assert subject.checkout_name == "Acme__Tool-Kit"
    assert subject.migration.outgoing == ["numpy"]
    assert subject.build.dockerfile.exists() and subject.build.test_command == ""
    assert [p.name for p in subject.build.setup_patches] == ["patch.diff"]
    assert subject.sbom_diff().upgraded["numpy"].to_version == "2.0.0"
