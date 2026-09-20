from evaluation.sbom_adapter import (
    build_sbom_diff_from_task,
    build_synthetic_sbom,
    extract_added_requirement_names,
    extract_source_versions,
    parse_target_versions,
)


# --- fixtures / shared test data ---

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

    def test_ignores_added_lines(self):
        result = extract_source_versions(REQUIREMENTS_PATCH)

        assert "2.0.0" not in result.values()

    def test_ignores_context_lines(self):
        # requests==2.31.0 is a context line (unchanged), must not appear
        result = extract_source_versions(REQUIREMENTS_PATCH)

        assert "requests" not in result

    def test_ignores_requirements_dev_file(self):
        result = extract_source_versions(REQUIREMENTS_DEV_PATCH)

        assert result == {}

    def test_ignores_unrelated_files(self):
        result = extract_source_versions(UNRELATED_PATCH)

        assert result == {}

    def test_empty_patch(self):
        assert extract_source_versions("") == {}

    def test_multi_file_patch_merges_only_production_requirements(self):
        combined = REQUIREMENTS_PATCH + REQUIREMENTS_DEV_PATCH
        result = extract_source_versions(combined)

        assert result == {"numpy": "1.26.4", "pandas": "1.5.3"}


class TestParseTargetVersions:
    def test_parses_pinned_lines(self):
        dep_versions = "numpy==2.0.0\npandas==2.0.0\nrequests==2.31.0\n"
        result = parse_target_versions(dep_versions)

        assert result == {"numpy": "2.0.0", "pandas": "2.0.0", "requests": "2.31.0"}

    def test_skips_blank_lines(self):
        dep_versions = "numpy==2.0.0\n\npandas==2.0.0\n"
        result = parse_target_versions(dep_versions)

        assert result == {"numpy": "2.0.0", "pandas": "2.0.0"}

    def test_skips_non_pinned_lines(self):
        dep_versions = "numpy>=1.0\nnumpy==2.0.0\n"
        result = parse_target_versions(dep_versions)

        # only the == line matches
        assert result == {"numpy": "2.0.0"}

    def test_empty_string(self):
        assert parse_target_versions("") == {}


class TestBuildSyntheticSbom:
    def test_creates_component_per_package(self):
        sbom = build_synthetic_sbom({"numpy": "1.26.4", "pandas": "1.5.3"})

        assert len(sbom.components) == 2

    def test_component_fields(self):
        sbom = build_synthetic_sbom({"numpy": "1.26.4"})
        component = sbom.components[0]

        assert component.name == "numpy"
        assert component.version == "1.26.4"
        assert component.purl == "pkg:pypi/numpy@1.26.4"

    def test_python_version_is_none(self):
        sbom = build_synthetic_sbom({"numpy": "1.26.4"})

        assert sbom.python_version is None

    def test_empty_versions_produces_empty_sbom(self):
        sbom = build_synthetic_sbom({})

        assert sbom.components == []


