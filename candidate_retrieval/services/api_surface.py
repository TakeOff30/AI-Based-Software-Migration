"""What API a candidate actually exposes, and how much of the source's API it covers.

This is the deterministic half of the analogical gate. For a version upgrade the
member names are the same, so coverage is set intersection. For a substitute the
names differ and a mapping is needed — but the mapping an LLM proposes is checked
against this surface, which turns an open-ended claim into a membership test: a
target path that is not here is rejected, whatever the model said.
"""

from __future__ import annotations

import io
import json
import logging
import platform
import re
import shutil
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

import httpx
from griffe import AliasResolutionError
from packaging.specifiers import InvalidSpecifier, SpecifierSet

from candidate_retrieval.ecosystems import Ecosystem, PackageRef
from candidate_retrieval.snapshot import SnapshotStore

logger = logging.getLogger(__name__)

SOURCE = "api_surface"
JAR_CLASSES_SOURCE = "jar_classes"
WHEEL_IMPORT_ROOTS_SOURCE = "wheel_import_roots"
MAVEN_CENTRAL = "https://repo1.maven.org/maven2"
PYPI_JSON = "https://pypi.org/pypi"


@dataclass(frozen=True)
class ApiObject:
    path: str
    kind: str
    parameters: tuple[str, ...] = ()
    #: `(code, *args, **kwargs)`; empty for objects that are not callable.
    signature: str = ""
    #: First paragraph of the docstring.
    docstring: str = ""


def _as_surface(payload: dict) -> dict[str, ApiObject]:
    # Surfaces recorded before October 2026 have no signature or docstring.
    return {
        path: ApiObject(
            path=path,
            kind=entry["kind"],
            parameters=tuple(entry["parameters"]),
            signature=entry.get("signature", ""),
            docstring=entry.get("docstring", ""),
        )
        for path, entry in payload.items()
    }


def _as_payload(surface: dict[str, ApiObject]) -> dict:
    return {
        path: {
            "kind": obj.kind,
            "parameters": list(obj.parameters),
            "signature": obj.signature,
            "docstring": obj.docstring,
        }
        for path, obj in surface.items()
    }


#: Packages that ship a copy of another library under these names (`dynaconf.vendor.ruamel`).
_VENDORED_SEGMENTS = frozenset({"vendor", "vendored"})


def _own_paths(surface: dict[str, ApiObject]) -> list[str]:
    return [path for path in surface if _VENDORED_SEGMENTS.isdisjoint(path.split("."))]


def matches(member: str, path: str) -> bool:
    """Whether a CodeQL member name refers to `path`.

    CodeQL reports `read_csv` or `HttpClient.execute`; a surface path is fully
    qualified, so the comparison is on the tail.
    """
    return path == member or path.endswith(f".{member}")


def _matches_at_module_level(member: str, path: str, surface: dict[str, ApiObject]) -> bool:
    """`member` starts at the source's module level, so it must start at one here too:
    `yaml.dump` is not covered by `numpy.bool.dump`, a method of a class."""
    if not matches(member, path):
        return False
    container = path[: -len(member)].rstrip(".")
    return container not in surface or surface[container].kind == "module"


#: Public methods of the built-in types a library exposes data in.
_BUILT_IN_METHODS = frozenset(
    name
    for built_in in (dict, list, set, frozenset, tuple, str, bytes)
    for name in dir(built_in)
    if not name.startswith("_")
)


def library_members(members: list[str], source_surface: dict[str, ApiObject]) -> list[str]:
    """The members as API of the source library: a built-in method called on one of its
    data attributes counts as that attribute.

    nanobot calls `litellm.model_cost.items()`; `model_cost` is a dict, so `items` can be
    in no surface. `requests.api.get` stays (`api` is a module), and so does Flask's
    `request.form` (`form` is no built-in method).
    """
    collapsed = set()
    for member in members:
        segments = member.split(".")
        for end in range(len(segments) - 1, 0, -1):
            prefix = ".".join(segments[:end])
            if segments[end] in _BUILT_IN_METHODS and _is_data_attribute(prefix, source_surface):
                member = prefix
                break
        collapsed.add(member)
    return sorted(collapsed)


