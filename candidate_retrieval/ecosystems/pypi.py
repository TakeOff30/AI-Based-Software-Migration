from __future__ import annotations

import re
from typing import ClassVar

from packaging.version import InvalidVersion, Version

from candidate_retrieval.ecosystems.base import (
    Ecosystem,
    ImportRootReader,
    PackageRef,
    validated_prefixes,
)
from utils.code_retrieval import dotted_api_path, import_name_for

#: Every *use* of a member, not only calls. Restricting this to `getACall()` missed
#: `from numpy import NaN` — a constant is never called — and a benchmark migration
#: failed with an empty plan as a direct result. Constants, subclassed bases, type
#: annotations and bare imports are all breaking-change surface, so they are matched
#: the same way. (Predicted in CASE_STUDY_PLAN.md §4.5; confirmed on
#: Arkenan/fiuba_opiniones_de_curso.)
#:
#: Members are matched at *any depth* of the API graph, not only directly under
#: the import root: `from pymodbus.client.sync import ModbusTcpClient` gives the
#: depth-1 node `client` no source expression at all, so a root-only query
#: reported zero usage on rimek/fatek-fbs-lib. Successor edges also cover
#: members of returned objects (`ModbusTcpClient(...).read_coils`). Rows that
#: share a location (one per node on the same statement) are collapsed
#: downstream to the most specific member.
_QUERY_TEMPLATE = """/**
 * @name Extract Python Library Usage Dynamically
 * @description Finds every use of a member reachable from dynamically injected import roots.
 * @kind table
 * @id python/extract-dynamic-library-api
 */

import python
import semmle.python.ApiGraphs

from API::Node use, string member, Location loc
where
  use = API::moduleImport([{roots}]).getASuccessor*().getMember(member) and
  (
    // where the member enters the code: attribute access or import
    loc = use.asSource().getLocation()
    or
    // where an imported name is called: `ModbusTcpClient(address, port)`
    loc = use.getACall().getLocation()
  )

select loc.getFile().getAbsolutePath() as filePath,
       loc.getStartLine() as startLine,
       loc.getEndLine() as endLine,
       member as memberName,
       // `moduleImport("django").getMember("conf")...`: folded downstream to the
       // dotted name the API surface is keyed by, so a row can be judged
       // removed/kept against the package's two versions.
       use.getPath() as apiPath
"""

#: Import roots whose submodule is a redirect to other distributions: Flask < 1.0
#: resolved `flask.ext.login` to Flask-Login, so those members are not Flask's API.
_EXTENSION_NAMESPACES = {"flask": "ext"}


class PyPIEcosystem(Ecosystem):
    """PyPI distributions.

    Import roots come from `import_map` when one is supplied — SALM's mined map
    covers ~9k distributions — then from the release's own wheel, and last from
    the small shared override table or the distribution name. The name alone is
    often wrong: `any-llm-sdk` installs `any_llm`.
    """

    name: ClassVar[str] = "pypi"
    purl_type: ClassVar[str] = "pypi"
    libraries_io_platform: ClassVar[str] = "PyPI"
    osv_ecosystem: ClassVar[str] = "PyPI"
    codeql_language: ClassVar[str] = "python"

    def __init__(
        self,
        *,
        import_map: dict[str, str] | None = None,
        import_root_reader: ImportRootReader | None = None,
    ):
        self._import_map = dict(import_map or {})
        self._import_root_reader = import_root_reader

    def canonical(self, name: str) -> str:
        canonical = name.strip().lower().replace("_", "-").replace(".", "-")
        if not canonical:
            raise ValueError("PyPI distribution name is empty")
        return canonical

    def code_prefixes(self, ref: PackageRef) -> list[str]:
        mapped = self._import_map.get(self.canonical(ref.name))
        if mapped:
            return [mapped]
        if self._import_root_reader is not None and ref.version is not None:
            roots = self._import_root_reader.import_roots(ref)
            if roots:
                return roots
        return [import_name_for(ref.name)]

    def purl_path(self, ref: PackageRef) -> str:
        return self.canonical(ref.name)

    def used_members(self, rows: list[dict[str, str]], ref: PackageRef) -> list[str]:
        """Dotted paths from the library's own import, reached by attribute access only.

        The query also follows returned values, subclasses and annotated instances, so
        `yaml.load(f).get` and a pydantic model's `password` field would otherwise count
        as the library's API. Instance methods (`FastAPI().include_router`) go too. The
        query keeps them because the migration reviewer needs them as breaking-change
        surface. It also reports every node of a chain, so `responses` is dropped where
        `responses.HTMLResponse` is used on the same line. Members under an extension
        namespace (`flask.ext.*`) belong to other distributions and are dropped as well.
        """
        roots = "|".join(re.escape(prefix) for prefix in self.code_prefixes(ref))
        attribute_chain = re.compile(rf'moduleImport\("(?P<root>{roots})"\)(?:\.getMember\("[^"]+"\))+')
        paths_by_line: dict[tuple[str, str], set[str]] = {}
        for row in rows:
            api_path = row.get("apiPath") or ""
            match = attribute_chain.fullmatch(api_path)
            if match:
                path = dotted_api_path(api_path).removeprefix(f"{match['root']}.")
                namespace = _EXTENSION_NAMESPACES.get(match["root"])
                if namespace and (path == namespace or path.startswith(f"{namespace}.")):
                    continue
                paths_by_line.setdefault((row["filePath"], row["startLine"]), set()).add(path)
        return super().used_members(
            [
                {"memberName": path}
                for paths in paths_by_line.values()
                for path in paths
                if not any(other.startswith(f"{path}.") for other in paths)
            ],
            ref,
        )

    def codeql_query(self, prefixes: list[str]) -> str:
        roots = ", ".join(f'"{prefix}"' for prefix in validated_prefixes(prefixes))
        return _QUERY_TEMPLATE.format(roots=roots)

    def version_key(self, version: str) -> tuple:
        """PEP 440 order. Unparseable strings sort last so they never win a pick."""
        try:
            return (0, Version(version))
        except InvalidVersion:
            return (1, version)

    def is_comparable(self, version: str) -> bool:
        return self.version_key(version)[0] == 0

    def is_prerelease(self, version: str) -> bool:
        """PEP 440 pre- and development releases; an unparseable string counts as one."""
        try:
            return Version(version).is_prerelease
        except InvalidVersion:
            return True
