"""Docker-based environment checks for FreshBrew runs (no host JDK required)."""

from __future__ import annotations

import sys

from evaluation.freshbrew.constants import FRESHBREW_ROOT
from evaluation.freshbrew.docker_utils import docker_available, image_exists, image_tag

if str(FRESHBREW_ROOT) not in sys.path:
    sys.path.insert(0, str(FRESHBREW_ROOT))


class DockerEnvironmentValidator:
    """Validate Docker and the per-JDK FreshBrew Maven image instead of host JDKs."""

    def validate(self, jdk_version: int = 17) -> bool:
        if not docker_available():
            print("Error: docker is not installed or not found in PATH.")
            return False
        if not image_exists(jdk_version):
            print(
                f"Error: Docker image {image_tag(jdk_version)} not found. "
                f"Build it with: docker build --build-arg JDK_VERSION={jdk_version} "
                f"-t {image_tag(jdk_version)} -f evaluation/freshbrew/Dockerfile ."
            )
            return False
        print(f"Environment validation successful: Docker and {image_tag(jdk_version)} are available.")
        return True
