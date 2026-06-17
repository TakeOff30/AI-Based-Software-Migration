"""TimeMachine evaluation: SBOM adapter, outcome mapping, results JSONL."""

from evaluation.sbom_adapter import (
    build_sbom_diff_from_task,
    build_synthetic_sbom,
    extract_added_requirement_names,
    extract_source_versions,
    parse_target_versions,
)


REQUIREMENTS_PATCH = """\
diff --git a/requirements.txt b/requirements.txt
index 1111111..2222222 100644
--- a/requirements.txt
+++ b/requirements.txt
@@ -1,3 +1,3 @@
-numpy==1.26.4
-pandas==1.5.3
+numpy==2.0.0
+pandas==2.0.0
 requests==2.31.0
"""

REQUIREMENTS_DEV_PATCH = """\
diff --git a/requirements_dev.txt b/requirements_dev.txt
index aaaaaaa..bbbbbbb 100644
--- a/requirements_dev.txt
+++ b/requirements_dev.txt
@@ -1,2 +1,2 @@
-pytest==7.4.0
+pytest==8.0.0
 black==23.0.0
"""

UNRELATED_PATCH = """\
diff --git a/setup.py b/setup.py
index ccccccc..ddddddd 100644
--- a/setup.py
+++ b/setup.py
@@ -1,1 +1,1 @@
-version = "1.0"
+version = "2.0"
"""

REQUIREMENTS_ADDED_PACKAGE_PATCH = """\
diff --git a/requirements.txt b/requirements.txt
index 1111111..2222222 100644
--- a/requirements.txt
+++ b/requirements.txt
@@ -1,2 +1,3 @@
 numpy==1.26.4
 pandas==1.5.3
+scipy
"""


class TestExtractSourceVersions:
    def test_extracts_removed_pinned_deps(self):
        result = extract_source_versions(REQUIREMENTS_PATCH)
        assert result == {"numpy": "1.26.4", "pandas": "1.5.3"}
        assert "requests" not in result

    def test_ignores_requirements_dev_file(self):
        assert extract_source_versions(REQUIREMENTS_DEV_PATCH) == {}

    def test_ignores_unrelated_files(self):
        assert extract_source_versions(UNRELATED_PATCH) == {}

    def test_empty_patch(self):
        assert extract_source_versions("") == {}

    def test_multi_file_patch_merges_only_production_requirements(self):
        combined = REQUIREMENTS_PATCH + REQUIREMENTS_DEV_PATCH
        assert extract_source_versions(combined) == {"numpy": "1.26.4", "pandas": "1.5.3"}


class TestParseTargetVersions:
    def test_parses_pinned_lines(self):
        dep_versions = "numpy==2.0.0\npandas==2.0.0\nrequests==2.31.0\n"
        assert parse_target_versions(dep_versions) == {
            "numpy": "2.0.0",
            "pandas": "2.0.0",
            "requests": "2.31.0",
        }

    def test_skips_non_pinned_lines(self):
        dep_versions = "numpy>=1.0\nnumpy==2.0.0\n"
        assert parse_target_versions(dep_versions) == {"numpy": "2.0.0"}

    def test_empty_string(self):
        assert parse_target_versions("") == {}


class TestBuildSyntheticSbom:
    def test_component_fields(self):
        sbom = build_synthetic_sbom({"numpy": "1.26.4"})
        assert len(sbom.components) == 1
        component = sbom.components[0]
        assert component.name == "numpy"
        assert component.version == "1.26.4"
        assert component.purl == "pkg:pypi/numpy@1.26.4"

    def test_empty_versions_produces_empty_sbom(self):
        assert build_synthetic_sbom({}).components == []


class TestExtractAddedRequirementNames:
    def test_extracts_added_requirement_names(self):
        assert extract_added_requirement_names(REQUIREMENTS_ADDED_PACKAGE_PATCH) == {"scipy"}


