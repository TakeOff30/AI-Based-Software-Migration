"""Which reference tests reach an outgoing library: the tests the regression set leaves out.

A test reaches the library when its own text names it, when it refers to a file-level name whose
definition reaches it (an import, a field, a helper, a fixture, followed transitively), or when setup
code that runs before it does (a setup method, an autouse fixture, a class decorator, import-time code).
In Python, fixtures of the conftest.py files above a test and names imported from other test modules are
followed too; production modules are not, since their use of the library is what the migration changes.
Java base classes are not followed. A file that cannot be read this way, or a test not found in its
file, counts as reaching the library.
"""

from __future__ import annotations

import ast
import re
from abc import ABC, abstractmethod
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

import tree_sitter_java
from tree_sitter import Language, Node, Parser

from utils.source_paths import is_test_path

#: A ref that marks a unit as reaching the library through something read from another file.
REACHES = "<reaches the library>"


@dataclass(frozen=True)
class Unit:
    text: str
    refs: frozenset[str]


@dataclass
class Scope:
    definitions: dict[str, list[Unit]] = field(default_factory=lambda: defaultdict(list))
    setup: list[Unit] = field(default_factory=list)
    parent: Scope | None = None

    def chain(self) -> list[Scope]:
        return [self] + (self.parent.chain() if self.parent else [])


class Unresolvable(Exception):
    """The file's tests cannot be told apart (a parse error, a wildcard import of the library)."""


class FileReach(ABC):
    """The tests of one file, each with the scope its names resolve in."""

    def __init__(self, text: str, mentions: re.Pattern[str]) -> None:
        self._mentions = mentions
        self.module = Scope()
        self.tests: dict[str, list[tuple[Unit, Scope]]] = defaultdict(list)
        self._read(text)

    @abstractmethod
    def _read(self, text: str) -> None: ...

    @staticmethod
    @abstractmethod
    def test_key(node_part: str) -> str:
        """The key `tests` uses for a node id's part after the file path."""

    def reaching(self, node_parts: Iterable[str]) -> set[str]:
        return {part for part in node_parts if self._reaches(self.test_key(part))}

    def _reaches(self, key: str) -> bool:
        found = self.tests.get(key)
        if not found:
            return True
        return any(self._unit_reaches(unit, scope) for unit, scope in found)

    def _unit_reaches(self, unit: Unit, scope: Scope) -> bool:
        touching = self.touching_names(scope)
        return self._direct(unit, touching) or any(
            self._direct(setup, touching) for each in scope.chain() for setup in each.setup
        )

    def _direct(self, unit: Unit, touching: set[str]) -> bool:
        return bool(self._mentions.search(unit.text) or unit.refs & touching)

    def touching_names(self, scope: Scope) -> set[str]:
        definitions: dict[str, list[Unit]] = defaultdict(list)
        for each in scope.chain():
            for name, units in each.definitions.items():
                definitions[name].extend(units)
        touching = {REACHES}
        changed = True
        while changed:
            changed = False
            for name, units in definitions.items():
                if name not in touching and any(self._direct(unit, touching) for unit in units):
                    touching.add(name)
                    changed = True
        return touching

    def module_reaches_everything(self) -> bool:
        """Code that runs when the file is imported reaches the library."""
        touching = self.touching_names(self.module)
        return any(self._direct(unit, touching) for unit in self.module.setup)


# --- Python ---------------------------------------------------------------------------------------

_PY_SETUP = frozenset({
    "setUp", "tearDown", "setUpClass", "tearDownClass", "setup_method", "teardown_method", "setup_class",
    "teardown_class", "setup_module", "teardown_module", "setup_function", "teardown_function",
})


