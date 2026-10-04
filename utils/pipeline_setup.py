import json
import os
import stat
import shutil
import subprocess
import tomllib
from datetime import datetime
from pathlib import Path

from models.input_layer import MigrationSpec, SBOM, SBOMDiff

_CONFIG_FILE = Path(__file__).parent.parent / "pipeline.toml"
_PIPELINE_DIR = _CONFIG_FILE.parent
_WORKSPACE = _PIPELINE_DIR.parent


def _load_config() -> dict:
    with open(_CONFIG_FILE, "rb") as f:
        return tomllib.load(f)


def setup_target_venv(target_repo_path: Path, python_version: str,
                      binary_substitutions: dict[str, str],
                      extra_packages: list[str]) -> Path:
    """
    Create (or reuse) a venv inside `target_repo_path/.venv` and install the
    project's requirements using uv. Returns the path to the Python executable.
    """
    uv = shutil.which("uv")
    if uv is None:
        raise RuntimeError("uv is not installed or not on PATH — cannot set up target venv")

    venv_dir = target_repo_path / ".venv"
    python_executable = venv_dir / "bin" / "python"

    if not python_executable.exists():
        print(f"[pipeline_setup] Creating venv at {venv_dir} (Python {python_version})")
        subprocess.run(
            [uv, "venv", str(venv_dir), "--python", python_version],
            check=True,
            capture_output=True,
            text=True,
        )

    requirements_file = target_repo_path / "requirements.txt"
    if requirements_file.exists():
        packages = _resolve_packages(requirements_file, binary_substitutions) + extra_packages
        print(f"[pipeline_setup] Installing {len(packages)} packages into {venv_dir}")
        subprocess.run(
            [uv, "pip", "install", "--python", str(python_executable), *packages],
            check=True,
            capture_output=True,
            text=True,
        )

    return python_executable


def _resolve_packages(requirements_file: Path,
                      binary_substitutions: dict[str, str]) -> list[str]:
    packages = []
    for line in requirements_file.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name = line.split("==")[0].split(">=")[0].split("<=")[0].strip().lower()
        packages.append(binary_substitutions.get(name, line))
    return packages


_COPY_IGNORE = shutil.ignore_patterns(
    ".git", ".venv*", "__pycache__", "*.pyc", ".pytest_cache",
)


def _reset_target_repo(source: Path, target: Path) -> None:
    """
    Replace `target` with a clean copy of `source`, skipping version-control
    and virtual-environment directories so the agent starts from a pristine
    snapshot of the original code.
    """
    if target.exists():
        print(f"[pipeline_setup] Clearing existing target repo at {target}")
        for child in target.iterdir():
            try:
                if child.is_dir():
                    shutil.rmtree(child, onexc=_handle_remove_readonly)
                else:
                    child.unlink()
            except PermissionError as exc:
                print(f"[pipeline_setup] Warning: could not remove {child}: {exc}")
    else:
        target.mkdir(parents=True)

    print(f"[pipeline_setup] Copying {source} -> {target}")
    shutil.copytree(source, target, ignore=_COPY_IGNORE, dirs_exist_ok=True)


def _handle_remove_readonly(func, path, exc_info):
    """
    Retry deletions after adding user write permission.
    """
    _exc = exc_info[1] if isinstance(exc_info, tuple) else exc_info
    if isinstance(_exc, PermissionError):
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
        func(path)
    else:
        raise _exc


def build_migration_spec() -> MigrationSpec:
    cfg = _load_config()

    source_repo_path = _WORKSPACE / cfg["project"]["source_repo"]
    target_repo_path = _WORKSPACE / cfg["project"]["target_repo"]

    try:
        _reset_target_repo(source_repo_path, target_repo_path)
    except Exception as exc:
        fallback_name = f"{target_repo_path.name}_run_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        fallback_target = target_repo_path.parent / fallback_name
        print(
            "[pipeline_setup] Target reset failed for "
            f"{target_repo_path}: {exc}. Falling back to {fallback_target}"
        )
        _reset_target_repo(source_repo_path, fallback_target)
        target_repo_path = fallback_target

    sbom_cfg = cfg["sbom"]
    source_sbom = SBOM.from_cyclonedx_json(_PIPELINE_DIR / sbom_cfg["source"])
    target_sbom = SBOM.from_cyclonedx_json(_PIPELINE_DIR / sbom_cfg["target"])
    sbom_diff = SBOMDiff.compute(source_sbom, target_sbom)

    migration_cfg = cfg["migration"]
    python_version = os.getenv("PYTHON_VERSION", migration_cfg["python_version"])

    venv_cfg = cfg.get("venv", {})
    binary_substitutions: dict[str, str] = venv_cfg.get("binary_substitutions", {})
    extra_packages: list[str] = venv_cfg.get("extra_packages", [])

    python_executable = setup_target_venv(
        target_repo_path, python_version, binary_substitutions, extra_packages
    )

    test_command = migration_cfg["test_command"].format(python=python_executable)

    return MigrationSpec(
        migration_type=migration_cfg["type"],
        sbom_diff=sbom_diff,
        source_repo_path=source_repo_path,
        target_repo_path=target_repo_path,
        python_executable=python_executable,
        test_command=test_command,
        python_version=python_version,
        max_retries=migration_cfg["max_retries"],
        test_edit_policy=migration_cfg.get("test_edit_policy", "forbid"),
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
        2. Produce proposed patches via the fixer subagent and patch reviewer.
        3. Apply approved patches, then run the test suite. Retry up to {spec.max_retries} times if tests fail.
        """.strip()
