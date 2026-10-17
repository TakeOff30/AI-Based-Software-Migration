"""Oracle extraction for pytest / unittest files with the stdlib ``ast``."""

from __future__ import annotations

import ast
import builtins

from graph.oracle.base import (
    HOLE,
    LIBRARY_TYPE,
    OracleChecker,
    OracleParseError,
    TestFileOracle,
    TestOracle,
    builtin_type,
    other_type,
    replacement_type,
)

MODULE_SCOPE = "<module>"

_SKIP_DECORATORS = frozenset({"skip", "skipif", "skipIf", "skipUnless", "xfail", "expectedFailure"})
_SKIP_CALLS = frozenset({"skip", "xfail", "importorskip", "skipTest"})
_RAISES_FORMS = frozenset(
    {"raises", "warns", "assertRaises", "assertRaisesRegex", "assertRaisesRegexp", "assertWarns", "assertWarnsRegex"}
)

#: Deprecated unittest names (several removed in Python 3.12) and the assertion each one is.
_UNITTEST_ALIASES = {
    "assertEquals": "assertEqual", "failUnlessEqual": "assertEqual",
    "assertNotEquals": "assertNotEqual", "failIfEqual": "assertNotEqual",
    "assertAlmostEquals": "assertAlmostEqual", "failUnlessAlmostEqual": "assertAlmostEqual",
    "assertNotAlmostEquals": "assertNotAlmostEqual", "failIfAlmostEqual": "assertNotAlmostEqual",
    "assert_": "assertTrue", "failUnless": "assertTrue", "failIf": "assertFalse",
    "failUnlessRaises": "assertRaises", "assertRaisesRegexp": "assertRaisesRegex",
    "assertRegexpMatches": "assertRegex", "assertNotRegexpMatches": "assertNotRegex",
}

_COMPARE_OPS = {
    ast.Eq: "==", ast.NotEq: "!=", ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">=",
    ast.Is: "is", ast.IsNot: "is not", ast.In: "in", ast.NotIn: "not in",
}


