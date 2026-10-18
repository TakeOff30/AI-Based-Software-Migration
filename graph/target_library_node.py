"""Read the substitution's target libraries out of the test environment before the orchestrator starts.

```
substitution only (a version migration is left as it was):
    environment = spec.environment_image (docker) | spec.python_executable | none -> note, stop
    inspect each target library in it                     # tools/target_inspection.py
    per library: save the full surface to a file, keep roots and two listings on the board
    register the copied files as the read-only view for this repository
```
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from models import Blackboard, MigrationSpec
from models.research import TargetLibrary
from tools.installed_packages import register_installed_packages
from tools.target_inspection import environment_for, inspect_target_libraries
from utils import log_pipeline_section, log_write

#: Characters of surface listing in the fixer task (resent on every fixer call) and in the
#: orchestrator's first message.
FIXER_LISTING_CHARS = 6000
ORCHESTRATOR_LISTING_CHARS = 2500


class TargetInspectionError(RuntimeError):
    """The spec requires the target libraries to be read, and reading them failed."""


def target_library_workdir(spec: MigrationSpec) -> Path:
    """Scratch folder for one repository's inspection, beside the repository so no scan or diff sees it.

    Not under the system temp folder: the inspection mounts it into a container, and when the pipeline
    itself runs in a container (the case study) the Docker daemon resolves the path on the host, where
    only the repository's folder is shared.
    """
    target = Path(spec.target_repo_path).resolve()
    return target.parent / f".{target.name}.target_libraries"


def target_library_node(state: dict[str, Any]) -> dict[str, Any]:
    board = Blackboard.model_validate(state["blackboard"])
    spec = board.spec
    if spec.migration_type != "substitution":
        return {}
    log_pipeline_section("target_library", phase="start")
    environment = environment_for(spec)
    if environment is None:
        board.target_inspection_note = (
            "The target libraries were not inspected: no environment_image or python_executable names "
            "the test environment."
        )
        log_write(f"  [target_library] {board.target_inspection_note}")
        log_pipeline_section("target_library", phase="end")
        return {"blackboard": board.model_dump(mode="json")}

    versions: dict[str, str | None] = {name: None for name in spec.target_libraries}
    versions.update(spec.target_library_versions())
    workdir = target_library_workdir(spec)
    inspection = inspect_target_libraries(environment, versions, workdir)
    libraries = []
    for surface in inspection.surfaces:
        surface_file = workdir / "surfaces" / f"{surface.distribution}.json"
        surface.save(surface_file)
        libraries.append(
            TargetLibrary(
                distribution=surface.distribution,
                requested_version=surface.requested_version,
                installed_version=surface.installed_version,
                import_roots=surface.import_roots,
                listing=surface.prompt_listing(FIXER_LISTING_CHARS),
                summary=surface.prompt_listing(ORCHESTRATOR_LISTING_CHARS),
                surface_file=str(surface_file),
            )
        )
        log_write(
            f"  [target_library] {surface.distribution} {surface.installed_version}: import "
            f"{', '.join(surface.import_roots)} ({len(surface.kinds)} names)"
        )
    board.target_libraries = libraries
    board.installed_distributions = inspection.installed
    board.target_packages_dir = str(inspection.packages_dir) if inspection.packages_dir else None
    notes = []
    if inspection.missing:
        notes.append(f"Not installed in the test environment: {', '.join(inspection.missing)}.")
    if inspection.error:
        notes.append(f"Inspection failed: {inspection.error}")
    board.target_inspection_note = " ".join(notes) or None
    if spec.require_target_inspection and (inspection.error or inspection.missing or not inspection.surfaces):
        raise TargetInspectionError(board.target_inspection_note or "no target library surface was read")
    if board.target_inspection_note:
        log_write(f"  [target_library] WARNING  {board.target_inspection_note}")
    register_installed_packages(spec.target_repo_path, inspection.packages_dir)
    log_pipeline_section("target_library", phase="end")
    return {"blackboard": board.model_dump(mode="json")}
