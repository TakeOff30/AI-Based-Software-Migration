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
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path
from typing import Callable

import httpx
from packaging.version import InvalidVersion, Version

from candidate_retrieval.snapshot import SnapshotStore
from utils.code_retrieval import import_name_for

logger = logging.getLogger(__name__)

#: Stdlib surfaces are recorded as name lists.
STDLIB_SOURCE = "api_surface_runtime"
#: PyPI surfaces also carry each callable's parameters; a new key, so recordings
#: made before parameters were extracted are rebuilt instead of read without them.
PYPI_SOURCE = "api_surface_runtime_v2"

#: Interpreters to try, newest first; an old release often has wheels only for
#: the Pythons of its day, and `uv` fetches whichever one is asked for.
DEFAULT_PYTHONS: tuple[str, ...] = ("3.12", "3.11", "3.10", "3.9", "3.8")

#: Head of the introspection script for a distribution: its import roots come
#: from the installed metadata, with the mapped import name as fallback.
_DISTRIBUTION_HEAD = r'''
import importlib, inspect, json, pkgutil, sys, warnings
import importlib.metadata as metadata

warnings.simplefilter("ignore")
distribution, fallback_root, out_path = sys.argv[1:4]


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
'''

#: Head for the interpreter itself: the stdlib module names are handed over in a
#: JSON file, because `sys.stdlib_module_names` only exists from Python 3.10 on.
_STDLIB_HEAD = r'''
import importlib, inspect, json, pkgutil, sys, warnings

warnings.simplefilter("ignore")
modules_path, out_path = sys.argv[1:3]
with open(modules_path) as handle:
    roots = json.load(handle)
'''

_INTROSPECT_WALK = r'''
_SKIP = {"tests", "test", "testing", "conftest", "benchmarks", "_pytesttester"}
names = set()
params = {}
kinds = {}
signatures = {}
origins = {}


def signature_of(obj):
    """None for non-callables and C builtins without a signature."""
    if not callable(obj):
        return None
    try:
        return inspect.signature(obj)
    except (TypeError, ValueError):
        return None


def parameters(signature):
    """`[name, kind, has_default]` per parameter. Compared structurally: default reprs
    differ between versions."""
    return [
        [p.name, p.kind.name, p.default is not inspect.Parameter.empty]
        for p in signature.parameters.values()
    ]


def kind_of(obj):
    if inspect.ismodule(obj):
        return "module"
    if inspect.isclass(obj):
        return "exception" if issubclass(obj, BaseException) else "class"
    return "function" if callable(obj) else "attribute"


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
            kinds[path] = kind_of(attr)
            origin, qualname = getattr(attr, "__module__", None), getattr(attr, "__qualname__", None)
            if isinstance(origin, str) and isinstance(qualname, str):
                origins[path] = origin + "." + qualname
            signature = signature_of(attr)
            if signature is not None:
                params[path] = parameters(signature)
                signatures[path] = str(signature)[:300]
            if depth == 0 and inspect.isclass(attr):
                record(path, attr, 1)
        except BaseException:
            continue


def walk(module_name, module):
    """Import every submodule; a package that fails to import is skipped, not fatal.

    `pkgutil.walk_packages` propagates anything but ImportError (Django raises
    ImproperlyConfigured from several packages without settings), so recurse by hand.
    """
    kinds[module_name] = "module"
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
            kinds[info.name] = "module"
            record(info.name, sub, 0)


for root in roots:
    module = load(root)
    if module is not None:
        walk(root, module)
'''

_WRITE_NAMES_AND_PARAMS = r'''
with open(out_path, "w") as handle:
    json.dump({"names": sorted(names), "params": params}, handle)
'''

#: The walk over a distribution's import roots without an output step: `roots`, `names`,
#: `params`, `kinds`, `signatures` and `origins` (where each class or function is defined) are
#: set; a caller appends the step that writes what it needs.
DISTRIBUTION_WALK_SCRIPT = _DISTRIBUTION_HEAD + _INTROSPECT_WALK

