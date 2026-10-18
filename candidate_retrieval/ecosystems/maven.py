from __future__ import annotations

import re
from typing import ClassVar

from candidate_retrieval.ecosystems.base import (
    Ecosystem,
    JarClassLister,
    PackageRef,
    package_roots,
    validated_prefixes,
)

_QUERY_TEMPLATE = """/**
 * @name Extract Java Library Usage Dynamically
 * @description Finds all calls, annotations, type uses and field accesses into types declared in dynamically injected packages.
 * @kind table
 * @id java/extract-dynamic-library-api
 */

import java

/**
 * `bindingset` because the package name always arrives bound from the call site:
 * `matches` alone cannot bind its receiver, so without it the query does not compile.
 */
bindingset[pkg]
predicate targetPackage(string pkg) {{
  {package_conditions}
}}

// Source declarations, so `TypeReference<Map<String, X>>` is named `TypeReference` as javap names it.
from Top use, RefType declaring, string member, string kind, Location loc
where
  (
    exists(Callable callee |
      kind = "call" and
      callee = use.(Call).getCallee().getSourceDeclaration() and
      declaring = callee.getDeclaringType() and
      member = declaring.getName() + "." + callee.getName())
    or
    exists(Annotation annotation |
      kind = "annotation" and
      use = annotation and
      declaring = annotation.getType().getSourceDeclaration() and
      member = declaring.getName())
    or
    exists(TypeAccess access |
      kind = "type" and
      use = access and
      declaring = access.getType().(RefType).getSourceDeclaration() and
      member = declaring.getName() and
      not exists(MethodCall c | c.getQualifier() = access) and
      not exists(FieldAccess f | f.getQualifier() = access))
    or
    exists(FieldAccess access, Field field |
      kind = "field" and
      use = access and
      field = access.getField() and
      declaring = field.getDeclaringType().getSourceDeclaration() and
      member = declaring.getName() + "." + field.getName())
  ) and
  targetPackage(declaring.getPackage().getName()) and
  loc = use.getLocation() and
  // Buildless extraction puts a constant inside an annotation in a phantom `.class` file at line 0.
  loc.getFile().isJavaSourceFile()

select loc.getFile().getAbsolutePath() as filePath,
       loc.getStartLine() as startLine,
       loc.getEndLine() as endLine,
       member as memberName,
       kind as useKind
"""


#: Maven's qualifier precedence. A release (no qualifier) sits between the
#: pre-release qualifiers and service packs, which is why an absent trailing
#: token has to compare as `_RELEASE_RANK` rather than as "smaller".
_RELEASE_RANK = 5
_UNKNOWN_RANK = 7
_QUALIFIER_RANKS = {
    "alpha": 0,
    "a": 0,
    "beta": 1,
    "b": 1,
    "milestone": 2,
    "m": 2,
    "rc": 3,
    "cr": 3,
    "snapshot": 4,
    "": _RELEASE_RANK,
    "final": _RELEASE_RANK,
    "ga": _RELEASE_RANK,
    "release": _RELEASE_RANK,
    "sp": 6,
}

_NUMBER_OR_WORD = re.compile(r"\d+|[a-z]+")
_RELEASE_TOKEN = (0, 0, _RELEASE_RANK, "")
_NUMERIC_ZERO = (1, 0, 0, "")


def _version_token(raw: str) -> tuple:
    if raw.isdigit():
        return (1, int(raw), 0, "")
    rank = _QUALIFIER_RANKS.get(raw, _UNKNOWN_RANK)
    return (0, 0, rank, raw if rank == _UNKNOWN_RANK else "")


class MavenEcosystem(Ecosystem):
    """Maven artifacts, addressed as ``groupId:artifactId``.

    Coordinates do not imply package names — `org.apache.httpcomponents:httpclient`
    ships `org.apache.http` — so prefixes are read from the artifact's own jar.
    """

    name: ClassVar[str] = "maven"
    purl_type: ClassVar[str] = "maven"
    libraries_io_platform: ClassVar[str] = "Maven"
    osv_ecosystem: ClassVar[str] = "Maven"
    codeql_language: ClassVar[str] = "java"

    def __init__(self, *, class_lister: JarClassLister | None = None):
        self._class_lister = class_lister

    def canonical(self, name: str) -> str:
        parts = [part.strip() for part in name.split(":")]
        if len(parts) != 2 or not all(parts):
            raise ValueError(f"Maven coordinates must be 'groupId:artifactId', got {name!r}")
        return ":".join(parts)

    def code_prefixes(self, ref: PackageRef) -> list[str]:
        if ref.version is None:
            raise ValueError(f"Maven prefixes need a pinned version, got {ref.name!r}")
        if self._class_lister is None:
            raise ValueError("MavenEcosystem was built without a JarClassLister")
        return package_roots(self._class_lister.class_entries(ref))

    def purl_path(self, ref: PackageRef) -> str:
        group, artifact = self.canonical(ref.name).split(":")
        return f"{group}/{artifact}"

    def codeql_query(self, prefixes: list[str]) -> str:
        conditions = "\n  or\n".join(
            f'  pkg = "{prefix}" or pkg.matches("{prefix}.%")'
            for prefix in validated_prefixes(prefixes)
        )
        return _QUERY_TEMPLATE.format(package_conditions=conditions.strip())

    def codeql_database_args(self) -> list[str]:
        """Java databases index source without compiling the client project."""
        return ["--build-mode=none"]

    def is_prerelease(self, version: str) -> bool:
        """An alpha, beta, milestone, release-candidate or snapshot build."""
        return any(
            token[0] == 0 and token[2] < _RELEASE_RANK for token in self.version_key(version)
        )

    def version_key(self, version: str) -> tuple:
        """Maven release order.

        Trailing null tokens are stripped *per dash-separated segment*, so `1.0`
        equals `1.0.0` and `1.0-SNAPSHOT` normalises to `1-snapshot`. A release
        sentinel terminates the key so a shorter version compares as a release
        against the other's qualifier: `1.0` > `1.0-rc1` but `1.0` < `1.0-sp1`.
        """
        tokens: list[tuple] = []
        for segment in version.lower().split("-"):
            segment_tokens = [_version_token(part) for part in _NUMBER_OR_WORD.findall(segment)]
            while segment_tokens and segment_tokens[-1] in (_NUMERIC_ZERO, _RELEASE_TOKEN):
                segment_tokens.pop()
            tokens.extend(segment_tokens)
        return tuple(tokens) + (_RELEASE_TOKEN,)
