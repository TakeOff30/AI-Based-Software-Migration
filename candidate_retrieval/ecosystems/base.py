"""Ecosystem-specific naming and code-location rules.

An `Ecosystem` answers the questions that differ between PyPI and Maven but that
every downstream stage needs: what is the canonical package name, what is its
`purl`, and which code prefixes identify its API inside a client codebase.

Registry, advisory and API-surface lookups are *not* here — they are separate
services that take an `Ecosystem` for its identity fields.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, Protocol


@dataclass(frozen=True)
class PackageRef:
    """A package in one ecosystem, optionally pinned to a version."""

    ecosystem: str
    name: str
    version: str | None = None

    def __str__(self) -> str:
        return f"{self.name}@{self.version}" if self.version else self.name


class JarClassLister(Protocol):
    """Lists the entry paths of an artifact's jar, so package prefixes can be derived."""

    def class_entries(self, ref: PackageRef) -> list[str]: ...


class ImportRootReader(Protocol):
    """Reads the top-level modules a PyPI release installs, from its wheel."""

    def import_roots(self, ref: PackageRef) -> list[str]: ...


_JAVA_SEGMENT = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")


def package_roots(entries: list[str]) -> list[str]:
    """Minimal set of package prefixes covering a jar's classes.

    A package is kept only when no ancestor of it also contains classes, so
    `org.apache.http` absorbs `org.apache.http.client`. Disjoint trees are all
    kept: a jar that shades a dependency legitimately spans several roots.
    """
    packages: set[str] = set()
    for entry in entries:
        if not entry.endswith(".class") or entry.startswith("META-INF/"):
            continue
        segments = entry.split("/")[:-1]
        if not segments or not all(_JAVA_SEGMENT.match(s) for s in segments):
            continue
        packages.add(".".join(segments))

    return sorted(
        package
        for package in packages
        if not any(package.startswith(f"{other}.") for other in packages if other != package)
    )


#: Prefixes are interpolated into CodeQL string literals. Anything that could close
#: one is rejected rather than escaped: no real module or package name needs it.
_UNSAFE_IN_QL_LITERAL = re.compile(r'["\\\n\r]')

CODEQL_PACK_ROOT = Path(__file__).resolve().parent.parent / "codeql_pack"


def validated_prefixes(prefixes: list[str]) -> list[str]:
    if not prefixes:
        raise ValueError("CodeQL query needs at least one code prefix")
    for prefix in prefixes:
        if not prefix or _UNSAFE_IN_QL_LITERAL.search(prefix):
            raise ValueError(f"Unsafe CodeQL prefix: {prefix!r}")
    return list(prefixes)


class Ecosystem(ABC):
    """Naming rules and code-prefix resolution for one package ecosystem."""

    name: ClassVar[str]
    purl_type: ClassVar[str]
    libraries_io_platform: ClassVar[str]
    osv_ecosystem: ClassVar[str]
    codeql_language: ClassVar[str]

    @abstractmethod
    def canonical(self, name: str) -> str:
        """Normalised package name; the key under which candidates are deduplicated."""

    @abstractmethod
    def code_prefixes(self, ref: PackageRef) -> list[str]:
        """Module or package prefixes a CodeQL query matches to find usage of `ref`."""

    @abstractmethod
    def purl_path(self, ref: PackageRef) -> str:
        """The namespace/name portion of the purl, without type or version."""

    @abstractmethod
    def codeql_query(self, prefixes: list[str]) -> str:
        """A `@kind table` query selecting filePath, startLine, endLine, memberName."""

    @abstractmethod
    def version_key(self, version: str) -> tuple:
        """Sort key placing `version` in this ecosystem's release order.

        Advisory ranges are half-open intervals over this order, so picking the
        nearest fixed release is a comparison rather than a judgement.
        """

    @abstractmethod
    def is_prerelease(self, version: str) -> bool:
        """An alpha, beta, release-candidate, development or snapshot build."""

    def is_comparable(self, version: str) -> bool:
        """Whether `version_key` places `version` by its meaning rather than as a fallback."""
        return True

    def used_members(self, rows: list[dict[str, str]], ref: PackageRef) -> list[str]:
        """The distinct members of `ref`'s own API that the CodeQL usage rows name."""
        return sorted({row["memberName"] for row in rows if row.get("memberName")})

    def codeql_pack_dir(self) -> Path:
        return CODEQL_PACK_ROOT / self.codeql_language

    def codeql_database_args(self) -> list[str]:
        """Extra `codeql database create` arguments beyond `--language`."""
        return []

    def ref(self, name: str, version: str | None = None) -> PackageRef:
        return PackageRef(self.name, self.canonical(name), version)

    def purl(self, ref: PackageRef) -> str:
        base = f"pkg:{self.purl_type}/{self.purl_path(ref)}"
        return f"{base}@{ref.version}" if ref.version else base
