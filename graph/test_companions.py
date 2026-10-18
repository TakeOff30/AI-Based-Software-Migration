"""Packages the tests import that stop working when the migration removes a package.

`responses` mocks `requests`; once `requests` is removed, every `responses`
use in the tests is test harness to migrate too, although the CodeQL scan of
`requests` never sees it. A package is a companion when its own metadata
requires a removed distribution unconditionally. Only removals count: in a
version upgrade the dependency stays installed and its dependents keep working.

For a substitution a removed distribution counts when it is a replaced library, or when the
test environment no longer has it. dspy: `packaging` left the runtime SBOM with litellm, yet
pytest needs it and it stays installed; counting it made pytest a companion and put 404
`pytest.*` rows (84k characters) into every fixer call. Test runners and files under the
protected test paths are never read.
"""

from __future__ import annotations

import ast
import logging
import sys
import warnings
from pathlib import Path
from typing import Protocol

import httpx
from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name

from models import TestCompanion
from models.input_layer import MigrationSpec
from utils.code_retrieval import distribution_for, import_name_for
from utils.source_paths import SOURCE_SUFFIX, is_protected, is_test_source_file

logger = logging.getLogger(__name__)

_PYPI_JSON = "https://pypi.org/pypi/{name}/json"
#: Import roots of test runners: they run the tests whatever library the code uses.
TEST_RUNNERS = frozenset({"pytest", "_pytest", "pluggy", "py", "nose", "nose2", "unittest"})


class DependencyMetadata(Protocol):
    def requirements(self, distribution: str) -> set[str] | None:
        """Canonical names a distribution always requires; None when its metadata is unavailable."""


def unconditional_requirements(requires_dist: list[str]) -> set[str]:
    """Names from ``Requires-Dist`` lines, minus those that only apply to an extra."""
    names: set[str] = set()
    for line in requires_dist:
        try:
            requirement = Requirement(line)
        except InvalidRequirement:
            continue
        if requirement.marker is not None and "extra" in str(requirement.marker):
            continue
        names.add(canonicalize_name(requirement.name))
    return names


class PyPIDependencyMetadata:
    """``Requires-Dist`` of the latest release from the PyPI JSON API, cached per distribution."""

    def __init__(self, timeout_seconds: float = 15.0) -> None:
        self._timeout = timeout_seconds
        self._cache: dict[str, set[str] | None] = {}

    def requirements(self, distribution: str) -> set[str] | None:
        if distribution not in self._cache:
            self._cache[distribution] = self._fetch(distribution)
        return self._cache[distribution]

    def _fetch(self, distribution: str) -> set[str] | None:
        try:
            response = httpx.get(_PYPI_JSON.format(name=distribution), timeout=self._timeout, follow_redirects=True)
            if response.status_code == 404:
                return None
            response.raise_for_status()
            return unconditional_requirements(response.json()["info"].get("requires_dist") or [])
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            logger.warning("No PyPI metadata for %s: %s", distribution, exc)
            return None


class TestCompanionFinder:
    __test__ = False

    def __init__(self, metadata: DependencyMetadata) -> None:
        self._metadata = metadata

    def find(self, spec: MigrationSpec, installed: set[str] | None = None) -> list[TestCompanion]:
        """`installed`: canonical names of the distributions in the test environment, when known."""
        removed = _removed_distributions(spec, installed)
        if not removed or spec.ecosystem != "pypi":
            return []
        root = Path(spec.target_repo_path).resolve()
        excluded = _local_modules(root, spec.ecosystem) | set(sys.stdlib_module_names) | TEST_RUNNERS | {
            import_name_for(d) for d in removed
        }
        companions: list[TestCompanion] = []
        test_roots = _test_import_roots(root, spec.ecosystem, spec.protected_test_paths)
        for import_root in sorted(test_roots - excluded):
            distribution = distribution_for(import_root)
            required = self._metadata.requirements(distribution)
            if required and required & removed:
                companions.append(
                    TestCompanion(import_root=import_root, distribution=distribution, depends_on=sorted(required & removed))
                )
        return companions


def _removed_distributions(spec: MigrationSpec, installed: set[str] | None) -> set[str]:
    removed = {canonicalize_name(name) for name in spec.sbom_diff.removed}
    if spec.migration_type != "substitution":
        return removed
    absent = removed - {canonicalize_name(name) for name in installed} if installed is not None else set()
    return absent | {canonicalize_name(name) for name in spec.source_libraries}


def _source_files(root: Path, ecosystem: str) -> list[Path]:
    return [p.relative_to(root) for p in root.rglob(f"*{SOURCE_SUFFIX[ecosystem]}") if p.is_file()]


def _local_modules(root: Path, ecosystem: str) -> set[str]:
    """Every module and package name the repository defines itself."""
    names: set[str] = set()
    for relative in _source_files(root, ecosystem):
        names.add(relative.stem)
        names.update(relative.parts[:-1])
    return names


def _test_import_roots(root: Path, ecosystem: str, protected: list[str]) -> set[str]:
    roots: set[str] = set()
    for relative in _source_files(root, ecosystem):
        if not is_test_source_file(relative, ecosystem) or is_protected(relative.as_posix(), protected):
            continue
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", SyntaxWarning)  # invalid escapes in the repo's own strings
                tree = ast.parse((root / relative).read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                roots.add(node.module.split(".")[0])
    return roots