class TestBuildSbomDiffFromTask:
    def test_detects_upgraded_package(self):
        task = {
            "patch": REQUIREMENTS_PATCH,
            "dependency_versions": "numpy==2.0.0\npandas==2.0.0\n",
        }
        diff = build_sbom_diff_from_task(task)
        assert "numpy" in diff.upgraded
        assert diff.upgraded["numpy"].from_version == "1.26.4"
        assert diff.upgraded["numpy"].to_version == "2.0.0"
        assert "numpy" in diff.breaking_candidates

    def test_ignores_transitive_packages_from_dependency_versions(self):
        task = {
            "patch": REQUIREMENTS_PATCH,
            "dependency_versions": "numpy==2.0.0\npandas==2.0.0\nscipy==1.12.0\n",
        }
        assert "scipy" not in build_sbom_diff_from_task(task).added

    def test_package_added_in_requirements_patch(self):
        task = {
            "patch": REQUIREMENTS_ADDED_PACKAGE_PATCH,
            "dependency_versions": "numpy==1.26.4\npandas==1.5.3\nscipy==1.12.0\n",
        }
        assert "scipy" in build_sbom_diff_from_task(task).added

    def test_requirements_dev_bump_does_not_affect_sbom_diff(self):
        combined = REQUIREMENTS_PATCH + REQUIREMENTS_DEV_PATCH
        task = {
            "patch": combined,
            "dependency_versions": "numpy==2.0.0\npandas==2.0.0\npytest==8.0.0\n",
        }
        diff = build_sbom_diff_from_task(task)
        assert "pytest" not in diff.upgraded
        assert diff.upgraded["numpy"].to_version == "2.0.0"

    def test_empty_patch_without_related_modules_is_empty(self):
        task = {"patch": "", "dependency_versions": "httpx==0.28.0\n"}
        diff = build_sbom_diff_from_task(task)
        assert diff.upgraded == {}
        assert diff.added == {}
        assert diff.removed == {}

    def test_related_modules_limits_sbom_diff_to_single_dependency(self):
        task = {
            "patch": REQUIREMENTS_PATCH,
            "dependency_versions": "numpy==2.0.0\npandas==2.0.0\n",
            "related_modules": "numpy, pandas",
        }
        diff = build_sbom_diff_from_task(task)
        assert set(diff.upgraded) == {"numpy"}
        assert diff.upgraded["numpy"].to_version == "2.0.0"
        assert diff.added == {}
        assert diff.removed == {}

    def test_builtin_related_module_uses_python_runtime_fallback(self):
        task = {
            "patch": "",
            "dependency_versions": "numpy==2.0.0\npandas==2.0.0\n",
            "related_modules": "builtin",
            "reproduction_target_version": "3.6.4",
            "migration_target_version": "3.12.11",
        }
        diff = build_sbom_diff_from_task(task)
        assert set(diff.upgraded) == {"python"}
        assert diff.upgraded["python"].from_version == "3.6.4"
        assert diff.upgraded["python"].to_version == "3.12.11"

    def test_non_mappable_related_module_falls_back_to_patch_dependencies(self):
        task = {
            "patch": REQUIREMENTS_PATCH,
            "dependency_versions": "numpy==2.0.0\npandas==2.0.0\n",
            "related_modules": "unknown-module",
        }
        diff = build_sbom_diff_from_task(task)
        assert "numpy" in diff.upgraded
        assert "pandas" in diff.upgraded



from evaluation.timemachine_runner import _apply_outcome_to_result, _prepare_task_dockerfile_text
from models import MigrationOutcome


def test_apply_outcome_success_sets_passed_and_budget_fields():
    result: dict = {"migration_succeeded": False, "passed": False}
    outcome = MigrationOutcome(
        status="success",
        tests_passed=True,
        wave=2,
        reviewer_rounds=1,
        fixer_iterations=1,
        llm_calls=42,
    )
    _apply_outcome_to_result(result, outcome)
    assert result["migration_succeeded"] is True
    assert result["passed"] is True
    assert result["pipeline_llm_calls"] == 42
    assert result["pipeline_budget_exceeded"] is None


def test_prepare_task_dockerfile_text_inserts_poetry_lock_after_mirror_source():
    dockerfile = (
        "FROM python:3.12\n"
        "RUN printf '\\n[[tool.poetry.source]]\\n' >> pyproject.toml\n"
        "RUN bash /work/setup_repo.sh\n"
    )
    prepared = _prepare_task_dockerfile_text(dockerfile)
    lines = prepared.splitlines()
    assert lines[1].startswith("RUN printf")
    assert lines[2] == (
        "RUN pip install poetry && rm -f poetry.lock && poetry lock --no-interaction"
    )
    assert lines[3] == "RUN bash /work/setup_repo.sh"


def test_prepare_task_dockerfile_text_noop_without_poetry_mirror():
    dockerfile = "FROM python:3.12\nRUN bash setup.sh\n"
    assert _prepare_task_dockerfile_text(dockerfile) == dockerfile


def test_apply_outcome_abort_sets_status_and_reason():
    result: dict = {}
    outcome = MigrationOutcome(
        status="abort",
        tests_passed=False,
        abort_reason="Tests still failing after apply.",
        wave=1,
        reviewer_rounds=0,
        fixer_iterations=2,
        llm_calls=10,
        budget_exceeded="fixer_iterations",
    )
    _apply_outcome_to_result(result, outcome)
    assert result["migration_succeeded"] is False
    assert result["passed"] is False
    assert result["pipeline_status"] == "abort"
    assert result["pipeline_budget_exceeded"] == "fixer_iterations"





from pathlib import Path

from evaluation.results_jsonl import (
    load_completed_repo_names,
    load_valid_result_dicts,
    salvage_repo_name,
)