def _dotted(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return f"{base}.{node.attr}" if base else None
    return None


def _callee(node: ast.AST) -> str | None:
    """Dotted name of a decorator or call target, ignoring the call itself."""
    return _dotted(node.func) if isinstance(node, ast.Call) else _dotted(node)


def _last(dotted: str | None) -> str:
    return dotted.rsplit(".", 1)[-1] if dotted else ""


def _imports(tree: ast.Module) -> dict[str, str]:
    """Local name -> the qualified name it was imported as."""
    bound: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    bound[alias.asname] = alias.name
                else:
                    root = alias.name.split(".")[0]
                    bound[root] = root
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            for alias in node.names:
                bound[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return bound


def _is_builtin_exception(name: str) -> bool:
    value = getattr(builtins, name, None)
    return isinstance(value, type) and issubclass(value, BaseException)


class _Fingerprinter:
    """Fingerprints of one test function's asserts."""

    def __init__(self, checker: OracleChecker, imports: dict[str, str]) -> None:
        self._checker = checker
        self._imports = imports

    def expr(self, node: ast.AST) -> str:
        if isinstance(node, ast.Constant):
            return repr(node.value)
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            open_, close = {ast.List: "[]", ast.Tuple: "()", ast.Set: "{}"}[type(node)]
            return open_ + ", ".join(self.expr(e) for e in node.elts) + close
        if isinstance(node, ast.Dict):
            items = (
                f"{self.expr(k)}: {self.expr(v)}" if k is not None else f"**{self.expr(v)}"
                for k, v in zip(node.keys, node.values)
            )
            return "{" + ", ".join(items) + "}"
        if isinstance(node, ast.Compare):
            parts = [self.expr(node.left)]
            for op, comparator in zip(node.ops, node.comparators):
                parts += [_COMPARE_OPS[type(op)], self.expr(comparator)]
            return "(" + " ".join(parts) + ")"
        if isinstance(node, ast.BoolOp):
            joiner = " and " if isinstance(node.op, ast.And) else " or "
            return "(" + joiner.join(self.expr(v) for v in node.values) + ")"
        if isinstance(node, ast.UnaryOp):
            operand = self.expr(node.operand)
            # Arithmetic on a hole is still a hole (`np.NINF` -> `-np.inf`); `not` is assert logic.
            if operand == HOLE and not isinstance(node.op, ast.Not):
                return HOLE
            return f"({type(node.op).__name__} {operand})"
        if isinstance(node, ast.BinOp):
            left, right = self.expr(node.left), self.expr(node.right)
            if left == HOLE and right == HOLE:
                return HOLE
            return f"({left} {type(node.op).__name__} {right})"
        return self._hole_with_literals(node)

    def _hole_with_literals(self, node: ast.AST) -> str:
        """Any other subtree is the 'actual' side: a hole, carrying only the literals inside it."""
        parts = [part for child in ast.iter_child_nodes(node) if (part := self.expr(child)) != HOLE]
        return HOLE + (f"({', '.join(parts)})" if parts else "")

    def exception_type(self, node: ast.AST) -> str:
        if isinstance(node, ast.Tuple):
            return "(" + ", ".join(self.exception_type(e) for e in node.elts) + ")"
        dotted = _dotted(node)
        if dotted is None:
            return self.expr(node)
        root, _, rest = dotted.partition(".")
        origin = self._imports.get(root)
        if origin is None:
            return builtin_type(dotted) if _is_builtin_exception(dotted) else other_type(dotted)
        qualified = f"{origin}.{rest}" if rest else origin
        if self._checker.is_library_name(qualified):
            return LIBRARY_TYPE
        return replacement_type(qualified) if self._checker.is_replacement_name(qualified) else other_type(qualified)

    def assertion(self, node: ast.AST) -> str | None:
        if isinstance(node, ast.Assert):
            return self.expr(node.test)
        if not isinstance(node, ast.Call):
            return None
        name = _last(_callee(node))
        name = _UNITTEST_ALIASES.get(name, name)
        arguments = [*node.args, *(kw.value for kw in node.keywords)]
        if name in _RAISES_FORMS and node.args:
            rest = [self.expr(a) for a in arguments[1:]]
            return f"{name}({', '.join([self.exception_type(node.args[0]), *rest])})"
        if name.startswith("assert") or name == "fail":
            return f"{name}({', '.join(self.expr(a) for a in arguments)})"
        return None


class PythonOracleChecker(OracleChecker):
    #: A specific builtin is an allowed replacement (`requests.Timeout` -> `TimeoutError`); the catch-alls
    #: `Exception` and `BaseException` are not, since they would make the assert hold for any error.
    replacement_pattern = r"(?:⟨LIB⟩|⟨TARGET:[^⟩]*⟩|⟨BUILTIN:(?!(?:Exception|BaseException)⟩)[^⟩]*⟩)"

    def extract(self, source: str) -> TestFileOracle:
        try:
            tree = ast.parse(source)
        except SyntaxError as exc:
            raise OracleParseError(f"line {exc.lineno}: {exc.msg}") from exc
        fingerprinter = _Fingerprinter(self, _imports(tree))
        tests: dict[str, TestOracle] = {}
        scope_skips: dict[str, tuple[str, ...]] = {MODULE_SCOPE: _module_skips(tree)}
        self._collect(tree.body, "", fingerprinter, tests, scope_skips)
        return TestFileOracle(tests=tests, scope_skips=scope_skips)

    def _collect(
        self,
        body: list[ast.stmt],
        prefix: str,
        fingerprinter: _Fingerprinter,
        tests: dict[str, TestOracle],
        scope_skips: dict[str, tuple[str, ...]],
    ) -> None:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                tests[prefix + node.name] = _test_oracle(node, fingerprinter)
            elif isinstance(node, ast.ClassDef) and _is_test_class(node):
                qualified = prefix + node.name
                scope_skips[qualified] = (*_decorator_skips(node), *_pytestmark_skips(node.body))
                self._collect(node.body, f"{qualified}.", fingerprinter, tests, scope_skips)


def _is_test_class(node: ast.ClassDef) -> bool:
    return node.name.startswith("Test") or any(_last(_dotted(b)).endswith("TestCase") for b in node.bases)


def _decorator_skips(node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> tuple[str, ...]:
    return tuple(
        callee for d in node.decorator_list if _last(callee := _callee(d) or "") in _SKIP_DECORATORS
    )


def _pytestmark_skips(body: list[ast.stmt]) -> tuple[str, ...]:
    markers: list[str] = []
    for node in body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in node.targets):
            markers += [
                dotted
                for sub in ast.walk(node.value)
                if _last(dotted := _dotted(sub) or "") in _SKIP_DECORATORS
            ]
    return tuple(markers)


def _module_skips(tree: ast.Module) -> tuple[str, ...]:
    calls = [
        f"{callee}()"
        for node in tree.body
        if isinstance(node, (ast.Expr, ast.Assign)) and isinstance(node.value, ast.Call)
        and _last(callee := _callee(node.value) or "") in _SKIP_CALLS
    ]
    return (*_pytestmark_skips(tree.body), *calls)


def _test_oracle(node: ast.FunctionDef | ast.AsyncFunctionDef, fingerprinter: _Fingerprinter) -> TestOracle:
    groups: list[tuple[str, ...]] = []
    for decorator in node.decorator_list:
        if _last(_callee(decorator)) == "parametrize" and isinstance(decorator, ast.Call):
            values = _parametrize_values(decorator)
            if isinstance(values, (ast.List, ast.Tuple)):
                groups.append(tuple(fingerprinter.expr(v) for v in values.elts))
            elif values is not None:
                groups.append((fingerprinter.expr(values),))
    body_skips = tuple(
        f"{callee}()"
        for statement in node.body
        for sub in ast.walk(statement)
        if isinstance(sub, ast.Call) and _last(callee := _callee(sub) or "") in _SKIP_CALLS
    )
    return TestOracle(
        asserts=_assert_fingerprints(node, fingerprinter),
        cases=tuple(case for group in groups for case in group),
        case_groups=tuple(groups),
        skips=(*_decorator_skips(node), *body_skips),
    )


def _parametrize_values(decorator: ast.Call) -> ast.expr | None:
    if len(decorator.args) >= 2:
        return decorator.args[1]
    return next((kw.value for kw in decorator.keywords if kw.arg == "argvalues"), None)


def _assert_fingerprints(
    function: ast.FunctionDef | ast.AsyncFunctionDef, fingerprinter: _Fingerprinter
) -> tuple[str, ...]:
    literal_bindings = _literal_bindings(function, fingerprinter)
    guards = _try_guards(function, fingerprinter)
    fingerprints: list[str] = []
    for node in (sub for statement in function.body for sub in ast.walk(statement)):
        fingerprint = fingerprinter.assertion(node)
        if fingerprint is None:
            continue
        # An expected value kept in a local (`expected = {...}`) is part of the assert.
        read = {n.id for n in ast.walk(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
        bound = sorted(value for name in read for value in literal_bindings.get(name, ()))
        if bound:
            fingerprint += " where " + "; ".join(bound)
        fingerprint += "".join(f" ⟨inside try except {g}⟩" for g in guards.get(id(node), ()))
        fingerprints.append(fingerprint)
    return tuple(fingerprints)


def _literal_bindings(function: ast.AST, fingerprinter: _Fingerprinter) -> dict[str, list[str]]:
    """Locals assigned a pure literal: the only expected values followed outside the assert."""
    bindings: dict[str, list[str]] = {}
    for node in ast.walk(function):
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            continue
        fingerprint = fingerprinter.expr(value)
        if HOLE in fingerprint:
            continue
        for target in targets:
            if isinstance(target, ast.Name):
                bindings.setdefault(target.id, []).append(fingerprint)
    return bindings


def _try_guards(function: ast.AST, fingerprinter: _Fingerprinter) -> dict[int, list[str]]:
    """Node id -> the except clauses of every ``try`` whose body contains it.

    A ``try`` without ``except`` (only ``finally``) catches nothing, so it cannot hide a failing assert.
    """
    guards: dict[int, list[str]] = {}
    for node in ast.walk(function):
        if not isinstance(node, ast.Try) or not node.handlers:
            continue
        handlers = ", ".join(
            fingerprinter.exception_type(h.type) if h.type is not None else "bare" for h in node.handlers
        )
        for statement in node.body:
            for inner in ast.walk(statement):
                guards.setdefault(id(inner), []).append(handlers)
    return guards
