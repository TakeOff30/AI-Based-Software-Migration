"""A Maven tree is scanned through a copy that still declares the removed libraries, so CodeQL resolves their calls."""

import xml.etree.ElementTree as ET
from pathlib import Path

from utils.maven_scan_copy import add_dependencies, prepare_scan_copy, restore_paths

NS = {"m": "http://maven.apache.org/POM/4.0.0"}
POM_HEAD = '<project xmlns="http://maven.apache.org/POM/4.0.0">\n  <modelVersion>4.0.0</modelVersion>\n'


def _top_level_dependencies(pom: str) -> list[str]:
    root = ET.fromstring(pom)
    return [f"{d.findtext('m:groupId', namespaces=NS)}:{d.findtext('m:artifactId', namespaces=NS)}:"
            f"{d.findtext('m:version', namespaces=NS)}" for d in root.findall("m:dependencies/m:dependency", NS)]


def test_the_removed_library_joins_the_projects_own_dependencies_not_the_managed_ones():
    pom = POM_HEAD + """  <dependencyManagement><dependencies>
    <dependency><groupId>x</groupId><artifactId>managed</artifactId><version>1</version></dependency>
  </dependencies></dependencyManagement>
  <!-- <dependencies> in a comment -->
  <dependencies>
    <dependency><groupId>x</groupId><artifactId>direct</artifactId><version>2</version></dependency>
  </dependencies>
  <build><plugins><plugin><dependencies></dependencies></plugin></plugins></build>
</project>
"""
    patched = add_dependencies(pom, {"com.alibaba:fastjson": "1.2.61"})

    assert _top_level_dependencies(patched) == ["com.alibaba:fastjson:1.2.61", "x:direct:2"]
    assert len(ET.fromstring(patched).findall("m:dependencyManagement/m:dependencies/m:dependency", NS)) == 1


def test_a_pom_without_its_own_dependencies_gets_a_block():
    pom = POM_HEAD + "  <dependencyManagement><dependencies/></dependencyManagement>\n</project>\n"

    assert _top_level_dependencies(add_dependencies(pom, {"com.alibaba:fastjson": "1.2.61"})) == [
        "com.alibaba:fastjson:1.2.61"]


def test_the_copy_drops_build_output_git_and_the_wrapper_and_paths_map_back(tmp_path: Path):
    tree = tmp_path / "tree"
    (tree / "core" / "src" / "main" / "java").mkdir(parents=True)
    (tree / "core" / "target").mkdir()
    (tree / ".git").mkdir()
    (tree / ".mvn" / "wrapper").mkdir(parents=True)
    (tree / "pom.xml").write_text(POM_HEAD + "</project>\n", encoding="utf-8")
    (tree / "mvnw").write_text("#!/bin/sh\n", encoding="utf-8")
    (tree / "core" / "pom.xml").write_text(POM_HEAD + "</project>\n", encoding="utf-8")
    (tree / "core" / "src" / "main" / "java" / "target").mkdir()
    (tree / "core" / "src" / "main" / "java" / "A.java").write_text("class A {}\n", encoding="utf-8")
    (tree / "core" / "target" / "A.class").write_text("", encoding="utf-8")

    copy = prepare_scan_copy(tree, {"com.alibaba:fastjson": "1.2.61"}, tmp_path / "scan")

    assert (copy / "core" / "src" / "main" / "java" / "A.java").exists()
    assert (copy / "core" / "src" / "main" / "java" / "target").is_dir()
    assert not any((copy / name).exists() for name in ("mvnw", ".mvn", ".git", "core/target"))
    assert "fastjson" in (copy / "pom.xml").read_text(encoding="utf-8")
    assert "fastjson" not in (tree / "pom.xml").read_text(encoding="utf-8")
    rows = [{"filePath": str(copy / "core/src/main/java/A.java"), "startLine": "1"}, {"filePath": "/elsewhere/B.java"}]
    assert restore_paths(rows, copy, tree) == [
        {"filePath": str(tree.resolve() / "core/src/main/java/A.java"), "startLine": "1"}, {"filePath": "/elsewhere/B.java"}]
