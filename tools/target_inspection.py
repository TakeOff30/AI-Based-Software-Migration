"""Read the target libraries out of the environment the tests run in.

```
inspect_target_libraries(environment, {"any-llm-sdk": "1.12.1"}, workdir):
    write surface_walk.py and inspect_targets.py into workdir
    run inspect_targets.py in the environment (the subject image, or a local interpreter):
        per distribution:
            not installed                    -> missing
            surface_walk.py in its own process -> import roots, kinds, signatures
            copy its RECORD files        -> workdir/packages/<path in site-packages>
    read inspection.json -> TargetInspection
```

The import roots come from the installed metadata (`packages_distributions`), so `any-llm-sdk`
resolves to `any_llm`, which no name rule derives.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

from candidate_retrieval.services.runtime_surface import DISTRIBUTION_WALK_SCRIPT
from models.input_layer import MigrationSpec
from models.research import TargetLibrarySurface
from utils.code_retrieval import import_name_for

_WALK_SCRIPT = DISTRIBUTION_WALK_SCRIPT + r'''
with open(out_path, "w") as handle:
    json.dump({"roots": roots, "kinds": kinds, "signatures": signatures, "origins": origins}, handle)
'''

_INSPECT_SCRIPT = r'''
import importlib.metadata as metadata
import json, os, shutil, subprocess, sys

workdir, pairs = sys.argv[1], sys.argv[2:]
SKIP_SUFFIXES = {".pyc", ".pyo", ".so", ".pyd", ".dylib", ".dll", ".exe"}
MAX_FILE_BYTES = 2_000_000
packages = os.path.join(workdir, "packages")
result = {"surfaces": {}, "missing": [], "errors": {}, "installed": sorted({
    (dist.metadata["Name"] or "").lower() for dist in metadata.distributions() if dist.metadata["Name"]
})}


def copy_files(dist):
    for file in dist.files or []:
        relative = str(file)
        if relative.startswith("..") or "__pycache__" in file.parts or os.path.splitext(relative)[1] in SKIP_SUFFIXES:
            continue
        source = str(file.locate())
        if not os.path.isfile(source) or os.path.getsize(source) > MAX_FILE_BYTES:
            continue
        target = os.path.join(packages, relative)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copyfile(source, target)


for pair in pairs:
    name, fallback_root = pair.split("=", 1)
    try:
        dist = metadata.distribution(name)
    except metadata.PackageNotFoundError:
        result["missing"].append(name)
        continue
    out = os.path.join(workdir, "surface_" + fallback_root + ".json")
    try:
        proc = subprocess.run(
            [sys.executable, os.path.join(workdir, "surface_walk.py"), name, fallback_root, out],
            capture_output=True, text=True, timeout=300,
        )
        if proc.returncode != 0 or not os.path.exists(out):
            result["errors"][name] = (proc.stderr or "walk wrote nothing")[-500:]
            continue
        with open(out) as handle:
            surface = json.load(handle)
        surface["version"] = dist.version
        result["surfaces"][name] = surface
        copy_files(dist)
    except Exception as exc:
        result["errors"][name] = repr(exc)[-500:]

with open(os.path.join(workdir, "inspection.json"), "w") as handle:
    json.dump(result, handle)
'''

#: Script names must not shadow a module the scripts import: their folder comes first on sys.path.
SURFACE_SCRIPT = "surface_walk.py"
INSPECT_SCRIPT = "inspect_targets.py"

#: Seconds the whole inspection may take; walking every submodule of a large SDK takes a while.
INSPECTION_TIMEOUT_S = 900


class PythonEnvironment(Protocol):
    """Where the target libraries are installed: runs a script from `workdir` with `workdir` as first argument."""

    def run(self, workdir: Path, script: str, args: list[str], *, timeout: float) -> subprocess.CompletedProcess: ...


@dataclass(frozen=True)
class LocalInterpreter:
    executable: str
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run

    def run(self, workdir: Path, script: str, args: list[str], *, timeout: float) -> subprocess.CompletedProcess:
        return self.runner(
            [self.executable, str(workdir / script), str(workdir), *args],
            capture_output=True, text=True, timeout=timeout,
        )


@dataclass(frozen=True)
class DockerImage:
    """The subject's test image, run without network as the current user with `workdir` at /inspect."""

    image: str
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run
    MOUNT = "/inspect"

    def run(self, workdir: Path, script: str, args: list[str], *, timeout: float) -> subprocess.CompletedProcess:
        command = [
            "docker", "run", "--rm", "--network", "none", "--user", f"{os.getuid()}:{os.getgid()}",
            "-e", "HOME=/tmp", "-v", f"{workdir.resolve()}:{self.MOUNT}", "--entrypoint", "python",
            self.image, f"{self.MOUNT}/{script}", self.MOUNT, *args,
        ]
        return self.runner(command, capture_output=True, text=True, timeout=timeout)


def environment_for(spec: MigrationSpec) -> PythonEnvironment | None:
    """The subject image when the spec names one, else the project's interpreter, else None."""
    if spec.environment_image:
        return DockerImage(spec.environment_image)
    if spec.python_executable:
        return LocalInterpreter(str(spec.python_executable))
    return None


@dataclass
class TargetInspection:
    surfaces: list[TargetLibrarySurface] = field(default_factory=list)
    #: Copied files of every inspected distribution, laid out as in site-packages; None when nothing was copied.
    packages_dir: Path | None = None
    #: Target distributions the environment does not have installed.
    missing: list[str] = field(default_factory=list)
    #: Why the inspection, or a distribution's walk, failed; empty when it all worked.
    error: str = ""
    #: Lower-cased names of every distribution installed in the environment; None when the inspection failed.
    installed: list[str] | None = None


def inspect_target_libraries(
    environment: PythonEnvironment, versions: dict[str, str | None], workdir: Path
) -> TargetInspection:
    """Surface and files of each distribution in `versions`, read inside `environment`.

    `workdir` is emptied first. A failure is reported in `error`, never raised: the migration can
    run without this knowledge.
    """
    shutil.rmtree(workdir, ignore_errors=True)
    workdir.mkdir(parents=True)
    (workdir / SURFACE_SCRIPT).write_text(_WALK_SCRIPT, encoding="utf-8")
    (workdir / INSPECT_SCRIPT).write_text(_INSPECT_SCRIPT, encoding="utf-8")
    pairs = [f"{name}={import_name_for(name)}" for name in versions]
    try:
        proc = environment.run(workdir, INSPECT_SCRIPT, pairs, timeout=INSPECTION_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return TargetInspection(error=f"inspection did not run: {exc}")
    report_path = workdir / "inspection.json"
    if proc.returncode != 0 or not report_path.is_file():
        return TargetInspection(error=f"inspection failed: {(proc.stderr or proc.stdout or '').strip()[-500:]}")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    surfaces = [
        TargetLibrarySurface(
            distribution=name,
            requested_version=versions.get(name),
            installed_version=data.get("version"),
            import_roots=data.get("roots") or [],
            kinds=data.get("kinds") or {},
            signatures=data.get("signatures") or {},
            origins=data.get("origins") or {},
        )
        for name, data in report.get("surfaces", {}).items()
    ]
    packages_dir = workdir / "packages"
    errors = "; ".join(f"{name}: {message}" for name, message in report.get("errors", {}).items())
    return TargetInspection(
        surfaces=surfaces,
        packages_dir=packages_dir if packages_dir.is_dir() else None,
        missing=list(report.get("missing", [])),
        error=errors,
        installed=report.get("installed"),
    )
