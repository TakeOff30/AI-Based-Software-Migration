import json
import os
from pathlib import Path

from models.input_layer import MigrationSpec, SBOM, SBOMDiff

WORKSPACE = Path(__file__).parent.parent.parent
SOURCE_REPO = WORKSPACE / "realWorld-DjangoRestFramework"
TARGET_REPO = WORKSPACE / "migration_output"
RESOURCES = Path(__file__).parent.parent / "resources"


def build_migration_spec() -> MigrationSpec:
    source_sbom = SBOM.from_cyclonedx_json(RESOURCES / "sbom-source.json")
    target_sbom = SBOM.from_cyclonedx_json(RESOURCES / "sbom-target.json")
    sbom_diff = SBOMDiff.compute(source_sbom, target_sbom)

    return MigrationSpec(
        migration_type="version",
        library_name="djangorestframework",
        # source_sbom=source_sbom,
        # target_sbom=target_sbom,
        sbom_diff=sbom_diff,
        source_repo_path=SOURCE_REPO,
        target_repo_path=TARGET_REPO,
        test_command="python manage.py test",
        python_version=os.getenv("PYTHON_VERSION", "3.10"),
        max_retries=5,
    )


def build_user_prompt(spec: MigrationSpec) -> str:
    diff_summary = {
        "upgraded": {
            pkg: {"from": ch.from_version, "to": ch.to_version}
            for pkg, ch in spec.sbom_diff.upgraded.items()
        },
        "breaking_candidates": spec.sbom_diff.breaking_candidates,
    }

    return f"""
        You are running the software migration pipeline.

        ## Migration task
        - Source repository containing the original code: {spec.source_repo_path}
        - Target repository in which to write the migrated files: {spec.target_repo_path}
        - Test command: `{spec.test_command}` (run from the repository root)
        - Max retries: {spec.max_retries}

        ## Packages that changed (breaking candidates)
        {json.dumps(diff_summary, indent=2)}

        ## Instructions
        1. Scan `{spec.target_repo_path}` and identify every file that could be affected by breaking changes and that needs to be migrated.
        2. Produce a MigrationPlan with patched file content for each affected file.
        3. Apply patches, then run the test suite. Retry up to {spec.max_retries} times if tests fail.
        4. Write MIGRATION_REPORT.md to `{spec.target_repo_path}`.
        """.strip()