class PythonFileReach(FileReach):
    def __init__(self, text: str, mentions: re.Pattern[str], *, project: PythonProject | None = None,
                 path: str = "") -> None:
        self._project, self._path = project, path
        super().__init__(text, mentions)

    @staticmethod
    def test_key(node_part: str) -> str:
        return node_part.split("[", 1)[0]

    def _read(self, text: str) -> None:
        try:
            tree = ast.parse(text)
        except SyntaxError as exc:
            raise Unresolvable(str(exc)) from exc
        self._lines = text.splitlines()
        for statement in self._flatten(tree.body):
            self._add(statement, self.module, prefix="")

    def _flatten(self, body: list[ast.stmt]) -> Iterable[ast.stmt]:
        for statement in body:
            if isinstance(statement, (ast.If, ast.Try)):
                nested = statement.body + statement.orelse + getattr(statement, "finalbody", [])
                nested += [s for handler in getattr(statement, "handlers", []) for s in handler.body]
                yield from self._flatten(nested)
            else:
                yield statement

    def _add(self, statement: ast.stmt, scope: Scope, prefix: str) -> None:
        unit = self._unit(statement)
        if isinstance(statement, (ast.Import, ast.ImportFrom)):
            for alias in statement.names:
                if alias.name == "*":
                    if self._mentions.search(unit.text):
                        raise Unresolvable("a wildcard import of the library")
                    continue
                bound = alias.asname or (alias.name.split(".")[0] if isinstance(statement, ast.Import) else alias.name)
                reaches = isinstance(statement, ast.ImportFrom) and self._imported_reaches(statement, alias.name)
                scope.definitions[bound].append(Unit(unit.text, unit.refs | {REACHES}) if reaches else unit)
        elif isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if statement.name.startswith("test"):
                self.tests[prefix + statement.name].append((unit, scope))
            elif statement.name in _PY_SETUP or _is_autouse(statement):
                scope.setup.append(unit)
            else:
                scope.definitions[statement.name].append(unit)
        elif isinstance(statement, ast.ClassDef):
            scope.definitions[statement.name].append(unit)
            if any(isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)) and s.name.startswith("test")
                   for s in statement.body):
                inner = Scope(parent=scope)
                inner.setup.append(self._header(statement))
                for member in statement.body:
                    self._add(member, inner, prefix=f"{prefix}{statement.name}::")
        elif isinstance(statement, (ast.Assign, ast.AnnAssign)):
            targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
            names = [t.id for t in targets if isinstance(t, ast.Name)]
            if len(names) < len(targets) or "pytestmark" in names:
                scope.setup.append(unit)
            for name in names:
                scope.definitions[name].append(unit)
        else:
            scope.setup.append(unit)

    def _unit(self, node: ast.AST) -> Unit:
        first = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
        text = "\n".join(self._lines[first - 1:node.end_lineno])
        refs: set[str] = set()
        for sub in ast.walk(node):
            if isinstance(sub, ast.Name):
                refs.add(sub.id)
            elif isinstance(sub, ast.Attribute):
                refs.add(sub.attr)
            elif isinstance(sub, ast.arg):
                refs.add(sub.arg)
            elif isinstance(sub, ast.ImportFrom) and sub is not node:
                if any(self._imported_reaches(sub, alias.name) for alias in sub.names):
                    refs.add(REACHES)
        return Unit(text, frozenset(refs))

    def _imported_reaches(self, node: ast.ImportFrom, name: str) -> bool:
        return self._project is not None and self._project.import_reaches(self._path, node, name)

    def _header(self, node: ast.ClassDef) -> Unit:
        parts: list[ast.AST] = [*node.decorator_list, *node.bases, *node.keywords]
        refs = {sub.id for part in parts for sub in ast.walk(part) if isinstance(sub, ast.Name)}
        text = "\n".join(ast.unparse(part) for part in parts)
        return Unit(text, frozenset(refs))


