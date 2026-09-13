from __future__ import annotations

from typing import ClassVar

from packaging.version import InvalidVersion, Version

from candidate_retrieval.ecosystems.base import Ecosystem, PackageRef, validated_prefixes
from utils.code_retrieval import import_name_for

_QUERY_TEMPLATE = """/**
 * @name Extract Python Library Usage Dynamically
 * @description Finds all calls into dynamically injected import roots.
 * @kind table
 * @id python/extract-dynamic-library-api
 */

import python
import semmle.python.ApiGraphs

from API::CallNode callNode, string member, Location loc
where
  callNode = API::moduleImport([{roots}]).getMember(member).getACall() and
  loc = callNode.getLocation()

select loc.getFile().getAbsolutePath() as filePath,
       loc.getStartLine() as startLine,
       loc.getEndLine() as endLine,
       member as memberName
"""


class PyPIEcosystem(Ecosystem):
    """PyPI distributions.

    Import roots come from `import_map` when one is supplied — SALM's mined map
    covers ~9k distributions — and fall back to the small shared override table.
    """

    name: ClassVar[str] = "pypi"
    purl_type: ClassVar[str] = "pypi"
    libraries_io_platform: ClassVar[str] = "PyPI"
    osv_ecosystem: ClassVar[str] = "PyPI"
    codeql_language: ClassVar[str] = "python"

    def __init__(self, *, import_map: dict[str, str] | None = None):
        self._import_map = dict(import_map or {})

    def canonical(self, name: str) -> str:
        canonical = name.strip().lower().replace("_", "-").replace(".", "-")
        if not canonical:
            raise ValueError("PyPI distribution name is empty")
        return canonical

    def code_prefixes(self, ref: PackageRef) -> list[str]:
        mapped = self._import_map.get(self.canonical(ref.name))
        return [mapped or import_name_for(ref.name)]

    def purl_path(self, ref: PackageRef) -> str:
        return self.canonical(ref.name)

    def codeql_query(self, prefixes: list[str]) -> str:
        roots = ", ".join(f'"{prefix}"' for prefix in validated_prefixes(prefixes))
        return _QUERY_TEMPLATE.format(roots=roots)

    def version_key(self, version: str) -> tuple:
        """PEP 440 order. Unparseable strings sort last so they never win a pick."""
        try:
            return (0, Version(version))
        except InvalidVersion:
            return (1, version)