def _is_data_attribute(member: str, surface: dict[str, ApiObject]) -> bool:
    return any(
        surface[path].kind == "attribute"
        for path in surface
        if _matches_at_module_level(member, path, surface)
    )


def covered_members(members: list[str], surface: dict[str, ApiObject]) -> set[str]:
    """The source's used members that the candidate exposes under the same name."""
    paths = _own_paths(surface)
    return {
        member
        for member in set(members)
        if any(_matches_at_module_level(member, path, surface) for path in paths)
    }


def coverage(members: list[str], surface: dict[str, ApiObject]) -> float:
    """Share of the source's used API members that the candidate itself exposes."""
    if not members:
        return 0.0
    return len(covered_members(members, surface)) / len(set(members))


def verify_mapping(
    mapping: dict[str, str],
    surface: dict[str, ApiObject],
) -> dict[str, str]:
    """Keep only proposed targets that really exist in the candidate's own API."""
    paths = _own_paths(surface)
    return {
        member: target
        for member, target in mapping.items()
        if any(matches(target, path) for path in paths)
    }


class PyPIApiSurface:
    """Loads a distribution's public API with griffe, without importing it."""

    def __init__(self, ecosystem: Ecosystem, store: SnapshotStore, *, timeout: float = 300.0):
        self._ecosystem = ecosystem
        self._store = store
        self._timeout = timeout

    def surface(self, ref: PackageRef, *, include_imported: bool = False) -> dict[str, ApiObject]:
        """`include_imported` also keeps names a module imports without re-exporting them.

        Only the source library is read that way: Flask 0.10.1's `abort` is Werkzeug's,
        imported into `flask`, and the project calls it as Flask's.
        """
        key = f"pypi/{ref.name}@{ref.version}" + ("+imported" if include_imported else "")
        return _as_surface(
            self._store.fetch(SOURCE, key, lambda: self._extract(ref, include_imported))
        )

    def surface_from_path(
        self, search_path: str | Path, ref: PackageRef, *, include_imported: bool = False
    ) -> dict[str, ApiObject]:
        """Public API of `ref` as installed under `search_path`. Static, no import."""
        import griffe

        loader = griffe.GriffeLoader(
            search_paths=[str(search_path)],
            allow_inspection=False,
            # `from starlette.responses import RedirectResponse as RedirectResponse` is a
            # public re-export; griffe alone treats every imported name as private.
            extensions=griffe.load_extensions("griffe_public_redundant_aliases"),
        )
        modules = []
        for root in self._ecosystem.code_prefixes(ref):
            try:
                modules.append(loader.load(root))
            except Exception as exc:
                logger.warning("griffe could not load %s: %s", root, exc)

        # A re-export (`fastapi.responses.RedirectResponse`) resolves only once the
        # package it points into (`starlette`) is loaded, which may re-export further.
        loaded: set[str] = set()
        for _ in range(_REEXPORT_DEPTH):
            surface: dict[str, dict] = {}
            unresolved: set[str] = set()
            for module in modules:
                _collect(module, surface, unresolved, include_imported=include_imported)
            pending = unresolved - loaded
            if not pending:
                break
            for package in pending:
                loaded.add(package)
                try:
                    loader.load(package)
                except Exception:
                    logger.info("re-exported package %s is not installed", package)
        return _as_surface(surface)

    def _extract(self, ref: PackageRef, include_imported: bool = False) -> dict:
        requirement = f"{ref.name}=={ref.version}" if ref.version else ref.name
        python_version = (
            python_version_for(_requires_python(ref.name, ref.version), platform.python_version())
            if ref.version
            else None
        )
        with tempfile.TemporaryDirectory(prefix="api_surface_") as target:
            if not _install_for_inspection(ref.name, requirement, target, self._timeout, python_version):
                return {}
            return _as_payload(self.surface_from_path(target, ref, include_imported=include_imported))


#: Newest first. griffe reads the files without importing them, so the interpreter
#: the files are installed for does not have to be the one running.
_PYTHON_VERSIONS = ("3.14", "3.13", "3.12", "3.11", "3.10", "3.9", "3.8")