def _is_autouse(function: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return any(
        isinstance(d, ast.Call) and any(k.arg == "autouse" and getattr(k.value, "value", False) for k in d.keywords)
        for d in function.decorator_list
    )


class PythonProject:
    """The repository's Python test modules, each read once: conftest scopes and test helpers."""

    def __init__(self, root: Path, mentions: re.Pattern[str]) -> None:
        self._root, self._mentions = root, mentions
        #: Module path -> its module-level names that reach the library; None when all of them do.
        self._exports: dict[str, set[str] | None] = {}
        self._conftests: dict[PurePosixPath, Scope | None] = {}

    def reach(self, path: str, text: str) -> PythonFileReach:
        reach = PythonFileReach(text, self._mentions, project=self, path=path)
        directory = PurePosixPath(path).parent
        reach.module.parent = self._conftest_scope(directory.parent if PurePosixPath(path).name == "conftest.py"
                                                   else directory)
        return reach

    def import_reaches(self, importer: str, node: ast.ImportFrom, name: str) -> bool:
        module = self._module_path(importer, node.module, node.level)
        if module is not None:
            exports = self._touching_exports(module)
            if exports is None or name in exports:
                return True
        submodule = self._module_path(importer, f"{node.module}.{name}" if node.module else name, node.level)
        return submodule is not None and self._touching_exports(submodule) != set()

    def _module_path(self, importer: str, module: str | None, level: int) -> str | None:
        base = PurePosixPath()
        if level:
            base = PurePosixPath(importer).parent
            for _ in range(level - 1):
                base = base.parent
        parts = module.split(".") if module else []
        for candidate in (base.joinpath(*parts).with_suffix(".py") if parts else None, base.joinpath(*parts, "__init__.py")):
            if candidate is not None and is_test_path(candidate) and (self._root / candidate).is_file():
                return candidate.as_posix()
        return None

    def _touching_exports(self, module: str) -> set[str] | None:
        if module in self._exports:
            return self._exports[module]
        self._exports[module] = set()
        try:
            reach = PythonFileReach(self._read(module), self._mentions, project=self, path=module)
            exports = None if reach.module_reaches_everything() else reach.touching_names(reach.module) - {REACHES}
        except Unresolvable:
            exports = None
        self._exports[module] = exports
        return exports

    def _conftest_scope(self, directory: PurePosixPath) -> Scope | None:
        if directory in self._conftests:
            return self._conftests[directory]
        parent = None if directory == PurePosixPath(".") else self._conftest_scope(directory.parent)
        scope = parent
        conftest = directory / "conftest.py"
        if (self._root / conftest).is_file():
            try:
                reach = PythonFileReach(self._read(conftest.as_posix()), self._mentions, project=self,
                                        path=conftest.as_posix())
                reach.module.parent = parent
                scope = reach.module
            except Unresolvable:
                scope = Scope(setup=[Unit("", frozenset({REACHES}))], parent=parent)
        self._conftests[directory] = scope
        return scope

    def _read(self, path: str) -> str:
        return (self._root / path).read_text(encoding="utf-8", errors="replace")


# --- Java -----------------------------------------------------------------------------------------

_JAVA = Language(tree_sitter_java.language())
_JAVA_TEST = frozenset({"Test", "ParameterizedTest", "RepeatedTest", "TestFactory", "TestTemplate"})
_JAVA_SETUP = frozenset({"Before", "BeforeEach", "BeforeClass", "BeforeAll", "After", "AfterEach", "AfterClass",
                         "AfterAll", "Rule", "ClassRule"})
_JAVA_HEADER = frozenset({"modifiers", "superclass", "super_interfaces", "extends_interfaces"})
_JAVA_TYPES = frozenset({"class_declaration", "interface_declaration", "enum_declaration", "record_declaration"})


class JavaFileReach(FileReach):
    @staticmethod
    def test_key(node_part: str) -> str:
        return node_part.split("[", 1)[0].rsplit("::", 1)[-1]

    def _read(self, text: str) -> None:
        root = Parser(_JAVA).parse(text.encode("utf-8")).root_node
        if root.has_error:
            raise Unresolvable("the file does not parse")
        module = Scope()
        for child in root.children:
            if child.type == "import_declaration":
                self._add_import(child, module)
            elif child.type in _JAVA_TYPES:
                self._add_type(child, module)

    def _add_import(self, node: Node, scope: Scope) -> None:
        unit = _java_unit(node)
        if any(c.type == "asterisk" for c in node.children):
            if self._mentions.search(unit.text):
                raise Unresolvable("a wildcard import of the library")
            return
        names = [c for c in node.children if c.type in ("scoped_identifier", "identifier")]
        if names:
            scope.definitions[_text(names[-1]).rsplit(".", 1)[-1]].append(unit)

    def _add_type(self, node: Node, scope: Scope) -> None:
        name = node.child_by_field_name("name")
        body = node.child_by_field_name("body")
        if name is not None:
            scope.definitions[_text(name)].append(_java_unit(node))
        if body is None:
            return
        inner = Scope(parent=scope)
        header = [c for c in node.children if c.type in _JAVA_HEADER]
        inner.setup.append(Unit(" ".join(_text(c) for c in header),
                                frozenset(r for c in header for r in _java_refs(c))))
        superclass = node.child_by_field_name("superclass")
        junit3 = superclass is not None and "TestCase" in _text(superclass)
        for member in body.children:
            self._add_member(member, inner, junit3)

    def _add_member(self, member: Node, scope: Scope, junit3: bool) -> None:
        unit = _java_unit(member)
        annotations = _annotations(member)
        if member.type == "method_declaration":
            name = _text(member.child_by_field_name("name"))
            if annotations & _JAVA_TEST or (junit3 and name.startswith("test")):
                self.tests[name].append((unit, scope))
            elif annotations & _JAVA_SETUP or (junit3 and name in ("setUp", "tearDown")):
                scope.setup.append(unit)
            else:
                scope.definitions[name].append(unit)
        elif member.type == "field_declaration":
            if annotations & _JAVA_SETUP:
                scope.setup.append(unit)
            for declarator in member.children:
                if declarator.type == "variable_declarator":
                    scope.definitions[_text(declarator.child_by_field_name("name"))].append(unit)
        elif member.type in _JAVA_TYPES:
            self._add_type(member, scope)
        elif member.type in ("constructor_declaration", "static_initializer", "block"):
            scope.setup.append(unit)


def _text(node: Node) -> str:
    return node.text.decode("utf-8")


def _java_refs(node: Node) -> set[str]:
    refs: set[str] = set()
    stack = [node]
    while stack:
        current = stack.pop()
        if current.type in ("identifier", "type_identifier"):
            refs.add(_text(current))
        stack.extend(current.children)
    return refs


def _java_unit(node: Node) -> Unit:
    return Unit(_text(node), frozenset(_java_refs(node)))


def _annotations(member: Node) -> set[str]:
    modifiers = next((c for c in member.children if c.type == "modifiers"), None)
    if modifiers is None:
        return set()
    found = set()
    for annotation in modifiers.children:
        if annotation.type in ("marker_annotation", "annotation"):
            found.add(_text(annotation.child_by_field_name("name")).rsplit(".", 1)[-1])
    return found


# --- entry point ----------------------------------------------------------------------------------


def source_touching_tests(root: Path, node_ids: Iterable[str], names: Iterable[str], ecosystem: str) -> list[str]:
    """The node ids (`<file relative to root>::<test>`) whose test reaches any of `names`."""
    # `_` separates words here: `litellm_completion` is the library's glue, `my_litellm_like` too.
    mentions = re.compile(r"(?<![A-Za-z0-9])(" + "|".join(re.escape(n) for n in names) + r")(?![A-Za-z0-9])")
    project = PythonProject(root, mentions) if ecosystem == "pypi" else None
    by_file: dict[str, list[str]] = defaultdict(list)
    for node in node_ids:
        path, _, part = node.partition("::")
        by_file[path].append(part)
    reaching: list[str] = []
    for path, parts in by_file.items():
        text = (root / path).read_text(encoding="utf-8", errors="replace")
        if project is None and not mentions.search(text):
            continue
        try:
            found = (project.reach(path, text) if project else JavaFileReach(text, mentions)).reaching(parts)
        except Unresolvable:
            found = set(parts)
        reaching += [f"{path}::{part}" for part in parts if part in found]
    return sorted(reaching)
