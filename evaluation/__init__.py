from evaluation.sbom_adapter import (
    extract_source_versions,
    parse_target_versions,
    build_synthetic_sbom,
    build_sbom_diff_from_task,
)
from evaluation.task_loader import (
    load_tasks,
    prepare_task_repo,
    build_task_dockerfile,
)