def python_version_for(requires_python: str | None, running: str) -> str | None:
    """The newest Python a release supports, when it does not support the running one."""
    if not requires_python:
        return None
    try:
        supported = SpecifierSet(requires_python)
    except InvalidSpecifier:
        return None
    if supported.contains(running):
        return None
    return next((version for version in _PYTHON_VERSIONS if supported.contains(version)), None)


def _requires_python(name: str, version: str, *, timeout: float = 20.0) -> str | None:
    try:
        response = httpx.get(f"https://pypi.org/pypi/{name}/{version}/json", follow_redirects=True, timeout=timeout)
        response.raise_for_status()
        return response.json()["info"].get("requires_python")
    except Exception as exc:
        logger.info("No requires_python for %s %s: %s", name, version, exc)
        return None


# Wheels first: a released sdist may no longer build against current toolchains
# (PyYAML 5.4 fails on Cython 3), and a wheel is what users would install anyway.
# Source builds stay as a fallback for packages that publish no wheel.
def _install_strategies(name: str) -> list[tuple[str, list[str]]]:
    """Dependencies are installed so re-exports resolve, always as wheels, so no build
    script of a dependency runs. Without them if that fails, the candidate alone."""
    return [
        ("wheel with dependencies", ["--only-binary", ":all:"]),
        ("wheel", ["--no-deps", "--only-binary", ":all:"]),
        ("source with dependencies", ["--only-binary", ":all:", "--no-binary", name]),
        ("source", ["--no-deps"]),
    ]

#: How many packages deep a chain of re-exports is followed.
_REEXPORT_DEPTH = 3


