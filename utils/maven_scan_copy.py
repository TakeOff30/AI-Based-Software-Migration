"""The copy of a Maven tree that CodeQL indexes.

CodeQL indexes Java without compiling it (`--build-mode=none`), and resolves a call to a library only
when Maven can download that library for the project. A substitution's setup removes the outgoing
library from the poms before the migration starts, so on the tree under migration every call to it is
unresolved and no query finds it. The copy declares the removed libraries again in the root pom, which
every module inherits, so their calls resolve while the tree itself stays as the agent left it. The
copy also drops the Maven wrapper: CodeQL prefers `./mvnw`, which downloads Maven from Maven Central
and ignores the mirror in the harness's settings.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Iterable, Mapping

from candidate_retrieval.codeql_analysis import CodeQLAnalyzer
from candidate_retrieval.ecosystems import Ecosystem

_IGNORED_NAMES = {".git", ".mvn", "mvnw", "mvnw.cmd"}
_COMMENT = re.compile(r"<!--.*?-->", re.S)
_NESTED = re.compile(r"<(dependencyManagement|build|profiles|reporting)\b.*?</\1>", re.S)
_OWN_DEPENDENCIES = re.compile(r"<dependencies\s*>")
_EMPTY_DEPENDENCIES = re.compile(r"<dependencies\s*/>")


def _ignored(directory: str, names: list[str]) -> set[str]:
    """Git, the wrapper, and a module's build output (`target` next to its pom, not a package named so)."""
    build_output = {"target"} if "pom.xml" in names else set()
    return {name for name in names if name in _IGNORED_NAMES or name in build_output}


def _masked(pom: str) -> str:
    """The pom with comments and nested sections blanked out, at the same offsets."""
    blank = lambda match: " " * len(match.group(0))  # noqa: E731
    return _NESTED.sub(blank, _COMMENT.sub(blank, pom))


def add_dependencies(pom: str, libraries: Mapping[str, str]) -> str:
    """`pom` with each `group:artifact` -> version declared in the project's own `<dependencies>`."""
    entries = "".join(
        f"\n    <dependency><groupId>{name.split(':', 1)[0]}</groupId><artifactId>{name.split(':', 1)[1]}</artifactId>"
        f"<version>{version}</version></dependency>"
        for name, version in sorted(libraries.items())
    )
    masked = _masked(pom)
    if match := _OWN_DEPENDENCIES.search(masked):
        return pom[: match.end()] + entries + pom[match.end():]
    if match := _EMPTY_DEPENDENCIES.search(masked):
        return pom[: match.start()] + f"<dependencies>{entries}\n  </dependencies>" + pom[match.end():]
    end = masked.rindex("</project>")
    return pom[:end] + f"  <dependencies>{entries}\n  </dependencies>\n" + pom[end:]


def prepare_scan_copy(tree: Path, libraries: Mapping[str, str], destination: Path) -> Path:
    """A fresh copy of `tree` at `destination` whose root pom also declares `libraries`."""
    shutil.rmtree(destination, ignore_errors=True)
    shutil.copytree(tree, destination, ignore=_ignored, symlinks=True)
    pom = destination / "pom.xml"
    if libraries and pom.exists():
        pom.write_text(add_dependencies(pom.read_text(encoding="utf-8"), libraries), encoding="utf-8")
    return destination


def restore_paths(rows: Iterable[dict[str, str]], copy: Path, tree: Path) -> list[dict[str, str]]:
    """CodeQL rows with file paths in the copy moved back onto `tree`."""
    copy_root, tree_root = str(copy.resolve()), tree.resolve()
    restored = []
    for row in rows:
        path = row.get("filePath") or ""
        resolved = str(Path(path).resolve()) if path else ""
        if resolved.startswith(copy_root + "/"):
            row = {**row, "filePath": str(tree_root / resolved[len(copy_root) + 1:])}
        restored.append(row)
    return restored


class ResolvingCodeQLAnalyzer(CodeQLAnalyzer):
    """A `CodeQLAnalyzer` that indexes a Maven tree through its scan copy; other ecosystems as they are."""

    def __init__(self, ecosystem: Ecosystem, *, output_dir: Path | str, removed_libraries: Mapping[str, str] | None = None):
        super().__init__(ecosystem, output_dir=output_dir)
        self._removed = dict(removed_libraries or {})
        self._copy: tuple[Path, Path] | None = None

    def create_database(self, repo_path: str | Path) -> str:
        if self._ecosystem.name != "maven":
            return super().create_database(repo_path)
        tree = Path(repo_path)
        copy = prepare_scan_copy(tree, self._removed, self.output_dir / "scan_tree")
        self._copy = (copy, tree)
        return super().create_database(copy)

    def query(self, prefixes: list[str], db_path: str, *, label: str) -> list[dict[str, str]]:
        rows = super().query(prefixes, db_path, label=label)
        return restore_paths(rows, *self._copy) if self._copy else rows