def test_salvage_repo_name_extracts_owner_repo() -> None:
    truncated = '{"repo_name": "foo/bar", "model": "x'
    assert salvage_repo_name(truncated) == "foo/bar"


def test_load_completed_repo_names_truncated_line_counts_via_salvage(tmp_path: Path) -> None:
    path = tmp_path / "r.jsonl"
    path.write_text(
        '{"repo_name": "ok/one", "model": "m"}\n'
        '{"repo_name": "bad/two", "model": "trunc',
        encoding="utf-8",
    )
    names = load_completed_repo_names(path)
    assert names == {"ok/one", "bad/two"}


GOLD_UNIFIED = """\
--- pkg/module.py
+++ pkg/module.py
@@ -10,3 +10,3 @@
-old
+new
"""

AGENT_GIT = """\
diff --git a/pkg/module.py b/pkg/module.py
index 1111111..2222222 100644
--- a/pkg/module.py
+++ b/pkg/module.py
@@ -10,3 +10,3 @@
-old
+new
"""

AGENT_EXTRA_FILE = """\
diff --git a/pkg/module.py b/pkg/module.py
index 1111111..2222222 100644
--- a/pkg/module.py
+++ b/pkg/module.py
@@ -10,3 +10,3 @@
-old
+new
diff --git a/pkg/extra.py b/pkg/extra.py
index 1111111..2222222 100644
--- a/pkg/extra.py
+++ b/pkg/extra.py
@@ -1,1 +1,1 @@
-x
+y
"""


class TestPrecAt1DiffParsing:
    def test_git_agent_diff_matches_gold_unified_paths(self):
        from evaluation.metrics import _calc_prec, _extract_edits

        gold = _extract_edits(GOLD_UNIFIED)
        agent = _extract_edits(AGENT_GIT)
        assert "pkg/module.py" in gold
        assert "pkg/module.py" in agent
        assert _calc_prec(gold, agent) == 1.0

    def test_extra_agent_edits_lower_precision(self):
        from evaluation.metrics import _calc_prec, _extract_edits

        gold = _extract_edits(GOLD_UNIFIED)
        agent = _extract_edits(AGENT_EXTRA_FILE)
        assert 0.0 < _calc_prec(gold, agent) < 1.0

    def test_compute_prec_at_1_overall_nonzero_for_scorable_rows(self):
        from evaluation.metrics import compute_prec_at_1

        results = [
            {
                "difficulty": "Easy",
                "related_modules": "builtin",
                "gold_patch": GOLD_UNIFIED,
                "agent_diff": AGENT_GIT,
            }
        ]
        metrics = compute_prec_at_1(results)
        assert metrics["overall"] == 1.0
        assert metrics["by_difficulty"]["Easy"] == 1.0


def test_load_valid_result_dicts_skips_malformed_lines(tmp_path: Path) -> None:
    path = tmp_path / "r.jsonl"
    path.write_text(
        '{"repo_name": "a", "z": 1}\n'
        "not-json\n"
        '{"repo_name": "b", "z": 2}\n',
        encoding="utf-8",
    )
    rows = load_valid_result_dicts(path)
    assert [r["repo_name"] for r in rows] == ["a", "b"]


GOLD_PATCH = """\
--- shortbus/components.py
+++ shortbus/components.py
@@ -2,7 +2,8 @@
 import re
 import warnings
-from collections import OrderedDict, Callable
+from collections import OrderedDict
+from collections.abc import Callable
"""

GIT_AGENT_DIFF = """\
diff --git a/shortbus/components.py b/shortbus/components.py
index eb26ac3..dda4496 100644
--- a/shortbus/components.py
+++ b/shortbus/components.py
@@ -2,7 +2,8 @@
 import re
 import warnings
-from collections import OrderedDict, Callable
+from collections import OrderedDict
+from collections.abc import Callable
"""


def test_extract_edits_strips_git_path_prefix() -> None:
    from evaluation.metrics import _calc_prec, _extract_edits

    gold = _extract_edits(GOLD_PATCH)
    agent = _extract_edits(GIT_AGENT_DIFF)
    assert list(gold.keys()) == list(agent.keys()) == ["shortbus/components.py"]
    assert _calc_prec(gold, agent) == 1.0


def test_compute_prec_at_1_with_git_agent_diff() -> None:
    from evaluation.metrics import compute_prec_at_1

    results = [
        {
            "passed": True,
            "difficulty": "Easy",
            "related_modules": "builtin",
            "gold_patch": GOLD_PATCH,
            "agent_diff": GIT_AGENT_DIFF,
        }
    ]
    metrics = compute_prec_at_1(results)
    assert metrics["overall"] == 1.0
    assert metrics["by_difficulty"]["Easy"] == 1.0
    assert metrics["by_module"]["builtin"] == 1.0
