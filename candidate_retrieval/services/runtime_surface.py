"""Public API of a PyPI distribution at one version, read by importing it.

`api_surface.PyPIApiSurface` reads the API statically with griffe, which is the
right tool for ranking untrusted candidates: nothing gets executed. It cannot
see C-extension members or namespaces assembled at import time, and numpy 2.0
builds its whole namespace that way, so `ndarray` came out "removed". Judging
an upgrade the user already depends on can afford to import the package: the
distribution is installed into a scratch virtualenv and every module is walked
with `dir()`.
"""

from __future__ import annotations

import json
import logging
import subprocess
import tempfile
from datetime import date, timedelta
from pathlib import Path
from typing import Callable

import httpx

from candidate_retrieval.snapshot import SnapshotStore
from utils.code_retrieval import import_name_for

logger = logging.getLogger(__name__)

SOURCE = "api_surface_runtime"

#: Interpreters to try, newest first; an old release often has wheels only for
#: the Pythons of its day, and `uv` fetches whichever one is asked for.
DEFAULT_PYTHONS: tuple[str, ...] = ("3.12", "3.11", "3.10", "3.9", "3.8")

INTROSPECT_SCRIPT = r'''
import importlib, inspect, json, pkgutil, sys, warnings
import importlib.metadata as metadata

warnings.simplefilter("ignore")
distribution, fallback_root, out_path = sys.argv[1:4]
_SKIP = {"tests", "test", "testing", "conftest", "benchmarks", "_pytesttester"}


def norm(name):
    return name.lower().replace("_", "-").replace(".", "-")


def import_roots():
    """Top-level modules of the distribution; `packages_distributions` is 3.10+."""
    found = set()
    if hasattr(metadata, "packages_distributions"):
        for module, dists in metadata.packages_distributions().items():
            if norm(distribution) in {norm(d) for d in dists}:
                found.add(module)
    else:
        try:
            found.update((metadata.distribution(distribution).read_text("top_level.txt") or "").split())
        except Exception:
            pass
    return sorted(m for m in found if not m.startswith("_")) or [fallback_root]


roots = import_roots()
names = set()


def load(module_name):
    try:
        return importlib.import_module(module_name)
    except BaseException:
        return None


def record(prefix, obj, depth):
    try:
        members = [n for n in dir(obj) if not n.startswith("_")]
    except BaseException:
        return
    for name in members:
        # Every step can raise on a lazy proxy (Django's `settings` raises
        # ImproperlyConfigured from `isinstance` alone), so guard the whole row.
        try:
            attr = getattr(obj, name)
            path = prefix + "." + name
            names.add(path)
            if depth == 0 and inspect.isclass(attr):
                record(path, attr, 1)
        except BaseException:
            continue


def walk(module_name, module):
    """Import every submodule; a package that fails to import is skipped, not fatal.

    `pkgutil.walk_packages` propagates anything but ImportError (Django raises
    ImproperlyConfigured from several packages without settings), so recurse by hand.
    """
    record(module_name, module, 0)
    for info in pkgutil.iter_modules(getattr(module, "__path__", []), module_name + "."):
        if _SKIP & set(info.name.split(".")):
            continue
        sub = load(info.name)
        if sub is None:
            continue
        if info.ispkg:
            walk(info.name, sub)
        else:
            record(info.name, sub, 0)


for root in roots:
    module = load(root)
    if module is not None:
        walk(root, module)

with open(out_path, "w") as handle:
    json.dump(sorted(names), handle)
'''


class SurfaceUnavailable(RuntimeError):
    """No interpreter could install and import the requested version."""


def pypi_release_date(package: str, version: str, *, timeout: float = 20.0) -> date | None:
    """Upload date of the version's first file on PyPI; None when unknown."""
    try:
        response = httpx.get(
            f"https://pypi.org/pypi/{package}/{version}/json", follow_redirects=True, timeout=timeout
        )
        response.raise_for_status()
        uploads = [f["upload_time"][:10] for f in response.json().get("urls", []) if f.get("upload_time")]
    except Exception as exc:
        logger.info("No PyPI release date for %s %s: %s", package, version, exc)
        return None
    return date.fromisoformat(min(uploads)) if uploads else None


