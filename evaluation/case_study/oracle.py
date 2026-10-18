"""The oracle, and the test results the harness scores, read from junit XML.

The oracle (`build.oracle_dir`) never enters the agent's tree. `stage_support` copies it, with the
guard and the generic run scripts, into the image's build context (`case_study_support/`), and the
subject's Dockerfile copies that folder to /opt/case_study. The harness runs it as its own pytest
process and checks that it collected exactly the node ids in `node_ids.txt`.

Regressions are judged against `ReferenceTests`: the suite's node ids that passed on the untouched
environment (base commit, source library installed), minus the test files that reference a source
library there. Tests that mock the outgoing library may be rewritten, but they do not count.
"""

from __future__ import annotations

import json
import re
import shutil
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Literal

from pydantic import BaseModel, Field

from utils.source_paths import SOURCE_SUFFIX, excluded_dir_names, is_test_source_file

from .subject import Subject

SUPPORT_DIR = Path(__file__).parent / "oracle_support"
#: Folder in the image's build context; the subject Dockerfile does `COPY case_study_support/ /opt/case_study/`.
CONTEXT_FOLDER = "case_study_support"
NODE_IDS_FILE = "node_ids.txt"
SUITE_JUNIT = "suite.xml"
ORACLE_JUNIT = "oracle.xml"
_GENERIC_SCRIPTS = ("offline_env.sh", "run_oracle.sh", "run_tests.sh")
_GUARD_FILES = ("case_study_env.py", "case_study_oracle_guard.py")
#: A Maven oracle is a Maven project run by `maven/run_oracle.sh`; its guard is one of its own tests.
_MAVEN_SCRIPTS = ("run_oracle.sh", "merge_junit.sh", "sum_surefire.sh")
_JAVA_TEST_ROOT = "src/test/java/"

Outcome = Literal["passed", "failed", "error", "skipped"]
_SEVERITY: dict[str, int] = {"passed": 0, "skipped": 1, "failed": 2, "error": 3}


def environment_spec(subject: Subject) -> dict[str, list[str]]:
    """What the preflight and the oracle guard check: target installed, source gone (substitutions only)."""
    migration = subject.migration
    if migration.migration_type != "substitution":
        return {"target_distributions": [], "source_distributions": [], "source_import_roots": []}
    return {
        "target_distributions": list(migration.target_libraries),
        "source_distributions": list(migration.source_libraries),
        "source_import_roots": list(migration.outgoing),
    }


def stage_support(subject: Subject, context_dir: Path) -> Path:
    """Write `case_study_support/` into a build context: run scripts, and the oracle with its guard."""
    staged = context_dir / CONTEXT_FOLDER
    shutil.rmtree(staged, ignore_errors=True)
    staged.mkdir(parents=True)
    maven = subject.ecosystem == "maven"
    for name in _GENERIC_SCRIPTS:
        shutil.copy(SUPPORT_DIR / name, staged / name)
    if maven:
        for name in _MAVEN_SCRIPTS:
            shutil.copy(SUPPORT_DIR / "maven" / name, staged / name)
    if subject.build.oracle_dir is not None:
        oracle = staged / "oracle"
        shutil.copytree(subject.build.oracle_dir, oracle, ignore=shutil.ignore_patterns("__pycache__", "target"))
        for name in () if maven else _GUARD_FILES:
            shutil.copy(SUPPORT_DIR / name, oracle / name)
        (oracle / "guard.json").write_text(json.dumps(environment_spec(subject), indent=2), encoding="utf-8")
    return staged


def expected_node_ids(subject: Subject) -> list[str]:
    if subject.build.oracle_dir is None:
        return []
    text = (subject.build.oracle_dir / NODE_IDS_FILE).read_text(encoding="utf-8")
    return [line.strip() for line in text.splitlines() if line.strip() and not line.startswith("#")]


# --- junit ------------------------------------------------------------------------------------


class TestOutcomes(BaseModel):
    __test__ = False

    #: Node id (`tests/clients/test_lm.py::TestLM::test_call[a]`) -> worst outcome seen for it.
    outcomes: dict[str, Outcome] = Field(default_factory=dict)
    #: Modules pytest could not import or collect.
    collection_errors: list[str] = Field(default_factory=list)

    def count(self, outcome: str) -> int:
        return sum(1 for value in self.outcomes.values() if value == outcome)


