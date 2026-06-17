import os
from pathlib import Path

IMAGE_NAME = "freshbrew-maven"
DEFAULT_SOURCE_JDK = "8"
PIPELINE_REPO_ROOT = Path(os.environ.get("PIPELINE_PROJECT_ROOT", Path(__file__).resolve().parents[2]))
FRESHBREW_ROOT = PIPELINE_REPO_ROOT / "benchmark" / "freshbrew"
SOURCE_MIRROR_DIRNAME = ".agentic_source_mirror"
