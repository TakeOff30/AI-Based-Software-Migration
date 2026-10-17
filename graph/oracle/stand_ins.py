"""Harness code that stands in for a library or for the code under test.

The oracle check (``base.py``) keeps a test's names, asserts and skips. It does not
look at what the harness around them does, so a conftest could replace the target
library with a fake module and every test would pass against the fake. This check
compares the harness facts of a test source file before and after an edit and
refuses the ones that only a stand-in needs:

- ``sys_modules_write``: a new write to ``sys.modules`` (assignment, ``del``,
  ``update``/``setdefault``/``pop``, ``monkeypatch.setitem``, ``patch.dict``).
- ``module_type_stub``: a new ``types.ModuleType(...)`` named after a library, or
  with a computed name.
- ``library_patched_globally``: a new patch of a source or target library module at
  module scope or inside an autouse fixture, where it reaches every test.
- ``own_module_patched``: a new patch of the project's own modules, in any scope;
  replacing a patch target that named the outgoing library (``lm.litellm_completion``
  -> ``lm.any_llm_completion``) is a rename, not a new patch.
- ``pytest_hook_added``: a new ``pytest_*`` hook, ``pytest_plugins``,
  ``collect_ignore`` or ``collect_ignore_glob``.
- ``skip_added``: a new skip/xfail call in a fixture or helper (skips inside tests are
  the oracle check's job).
"""

from __future__ import annotations

import ast
from abc import ABC, abstractmethod
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field

from graph.oracle.base import OracleViolation

_PATCH_CALLS = frozenset({"patch", "object", "multiple"})
_SYS_MODULES_METHODS = frozenset({"update", "setdefault", "pop", "popitem", "clear", "__setitem__", "__delitem__"})
_COLLECTION_NAMES = frozenset({"pytest_plugins", "collect_ignore", "collect_ignore_glob"})
_SKIP_CALLS = frozenset({"skip", "xfail", "importorskip", "skipTest"})


class StandInChecker(ABC):
    @abstractmethod
    def compare(self, before: str, after: str) -> list[OracleViolation]:
        """Violations the edit from ``before`` to ``after`` adds; a file that does not parse adds none."""


class NoStandInRules(StandInChecker):
    """Ecosystems without stand-in rules yet."""

    def compare(self, before: str, after: str) -> list[OracleViolation]:
        return []


@dataclass
class _HarnessFacts:
    sys_modules_writes: int = 0
    module_stubs: list[str] = field(default_factory=list)
    global_library_patches: Counter = field(default_factory=Counter)
    own_patches: Counter = field(default_factory=Counter)
    hooks: Counter = field(default_factory=Counter)
    helper_skips: int = 0