def _install_for_inspection(
    package: str, requirement: str, target: str, timeout: float, python_version: str | None = None
) -> bool:
    for_python = ["--python-version", python_version] if python_version else []
    for name, extra_args in _install_strategies(package):
        try:
            subprocess.run(
                ["uv", "pip", "install", "--target", target, *extra_args, *for_python, requirement],
                check=True,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            return True
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            detail = getattr(exc, "stderr", "") or str(exc)
            logger.info(
                "%s install of %s failed (%s)", name, requirement, detail.strip()[-200:]
            )
    logger.warning("Could not install %s for API extraction", requirement)
    return False


def _collect(
    obj,
    surface: dict[str, dict],
    unresolved: set[str],
    depth: int = 0,
    *,
    include_imported: bool = False,
    inside: frozenset[str] = frozenset(),
) -> None:
    """Walk public members, recording paths, kinds, parameters and docstring summaries.

    Adds to `unresolved` the top-level package of every re-export whose target is not loaded.
    With `include_imported`, imported names are recorded too, but not descended into.
    A module the walk is already inside is recorded but not walked again: litellm/main.py
    has `import litellm`, which repeated the whole package under `litellm.litellm...`.
    """
    if depth > 4:
        return
    inside = inside | {_real_path(obj)}
    for member in obj.all_members.values():
        try:
            imported = (
                include_imported
                and member.is_alias
                and not member.is_public
                and not member.name.startswith("_")
            )
            if not member.is_public and not imported:
                continue
            kind = str(member.kind).split(".")[-1].lower()
            callable_ = hasattr(member, "parameters")
            parameters = list(member.parameters) if callable_ else []
            surface[member.path] = {
                "kind": kind,
                "parameters": [p.name for p in parameters],
                "signature": _signature(parameters) if callable_ else "",
                "docstring": _summary(member.docstring.value if member.docstring else ""),
            }
            if kind in {"module", "class"} and not imported and _real_path(member) not in inside:
                _collect(
                    member,
                    surface,
                    unresolved,
                    depth + 1,
                    include_imported=include_imported,
                    inside=inside,
                )
        except AliasResolutionError:
            unresolved.add(member.target_path.split(".")[0])
        except Exception:
            continue


def _real_path(obj) -> str:
    return obj.final_target.path if obj.is_alias else obj.path


_STARS = {"var_positional": "*", "var_keyword": "**"}


def _signature(parameters: list) -> str:
    names = [
        f"{_STARS.get(str(p.kind).split('.')[-1], '')}{p.name}"
        for index, p in enumerate(parameters)
        if not (index == 0 and p.name in {"self", "cls"})
    ]
    return f"({', '.join(names)})"


def _summary(docstring: str) -> str:
    return " ".join(docstring.strip().split("\n\n", 1)[0].split())


class MavenApiSurface:
    """Reads an artifact's public API from its jar with `javap`."""

    def __init__(self, ecosystem: Ecosystem, store: SnapshotStore, *, timeout: float = 300.0):
        self._ecosystem = ecosystem
        self._store = store
        self._timeout = timeout

    def surface(self, ref: PackageRef, *, include_imported: bool = False) -> dict[str, ApiObject]:
        """`include_imported` has no meaning for a jar; javap lists the artifact's own classes."""
        key = f"maven/{ref.name}@{ref.version}"
        return _as_surface(self._store.fetch(SOURCE, key, lambda: self._extract(ref)))

    def _extract(self, ref: PackageRef) -> dict:
        if shutil.which("javap") is None:
            logger.warning("javap is not installed; Maven API surface unavailable")
            return {}

        jar_bytes = _download_jar(self._ecosystem.canonical(ref.name), ref.version)
        if jar_bytes is None:
            return {}

        with tempfile.TemporaryDirectory(prefix="api_surface_") as workdir:
            jar_path = Path(workdir) / "artifact.jar"
            jar_path.write_bytes(jar_bytes)
            with zipfile.ZipFile(jar_path) as archive:
                class_names = [
                    name[: -len(".class")].replace("/", ".")
                    for name in archive.namelist()
                    if name.endswith(".class")
                    and "$" not in name
                    and not name.startswith("META-INF/")
                ]
            return _javap_surface(jar_path, class_names, self._timeout)


class MavenJarClassLister:
    """The class entries of an artifact's jar, from which `MavenEcosystem` derives code prefixes."""

    def __init__(self, store: SnapshotStore):
        self._store = store

    def class_entries(self, ref: PackageRef) -> list[str]:
        def fetch() -> list[str]:
            jar_bytes = _download_jar(ref.name, ref.version)
            if jar_bytes is None:
                # Raised, not recorded: an empty list would replay as "no packages".
                raise LookupError(f"no jar for {ref} on Maven Central")
            with zipfile.ZipFile(io.BytesIO(jar_bytes)) as archive:
                return sorted(name for name in archive.namelist() if name.endswith(".class"))

        return self._store.fetch(JAR_CLASSES_SOURCE, f"maven/{ref.name}@{ref.version}", fetch)


class PyPIWheelImportRoots:
    """The import roots a release's wheel installs, from which `PyPIEcosystem` derives code prefixes."""

    def __init__(self, store: SnapshotStore):
        self._store = store

    def import_roots(self, ref: PackageRef) -> list[str]:
        def fetch() -> list[str]:
            wheel_bytes = _download_wheel(ref.name, ref.version)
            if wheel_bytes is None:
                return []
            with zipfile.ZipFile(io.BytesIO(wheel_bytes)) as archive:
                return _wheel_import_roots(archive.namelist(), _top_level_txt(archive))

        return self._store.fetch(WHEEL_IMPORT_ROOTS_SOURCE, f"pypi/{ref.name}@{ref.version}", fetch)


def _wheel_import_roots(entries: list[str], top_level_txt: str | None) -> list[str]:
    """Public top-level modules of a wheel.

    setuptools writes them to `top_level.txt`; other build backends (hatchling, flit)
    do not, so the wheel's file list stands in, which is the list RECORD holds.
    """
    if top_level_txt is not None:
        names = {line.strip().split("/")[0] for line in top_level_txt.splitlines()}
    else:
        names = {
            entry.split("/")[0] if "/" in entry else entry.removesuffix(".py")
            for entry in entries
            if ("/" in entry or entry.endswith(".py"))
            and not entry.split("/")[0].endswith((".dist-info", ".data"))
        }
    return sorted(name for name in names if name.isidentifier() and not name.startswith("_"))


def _top_level_txt(archive: zipfile.ZipFile) -> str | None:
    for entry in archive.namelist():
        directory, _, file_name = entry.partition("/")
        if directory.endswith(".dist-info") and file_name == "top_level.txt":
            return archive.read(entry).decode("utf-8")
    return None


def _download_wheel(name: str, version: str) -> bytes | None:
    """A wheel of the release, preferring a pure-Python one; None when PyPI has no wheel.

    Any other failure raises, so a network error is never recorded as "no wheel".
    """
    with httpx.Client(timeout=60.0, follow_redirects=True) as client:
        response = client.get(f"{PYPI_JSON}/{name}/{version}/json")
        if response.status_code == 404:
            return None
        response.raise_for_status()
        wheels = [file for file in response.json()["urls"] if file["packagetype"] == "bdist_wheel"]
        if not wheels:
            return None
        chosen = min(wheels, key=lambda file: (not file["filename"].endswith("-none-any.whl"), file["size"]))
        download = client.get(chosen["url"])
        download.raise_for_status()
        return download.content


def _download_jar(coordinates: str, version: str | None) -> bytes | None:
    if version is None:
        return None
    group, artifact = coordinates.split(":")
    url = f"{MAVEN_CENTRAL}/{group.replace('.', '/')}/{artifact}/{version}/{artifact}-{version}.jar"
    try:
        response = httpx.get(url, follow_redirects=True, timeout=60.0)
        response.raise_for_status()
        return response.content
    except Exception as exc:
        logger.warning("Could not download %s: %s", url, exc)
        return None


def _javap_surface(jar_path: Path, class_names: list[str], timeout: float) -> dict:
    surface: dict[str, dict] = {}
    for batch_start in range(0, len(class_names), 100):
        batch = class_names[batch_start : batch_start + 100]
        try:
            completed = subprocess.run(
                ["javap", "-public", "-classpath", str(jar_path), *batch],
                check=False,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            logger.warning("javap timed out on %s", jar_path)
            break
        surface.update(parse_javap(completed.stdout))
    return surface


def parse_javap(output: str) -> dict[str, dict]:
    """Turn `javap -public` output into `{dotted.Type.member: {...}}`, methods and fields."""
    surface: dict[str, dict] = {}
    current_type: str | None = None

    for raw in output.splitlines():
        line = raw.strip().rstrip(";")
        if not line or line.startswith("Compiled from"):
            continue

        if line.endswith("{"):
            current_type = _type_name(line)
            if current_type:
                surface[current_type] = {"kind": "class", "parameters": []}
            continue
        if line == "}":
            current_type = None
            continue
        if current_type is None:
            continue

        member, parameters = _member_signature(line, current_type)
        if member:
            surface[f"{current_type}.{member}"] = {
                "kind": "method",
                "parameters": parameters,
            }
        elif field := _field_name(line):
            surface[f"{current_type}.{field}"] = {"kind": "attribute", "parameters": []}
    return surface


def _type_name(line: str) -> str | None:
    declaration = line[:-1].strip()
    for separator in (" extends ", " implements "):
        declaration = declaration.split(separator)[0]
    tokens = declaration.split()
    return tokens[-1].split("<")[0] if tokens else None


_JAVA_IDENTIFIER = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")


def _field_name(line: str) -> str | None:
    """`public static final int DEFAULT_TIMEOUT` declares a field; `static {}` declares none."""
    if "(" in line:
        return None
    name = line.split()[-1]
    return name if _JAVA_IDENTIFIER.fullmatch(name) else None


def _member_signature(line: str, current_type: str) -> tuple[str | None, list[str]]:
    if "(" not in line:
        return None, []
    head, _, tail = line.partition("(")
    parameters = [p.strip() for p in tail.split(")")[0].split(",") if p.strip()]
    name = head.split()[-1].split("<")[0] if head.split() else ""
    if not name:
        return None, []
    # javap spells a constructor with the fully-qualified type name. CodeQL reports
    # it as `SimpleType.SimpleType`, so use the simple name or the two never match.
    if name == current_type:
        name = current_type.rsplit(".", 1)[-1]
    return name, parameters
