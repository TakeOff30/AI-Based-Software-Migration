import os
import shutil
import subprocess
from pathlib import Path

from evaluation.freshbrew.constants import IMAGE_NAME


def image_tag(jdk_version: str | int) -> str:
    return f"{IMAGE_NAME}:{jdk_version}"


def m2_cache_path() -> Path:
    return Path.home() / ".m2"


def host_bind_mount_path(container_path: Path) -> Path:
    """
    Map a path inside the orchestrator container to the host path Docker bind-mounts expect.

    When running via Compose, ``PIPELINE_PROJECT_ROOT=/app`` inside the container mirrors
    ``HOST_PROJECT_ROOT`` on the host (same pattern as TimeMachine evaluation).
    """
    resolved = container_path.resolve()
    host_root = os.environ.get("HOST_PROJECT_ROOT", "").strip()
    if not host_root:
        return resolved
    container_root = Path(os.environ.get("PIPELINE_PROJECT_ROOT", "/app")).resolve()
    try:
        relative = resolved.relative_to(container_root)
    except ValueError:
        return resolved
    return (Path(host_root).resolve() / relative).resolve()


def _docker_user_args() -> list[str]:
    """Run Maven containers as the pipeline user when UID/GID are configured."""
    uid = os.environ.get("PIPELINE_UID", "").strip()
    gid = os.environ.get("PIPELINE_GID", "").strip()
    if uid and gid and uid != "0":
        return ["--user", f"{uid}:{gid}"]
    return []


def _m2_volume_mount() -> str:
    named_volume = os.environ.get("FRESHBREW_M2_DOCKER_VOLUME", "").strip()
    if named_volume:
        return f"{named_volume}:/root/.m2"
    cache_host = host_bind_mount_path(m2_cache_path())
    cache_host.mkdir(parents=True, exist_ok=True)
    return f"{cache_host}:/root/.m2"


def docker_available() -> bool:
    return shutil.which("docker") is not None


def image_exists(jdk_version: str | int) -> bool:
    proc = subprocess.run(
        ["docker", "image", "inspect", image_tag(jdk_version)],
        capture_output=True,
        text=True,
    )
    return proc.returncode == 0


def build_image(jdk_version: str | int, *, dockerfile: Path, context: Path) -> None:
    proc = subprocess.run(
        [
            "docker",
            "build",
            "--build-arg",
            f"JDK_VERSION={jdk_version}",
            "-t",
            image_tag(jdk_version),
            "-f",
            str(dockerfile),
            str(context),
        ],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        merged = "\n".join((proc.stdout.strip(), proc.stderr.strip())).strip()
        raise RuntimeError(f"Failed to build {image_tag(jdk_version)}: {merged}")


def docker_maven_command(
    repo_path: Path,
    target_java_version: str | int,
    mvn_args: list[str],
    *,
    use_wrapper: bool = False,
) -> list[str]:
    repo_host = host_bind_mount_path(repo_path)
    m2_mount = _m2_volume_mount()

    if use_wrapper:
        inner = ["./mvnw", *mvn_args]
    else:
        inner = ["mvn", *mvn_args]

    return [
        "docker",
        "run",
        "--rm",
        *_docker_user_args(),
        "-v",
        f"{repo_host}:/work",
        "-w",
        "/work",
        "-v",
        m2_mount,
        image_tag(target_java_version),
        *inner,
    ]


def docker_verify_command(repo_path: Path, target_java_version: str | int, *, clean: bool = False) -> str:
    mvn_args = [
        "verify",
        "--batch-mode",
        "-Dorg.slf4j.simpleLogger.log.org.apache.maven.cli.transfer.Slf4jMavenTransferListener=warn",
        f"-Dmaven.compiler.source={target_java_version}",
        f"-Dmaven.compiler.target={target_java_version}",
    ]
    if clean:
        mvn_args.insert(0, "clean")
    use_wrapper = (repo_path / "mvnw").exists() and (
        repo_path / ".mvn" / "wrapper" / "maven-wrapper.properties"
    ).exists()
    cmd = docker_maven_command(repo_path, target_java_version, mvn_args, use_wrapper=use_wrapper)
    return subprocess.list2cmdline(cmd)