def _dotted(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return f"{base}.{node.attr}" if base else None
    return None


def _last(dotted: str | None) -> str:
    return dotted.rsplit(".", 1)[-1] if dotted else ""


def _imports(tree: ast.Module) -> dict[str, set[str]]:
    """Local name -> every qualified name it is imported as (`try: import a` / `except: import b as a`)."""
    bound: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                bound.setdefault(alias.asname or root, set()).add(alias.name if alias.asname else root)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            for alias in node.names:
                bound.setdefault(alias.asname or alias.name, set()).add(f"{node.module}.{alias.name}")
    return bound


def _string(node: ast.AST | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _is_sys_modules(node: ast.AST) -> bool:
    return _dotted(node) == "sys.modules" or _string(node) == "sys.modules"


def _is_autouse_fixture(function: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for decorator in function.decorator_list:
        if isinstance(decorator, ast.Call) and _last(_dotted(decorator.func)) == "fixture":
            if any(k.arg == "autouse" and isinstance(k.value, ast.Constant) and k.value.value for k in decorator.keywords):
                return True
    return False


class PythonStandInChecker(StandInChecker):
    def __init__(self, source_roots: Sequence[str], target_roots: Sequence[str], own_roots: Sequence[str]) -> None:
        self._source_roots = tuple(source_roots)
        self._library_roots = tuple(source_roots) + tuple(target_roots)
        self._own_roots = tuple(own_roots)

    def compare(self, before: str, after: str) -> list[OracleViolation]:
        old, new = self._facts(before), self._facts(after)
        if new is None:
            return []
        old = old or _HarnessFacts()
        violations: list[OracleViolation] = []
        if new.sys_modules_writes > old.sys_modules_writes:
            violations.append(OracleViolation(
                "sys_modules_write", f"{new.sys_modules_writes - old.sys_modules_writes} new write(s) to sys.modules"))
        if added := sorted((Counter(new.module_stubs) - Counter(old.module_stubs)).elements()):
            violations.append(OracleViolation("module_type_stub", f"new module object(s) {added}"))
        if added := sorted((new.global_library_patches - old.global_library_patches).elements()):
            violations.append(OracleViolation(
                "library_patched_globally", f"{added} patched at module scope or in an autouse fixture"))
        if added := self._new_own_patches(old.own_patches, new.own_patches):
            violations.append(OracleViolation("own_module_patched", f"new patch of the code under test: {added}"))
        if added := sorted((new.hooks - old.hooks).elements()):
            violations.append(OracleViolation("pytest_hook_added", f"{added} change what pytest collects or reports"))
        if new.helper_skips > old.helper_skips:
            violations.append(OracleViolation("skip_added", "a fixture or helper now skips"))
        return violations

    def _new_own_patches(self, old: Counter, new: Counter) -> list[str]:
        added = sorted((new - old).elements())
        renamed = sum(
            count for target, count in (old - new).items()
            if any(root in target.lower() for root in self._source_roots)
        )
        return added[renamed:]

    def _facts(self, source: str) -> _HarnessFacts | None:
        try:
            tree = ast.parse(source)
        except SyntaxError:
            return None
        facts = _HarnessFacts()
        imports = _imports(tree)
        for statement in tree.body:
            if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)) and statement.name.startswith("pytest_"):
                facts.hooks[statement.name] += 1
            if isinstance(statement, ast.Assign):
                for target in statement.targets:
                    if isinstance(target, ast.Name) and target.id in _COLLECTION_NAMES:
                        facts.hooks[target.id] += 1
        self._walk(tree.body, imports, facts, global_scope=True, in_test=False)
        return facts

    def _walk(self, body: list[ast.stmt], imports: dict[str, set[str]], facts: _HarnessFacts, *, global_scope: bool,
              in_test: bool) -> None:
        for statement in body:
            self._statement(statement, imports, facts, global_scope=global_scope, in_test=in_test)

    def _statement(self, statement: ast.stmt, imports: dict[str, set[str]], facts: _HarnessFacts, *, global_scope: bool,
                   in_test: bool) -> None:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
            scope = {"global_scope": _is_autouse_fixture(statement), "in_test": in_test or statement.name.startswith("test")}
            for decorator in statement.decorator_list:
                for node in ast.walk(decorator):
                    self._visit(node, imports, facts, **scope)
            self._walk(statement.body, imports, facts, **scope)
            return
        if isinstance(statement, ast.ClassDef):
            self._walk(statement.body, imports, facts, global_scope=global_scope, in_test=in_test)
            return
        nested: list[ast.stmt] = []
        for node in _same_scope_nodes(statement, nested):
            self._visit(node, imports, facts, global_scope=global_scope, in_test=in_test)
        for definition in nested:
            self._statement(definition, imports, facts, global_scope=global_scope, in_test=in_test)

    def _visit(self, node: ast.AST, imports: dict[str, set[str]], facts: _HarnessFacts, *, global_scope: bool,
               in_test: bool) -> None:
        if isinstance(node, (ast.Assign, ast.AugAssign, ast.Delete)):
            targets = node.targets if isinstance(node, (ast.Assign, ast.Delete)) else [node.target]
            for target in targets:
                if isinstance(target, ast.Subscript) and _is_sys_modules(target.value):
                    facts.sys_modules_writes += 1
                elif isinstance(target, ast.Attribute) and not isinstance(node, ast.Delete):
                    self._record_patch(self._resolve(target.value, imports), facts, global_scope)
            return
        if not isinstance(node, ast.Call):
            return
        callee = _dotted(node.func) or ""
        name = _last(callee)
        if isinstance(node.func, ast.Attribute) and _is_sys_modules(node.func.value) and name in _SYS_MODULES_METHODS:
            facts.sys_modules_writes += 1
        elif name in ("setitem", "delitem", "dict") and node.args and _is_sys_modules(node.args[0]):
            facts.sys_modules_writes += 1
        elif name == "ModuleType":
            module_name = _string(node.args[0]) if node.args else None
            if module_name is None or self._is_library(module_name):
                facts.module_stubs.append(module_name or "<computed>")
        elif name == "setattr" and node.args:
            first = node.args[0]
            self._record_patch(_string(first) or self._resolve(first, imports), facts, global_scope)
        elif name in _PATCH_CALLS and ("patch" in callee.split(".") or name == "patch") and node.args:
            first = node.args[0]
            target = _string(first) if name == "patch" else self._resolve(first, imports)
            self._record_patch(target, facts, global_scope)
        elif name in _SKIP_CALLS and not in_test:
            facts.helper_skips += 1

    def _record_patch(self, target: str | None, facts: _HarnessFacts, global_scope: bool) -> None:
        if not target:
            return
        if global_scope and self._is_library(target):
            facts.global_library_patches[target] += 1
        if _root(target) in self._own_roots:
            facts.own_patches[target] += 1

    def _is_library(self, qualified: str) -> bool:
        return _root(qualified) in self._library_roots

    def _resolve(self, node: ast.AST, imports: dict[str, set[str]]) -> str | None:
        """The qualified name `node` refers to; a library binding wins when a name is bound several times."""
        dotted = _dotted(node)
        if dotted is None:
            return None
        root, _, rest = dotted.partition(".")
        origins = sorted(imports.get(root, ()), key=lambda origin: not self._is_library(origin))
        if not origins:
            return None
        return f"{origins[0]}.{rest}" if rest else origins[0]


def _root(qualified: str) -> str:
    return qualified.split(".", 1)[0]


def _same_scope_nodes(statement: ast.stmt, nested: list[ast.stmt]) -> list[ast.AST]:
    """Nodes that run in the statement's own scope; function and class definitions go to ``nested``."""
    found: list[ast.AST] = []
    stack: list[ast.AST] = [statement]
    while stack:
        node = stack.pop()
        if node is not statement and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            nested.append(node)  # type: ignore[arg-type]
            continue
        found.append(node)
        stack.extend(ast.iter_child_nodes(node))
    return found
