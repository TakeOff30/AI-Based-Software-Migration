"""A Maven migration may not re-create the removed library: a file in its package is refused before it is written."""

from pathlib import Path

from graph.utils import _apply_patch
from models import ProposedPatch
from models.input_layer import MigrationSpec
from models.input_layer.sbom_diff import SBOMDiff


def _spec(tmp_path: Path) -> MigrationSpec:
    (tmp_path / "source").mkdir()
    (tmp_path / "target").mkdir()
    return MigrationSpec(
        migration_type="substitution", ecosystem="maven", sbom_diff=SBOMDiff(removed={"com.alibaba:fastjson": "1.2.61"}),
        source_repo_path=tmp_path / "source", target_repo_path=tmp_path / "target", test_command="mvn test", python_version="3.12",
        scan_prefixes=["com.alibaba.fastjson"], source_libraries=["com.alibaba:fastjson"],
        target_libraries=["com.fasterxml.jackson.core:jackson-databind"],
    )


def _new_file(path: str, body: str) -> ProposedPatch:
    lines = body.splitlines()
    diff = f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n" + "".join(f"+{line}\n" for line in lines)
    return ProposedPatch(file_path=path, unified_diff=diff, rationale="r", occurrence_ids=[])


def _apply(spec: MigrationSpec, patch: ProposedPatch):
    return _apply_patch(patch, spec=spec, source_root=spec.source_repo_path.resolve(), target_root=spec.target_repo_path.resolve())


def test_a_class_in_the_removed_librarys_package_is_refused(tmp_path):
    spec = _spec(tmp_path)

    by_path = _apply(spec, _new_file("core/src/main/java/com/alibaba/fastjson/JSON.java", "public class JSON {}"))
    by_package = _apply(spec, _new_file("core/src/test/java/shim/JSON.java", "package com.alibaba.fastjson;\npublic class JSON {}"))

    assert by_path.status == "rejected" and "com.alibaba.fastjson" in by_path.error
    assert by_package.status == "rejected"
    assert not (spec.target_repo_path / "core/src/main/java/com/alibaba/fastjson/JSON.java").exists()


def test_a_class_of_the_project_is_written(tmp_path):
    spec = _spec(tmp_path)

    result = _apply(spec, _new_file("core/src/main/java/org/x/JsonUtil.java", "package org.x;\npublic class JsonUtil {}"))

    assert result.status == "applied"