class TestExtractAddedRequirementNames:
    def test_extracts_added_requirement_names(self):
        result = extract_added_requirement_names(REQUIREMENTS_ADDED_PACKAGE_PATCH)

        assert result == {"scipy"}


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

    def test_major_bump_is_breaking_candidate(self):
        task = {
            "patch": REQUIREMENTS_PATCH,
            "dependency_versions": "numpy==2.0.0\npandas==2.0.0\n",
        }
        diff = build_sbom_diff_from_task(task)

        assert "numpy" in diff.breaking_candidates

    def test_package_removed_from_target(self):
        # pandas present in source but absent from target versions
        task = {
            "patch": REQUIREMENTS_PATCH,
            "dependency_versions": "numpy==2.0.0\n",
        }
        diff = build_sbom_diff_from_task(task)

        assert "pandas" in diff.removed

    def test_ignores_transitive_packages_from_dependency_versions(self):
        task = {
            "patch": REQUIREMENTS_PATCH,
            "dependency_versions": "numpy==2.0.0\npandas==2.0.0\nscipy==1.12.0\n",
        }
        diff = build_sbom_diff_from_task(task)

        assert "scipy" not in diff.added

    def test_package_added_in_requirements_patch(self):
        task = {
            "patch": REQUIREMENTS_ADDED_PACKAGE_PATCH,
            "dependency_versions": "numpy==1.26.4\npandas==1.5.3\nscipy==1.12.0\n",
        }
        diff = build_sbom_diff_from_task(task)

        assert "scipy" in diff.added

    def test_requirements_dev_bump_does_not_affect_sbom_diff(self):
        combined = REQUIREMENTS_PATCH + REQUIREMENTS_DEV_PATCH
        task = {
            "patch": combined,
            "dependency_versions": "numpy==2.0.0\npandas==2.0.0\npytest==8.0.0\n",
        }
        diff = build_sbom_diff_from_task(task)

        assert "pytest" not in diff.upgraded
        assert "numpy" in diff.upgraded
        assert diff.upgraded["numpy"].to_version == "2.0.0"

    def test_empty_patch_without_related_modules_is_empty(self):
        task = {"patch": "", "dependency_versions": "httpx==0.28.0\n"}
        diff = build_sbom_diff_from_task(task)

        assert diff.upgraded == {}
        assert diff.added == {}
        assert diff.removed == {}

    def test_every_related_module_with_a_pin_enters_the_sbom_diff(self):
        # byt3-m3/connector lists three modules and the gold patch changes all
        # three; keeping only the first hid two of the breaking changes.
        task = {
            "patch": REQUIREMENTS_PATCH,
            "dependency_versions": "numpy==2.0.0\npandas==2.0.0\nrequests==2.31.0\n",
            "related_modules": "numpy, pandas, not-pinned",
        }
        diff = build_sbom_diff_from_task(task)

        assert set(diff.upgraded) == {"numpy", "pandas"}
        assert diff.upgraded["numpy"].to_version == "2.0.0"
        assert diff.upgraded["pandas"].from_version == "1.5.3"
        assert "requests" not in diff.upgraded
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
        assert diff.added == {}
        assert diff.removed == {}

    def test_non_mappable_related_module_falls_back_to_patch_dependencies(self):
        task = {
            "patch": REQUIREMENTS_PATCH,
            "dependency_versions": "numpy==2.0.0\npandas==2.0.0\n",
            "related_modules": "unknown-module",
        }
        diff = build_sbom_diff_from_task(task)

        assert "numpy" in diff.upgraded
        assert "pandas" in diff.upgraded

    def test_related_module_given_as_import_root_resolves_to_its_distribution(self):
        # TimeMachine lists `discord`, the import root; the pin is `discord.py`.
        task = {
            "patch": "",
            "dependency_versions": "discord.py==1.7.3\naiohttp==3.7.4\n",
            "related_modules": "discord",
        }
        diff = build_sbom_diff_from_task(task)

        assert set(diff.upgraded) == {"discord.py"}
        assert diff.upgraded["discord.py"].to_version == "1.7.3"

    def test_stdlib_related_module_uses_python_runtime_fallback(self):
        task = {
            "patch": "",
            "dependency_versions": "aiohttp==3.7.4\n",
            "related_modules": "asyncio",
            "reproduction_target_version": "3.6.4",
            "migration_target_version": "3.12.11",
        }
        diff = build_sbom_diff_from_task(task)

        assert set(diff.upgraded) == {"python"}
        assert diff.upgraded["python"].to_version == "3.12.11"

    def test_builtin_alongside_a_library_keeps_both_signals(self):
        task = {
            "patch": "",
            "dependency_versions": "munch==4.0.0\n",
            "related_modules": "munch, builtin",
            "reproduction_target_version": "3.6.4",
            "migration_target_version": "3.12.11",
        }
        diff = build_sbom_diff_from_task(task)

        assert set(diff.upgraded) == {"munch", "python"}
        assert diff.upgraded["python"].to_version == "3.12.11"