def preferred_pythons(first: str | None, defaults: tuple[str, ...] = DEFAULT_PYTHONS) -> tuple[str, ...]:
    """`first` (the migration's interpreter) ahead of the defaults, without repeats."""
    ordered = [first] if first else []
    return tuple(ordered + [p for p in defaults if p != first])


class PyPIRuntimeSurface:
    """Qualified names reachable from a distribution's import roots, per version."""

    def __init__(
        self,
        store: SnapshotStore,
        *,
        pythons: tuple[str, ...] = DEFAULT_PYTHONS,
        timeout: float = 600.0,
        runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
        release_date: Callable[[str, str], date | None] = pypi_release_date,
    ) -> None:
        self._store = store
        self._pythons = pythons
        self._timeout = timeout
        self._run = runner
        self._release_date = release_date

    def paths(self, package: str, version: str) -> set[str] | None:
        """Names at `version`, or None when they cannot be extracted (never recorded)."""
        key = f"pypi/{package}@{version}"
        try:
            names = self._store.fetch(SOURCE, key, lambda: self._extract(package, version))
        except SurfaceUnavailable as exc:
            logger.warning("%s", exc)
            return None
        return set(names) or None

    def _extract(self, package: str, version: str) -> list[str]:
        requirement = f"{package}=={version}"
        for python in self._pythons:
            for strategy, extra_args in self._install_strategies(package, version):
                with tempfile.TemporaryDirectory(prefix="runtime_surface_") as workdir:
                    venv = Path(workdir) / "venv"
                    if not self._install(python, venv, requirement, extra_args):
                        continue
                    names = self._introspect(venv, package, Path(workdir) / "surface.json")
                    if names:
                        return names
                    logger.info(
                        "%s imported nothing under Python %s (%s)", requirement, python, strategy
                    )
        # Raised, not returned: an empty result must not be recorded as the answer.
        raise SurfaceUnavailable(f"Could not extract the runtime API surface of {requirement}")

    def _install_strategies(self, package: str, version: str) -> list[tuple[str, list[str]]]:
        """Dependencies as of the release first: an old package usually cannot import
        against today's versions of its dependencies (Flask-JWT-Extended 3 on Flask 3)."""
        released = self._release_date(package, version)
        strategies: list[tuple[str, list[str]]] = []
        if released is not None:
            cutoff = (released + timedelta(days=1)).isoformat()
            strategies.append((f"deps as of {cutoff}", ["--exclude-newer", cutoff]))
        strategies.append(("latest deps", []))
        return strategies

    def _install(self, python: str, venv: Path, requirement: str, extra_args: list[str]) -> bool:
        try:
            self._run(
                ["uv", "venv", "--python", python, "--quiet", str(venv)],
                check=True, capture_output=True, text=True, timeout=self._timeout,
            )
            self._run(
                ["uv", "pip", "install", "--python", str(venv / "bin" / "python"),
                 "--quiet", *extra_args, requirement],
                check=True, capture_output=True, text=True, timeout=self._timeout,
            )
            return True
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            detail = (getattr(exc, "stderr", "") or str(exc)).strip()[-200:]
            logger.info("%s on Python %s: %s", requirement, python, detail)
            return False

    def _introspect(self, venv: Path, package: str, out_path: Path) -> list[str]:
        try:
            self._run(
                [str(venv / "bin" / "python"), "-c", INTROSPECT_SCRIPT,
                 package, import_name_for(package), str(out_path)],
                check=True, capture_output=True, text=True, timeout=self._timeout,
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            detail = (getattr(exc, "stderr", "") or str(exc)).strip()[-300:]
            logger.warning("Introspection of %s failed: %s", package, detail)
            return []
        if not out_path.exists():
            return []
        return json.loads(out_path.read_text(encoding="utf-8"))