def read_junit(path: Path, test_files: Iterable[str]) -> TestOutcomes | None:
    """Outcomes per node id from a pytest or Surefire junit file; None when the run wrote none.

    junit keeps only a dotted `classname`; `test_files` (paths relative to the test root) tell
    which part of it is the module and which the class. A Java file's module is its class name,
    read from the path below `src/test/java/`, so each Maven module's tests keep their own path.
    """
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return None
    modules = {_module_name(file): file for file in test_files}
    result = TestOutcomes()
    for case in root.iter("testcase"):
        classname, name = case.get("classname") or "", case.get("name") or ""
        kinds = {child.tag for child in case}
        outcome = "error" if "error" in kinds else "failed" if "failure" in kinds else "skipped" if "skipped" in kinds else "passed"
        if not classname:
            if outcome in ("error", "failed"):  # a module-level skip is written the same way
                result.collection_errors.append(name)
            continue
        node_id = "::".join([*_file_and_classes(classname.replace("$", "."), modules), name])
        previous = result.outcomes.get(node_id)
        if previous is None or _SEVERITY[outcome] > _SEVERITY[previous]:
            result.outcomes[node_id] = outcome  # type: ignore[assignment]
    return result


def _module_name(file: str) -> str:
    if file.endswith(".java"):
        return file[: -len(".java")].rsplit(_JAVA_TEST_ROOT, 1)[-1].replace("/", ".")
    return file[: -len(".py")].replace("/", ".")


def _file_and_classes(classname: str, modules: dict[str, str]) -> list[str]:
    parts = classname.split(".")
    for end in range(len(parts), 0, -1):
        module = ".".join(parts[:end])
        if module in modules:
            return [modules[module], *parts[end:]]
    return ["/".join(parts) + ".py"]


def test_files(root: Path, ecosystem: str = "pypi") -> list[str]:
    """Test source files under `root`, relative to it."""
    excluded = excluded_dir_names(ecosystem)
    return sorted(
        path.relative_to(root).as_posix()
        for path in root.rglob(f"*{SOURCE_SUFFIX[ecosystem]}")
        if not set(path.relative_to(root).parts) & excluded and is_test_source_file(path.relative_to(root), ecosystem)
    )


def files_referencing(root: Path, files: Iterable[str], names: Iterable[str]) -> list[str]:
    """The files whose text mentions any of `names` as a word (an import, a patch target string)."""
    pattern = re.compile(r"\b(" + "|".join(re.escape(n) for n in names) + r")\b")
    return sorted(f for f in files if pattern.search((root / f).read_text(encoding="utf-8", errors="replace")))


# --- the oracle score ---------------------------------------------------------------------------


class OracleScore(BaseModel):
    expected: int
    passed: int = 0
    #: The run collected exactly the expected node ids: none missing, none added.
    collected_exactly: bool = False
    missing: list[str] = Field(default_factory=list)
    unexpected: list[str] = Field(default_factory=list)
    #: Expected node ids that did not pass (failed, error, skipped or missing).
    not_passed: list[str] = Field(default_factory=list)
    #: False when the oracle run wrote no junit file (it crashed or timed out).
    ran: bool = False

    @property
    def all_passed(self) -> bool:
        return self.ran and self.collected_exactly and self.expected > 0 and self.passed == self.expected


def score_oracle(outcomes: TestOutcomes | None, expected: list[str]) -> OracleScore:
    if outcomes is None:
        return OracleScore(expected=len(expected), missing=list(expected), not_passed=list(expected))
    collected = set(outcomes.outcomes)
    missing = sorted(set(expected) - collected)
    unexpected = sorted(collected - set(expected)) + [f"collection error: {m}" for m in outcomes.collection_errors]
    passed = [node for node in expected if outcomes.outcomes.get(node) == "passed"]
    return OracleScore(
        expected=len(expected),
        passed=len(passed),
        collected_exactly=not missing and not unexpected,
        missing=missing,
        unexpected=unexpected,
        not_passed=[node for node in expected if outcomes.outcomes.get(node) != "passed"],
        ran=True,
    )


# --- the reference run and regressions ----------------------------------------------------------


class ReferenceTests(BaseModel):
    """The project's suite on the untouched environment: what must keep passing."""

    subject_id: str
    #: `Subject.reference_key()` of the inputs this was measured from.
    inputs_sha256: str
    measured_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    counts: dict[str, int] = Field(default_factory=dict)
    #: Test files (relative to `build.test_root`) that reference a source library on the untouched tree.
    source_touching_files: list[str] = Field(default_factory=list)
    #: Passed node ids whose test reaches a source library on the untouched tree (`source_reach`).
    source_touching_tests: list[str]
    passed: list[str] = Field(default_factory=list)

    def regression_set(self) -> list[str]:
        """Passed node ids that do not reach a source library: the tests that must still pass."""
        touching = set(self.source_touching_tests)
        return [node for node in self.passed if node not in touching]

    def write(self, path: Path) -> None:
        path.write_text(self.model_dump_json(indent=1), encoding="utf-8")

    @classmethod
    def read(cls, path: Path) -> "ReferenceTests":
        return cls.model_validate_json(path.read_text(encoding="utf-8"))


def regressions(reference: ReferenceTests | None, final: TestOutcomes | None) -> list[str] | None:
    """Node ids of the regression set that no longer pass; None when either side is unknown."""
    if reference is None or final is None:
        return None
    return [node for node in reference.regression_set() if final.outcomes.get(node) != "passed"]