INTROSPECT_SCRIPT = DISTRIBUTION_WALK_SCRIPT + _WRITE_NAMES_AND_PARAMS
STDLIB_INTROSPECT_SCRIPT = _STDLIB_HEAD + _INTROSPECT_WALK + _WRITE_NAMES_AND_PARAMS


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
    """Qualified names reachable from a distribution's import roots, and the
    parameters of the callable ones, per version."""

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
        self._surfaces: dict[str, dict | None] = {}

    def paths(self, package: str, version: str) -> set[str] | None:
        """Names at `version`, or None when they cannot be extracted (never recorded)."""
        surface = self._surface(package, version)
        if surface is None:
            return None
        return set(surface["names"]) or None

    def params(self, package: str, version: str) -> dict[str, list] | None:
        """`[name, kind, has_default]` rows per callable path at `version`; None when unavailable."""
        surface = self._surface(package, version)
        return surface["params"] if surface else None

    def _surface(self, package: str, version: str) -> dict | None:
        key = f"pypi/{package}@{version}"
        if key not in self._surfaces:
            try:
                self._surfaces[key] = self._store.fetch(
                    PYPI_SOURCE, key, lambda: self._extract(package, version)
                )
            except SurfaceUnavailable as exc:
                logger.warning("%s", exc)
                self._surfaces[key] = None
        return self._surfaces[key]

    def _extract(self, package: str, version: str) -> dict:
        requirement = f"{package}=={version}"
        for python in self._pythons:
            for strategy, extra_args in self._install_strategies(package, version):
                with tempfile.TemporaryDirectory(prefix="runtime_surface_") as workdir:
                    venv = Path(workdir) / "venv"
                    if not self._install(python, venv, requirement, extra_args):
                        continue
                    surface = self._introspect(venv, package, Path(workdir) / "surface.json")
                    if surface.get("names"):
                        return surface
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

    def _introspect(self, venv: Path, package: str, out_path: Path) -> dict:
        try:
            self._run(
                [str(venv / "bin" / "python"), "-c", INTROSPECT_SCRIPT,
                 package, import_name_for(package), str(out_path)],
                check=True, capture_output=True, text=True, timeout=self._timeout,
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            detail = (getattr(exc, "stderr", "") or str(exc)).strip()[-300:]
            logger.warning("Introspection of %s failed: %s", package, detail)
            return {}
        if not out_path.exists():
            return {}
        return json.loads(out_path.read_text(encoding="utf-8"))


#: Stdlib modules never imported for introspection: they open windows, print, or
#: are the running program itself.
STDLIB_SKIP_MODULES: frozenset[str] = frozenset(
    {"__main__", "__phello__", "antigravity", "this", "idlelib", "tkinter", "turtle",
     "turtledemo", "pydoc_data", "ensurepip", "lib2to3", "test", "_pyrepl"}
)


#: Modules removed from the stdlib in 3.x (PEP 594 and friends). Today's
#: `sys.stdlib_module_names` no longer lists them, but an old interpreter must
#: still be asked about them: `imp.load_source` is a classic 3.12 break.
REMOVED_STDLIB_MODULES: frozenset[str] = frozenset(
    {"aifc", "asynchat", "asyncore", "audioop", "binhex", "cgi", "cgitb", "chunk", "crypt",
     "distutils", "dummy_threading", "formatter", "imghdr", "imp", "macpath", "mailcap",
     "msilib", "nis", "nntplib", "ossaudiodev", "parser", "pipes", "smtpd", "sndhdr", "spwd",
     "sunau", "symbol", "telnetlib", "uu", "xdrlib"}
)


def stdlib_module_names() -> list[str]:
    """Public stdlib modules to walk on any interpreter: today's list plus the
    removed ones; a module an interpreter lacks fails to import and is skipped."""
    return sorted(
        name for name in set(sys.stdlib_module_names) | REMOVED_STDLIB_MODULES
        if not name.startswith("_") and name not in STDLIB_SKIP_MODULES
    )


#: Does each dotted path resolve on this interpreter? Import the longest
#: importable prefix, then getattr the rest. This sees what `dir()` cannot:
#: names served by a module `__getattr__` (3.8 still answers
#: `collections.Mapping` that way) and members of instances such as `os.environ`.
RESOLVE_SCRIPT = r'''
import importlib, json, sys, warnings

warnings.simplefilter("ignore")
paths_path, out_path = sys.argv[1:3]
with open(paths_path) as handle:
    paths = json.load(handle)
resolved = {}
for path in paths:
    parts = path.split(".")
    obj, rest = None, parts
    for cut in range(len(parts), 0, -1):
        try:
            obj = importlib.import_module(".".join(parts[:cut]))
            rest = parts[cut:]
            break
        except BaseException:
            continue
    ok = obj is not None
    for name in rest:
        if not ok:
            break
        try:
            obj = getattr(obj, name)
        except BaseException:
            ok = False
    resolved[path] = ok
with open(out_path, "w") as handle:
    json.dump(resolved, handle)
'''


class PythonStdlibSurface:
    """The standard library of an interpreter version: its names, and whether
    given dotted paths resolve on it.

    The interpreter is fetched with `uv python install`; the same `dir()` walk
    as for distributions then runs over every stdlib module. A version `uv`
    cannot provide (3.6, 3.7) is judged through the oldest installable Python
    newer than it: names dropped before that proxy come out `unknown`
    rather than `removed`, so the substitution can only miss, never invent.
    """

    def __init__(
        self,
        store: SnapshotStore,
        *,
        fallback_pythons: tuple[str, ...] = DEFAULT_PYTHONS,
        timeout: float = 900.0,
        runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
        module_names: Callable[[], list[str]] = stdlib_module_names,
    ) -> None:
        self._store = store
        self._fallbacks = fallback_pythons
        self._timeout = timeout
        self._run = runner
        self._module_names = module_names

    def paths(self, version: str) -> set[str] | None:
        """Stdlib names at `version` (or its proxy); None when no interpreter could be found."""
        for candidate in self.candidates(version):
            key = f"python@{candidate}"
            try:
                names = self._store.fetch(STDLIB_SOURCE, key, lambda: self._extract(candidate))
            except SurfaceUnavailable as exc:
                logger.info("%s", exc)
                continue
            if candidate != version:
                # The minor line (3.10 for 3.10.10) is the same stdlib; a newer proxy is not.
                same_line = version.startswith(candidate + ".")
                logger.log(
                    logging.INFO if same_line else logging.WARNING,
                    "Python %s is not installable; stdlib judged through %s", version, candidate,
                )
            return set(names) or None
        logger.warning("No interpreter available for Python %s", version)
        return None

    def candidates(self, version: str) -> list[str]:
        """The version itself, its minor line, then newer fallbacks (oldest first) when
        the requested line predates every fallback."""
        requested = _parse_version(version)
        ordered = [version]
        minor = f"{requested.major}.{requested.minor}" if requested else None
        if minor and minor != version:
            ordered.append(minor)
        fallbacks = sorted(
            (p for p in self._fallbacks if _parse_version(p)), key=lambda p: _parse_version(p)
        )
        if requested and fallbacks and requested < _parse_version(fallbacks[0]):
            ordered.extend(p for p in fallbacks if p not in ordered)
        return ordered

    def resolves(self, version: str, paths: list[str]) -> dict[str, bool] | None:
        """Whether each path resolves on `version` (or its proxy); None without an interpreter."""
        if not paths:
            return {}
        for candidate in self.candidates(version):
            try:
                interpreter = self._interpreter(candidate)
            except SurfaceUnavailable:
                continue
            with tempfile.TemporaryDirectory(prefix="stdlib_resolve_") as workdir:
                paths_path = Path(workdir) / "paths.json"
                out_path = Path(workdir) / "resolved.json"
                paths_path.write_text(json.dumps(sorted(set(paths))), encoding="utf-8")
                try:
                    self._run(
                        [interpreter, "-c", RESOLVE_SCRIPT, str(paths_path), str(out_path)],
                        check=True, capture_output=True, text=True, timeout=self._timeout,
                    )
                    return json.loads(out_path.read_text(encoding="utf-8"))
                except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
                    logger.warning("Resolution probe on Python %s failed: %s", candidate, exc)
                    return None
        return None

    def _interpreter(self, version: str) -> str:
        try:
            self._run(
                ["uv", "python", "install", "--quiet", version],
                check=True, capture_output=True, text=True, timeout=self._timeout,
            )
            found = self._run(
                ["uv", "python", "find", version],
                check=True, capture_output=True, text=True, timeout=self._timeout,
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            detail = (getattr(exc, "stderr", "") or str(exc)).strip()[-200:]
            raise SurfaceUnavailable(f"Python {version} is not installable: {detail}") from exc
        return (found.stdout or "").strip()

    def _extract(self, version: str) -> list[str]:
        interpreter = self._interpreter(version)
        with tempfile.TemporaryDirectory(prefix="stdlib_surface_") as workdir:
            modules_path = Path(workdir) / "modules.json"
            out_path = Path(workdir) / "surface.json"
            modules_path.write_text(json.dumps(self._module_names()), encoding="utf-8")
            try:
                self._run(
                    [interpreter, "-c", STDLIB_INTROSPECT_SCRIPT, str(modules_path), str(out_path)],
                    check=True, capture_output=True, text=True, timeout=self._timeout,
                )
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
                detail = (getattr(exc, "stderr", "") or str(exc)).strip()[-300:]
                raise SurfaceUnavailable(f"Stdlib introspection on Python {version} failed: {detail}") from exc
            names = json.loads(out_path.read_text(encoding="utf-8"))["names"] if out_path.exists() else []
        if not names:
            raise SurfaceUnavailable(f"Stdlib introspection on Python {version} produced no names")
        return names


def _parse_version(text: str) -> Version | None:
    try:
        return Version(text)
    except InvalidVersion:
        return None
