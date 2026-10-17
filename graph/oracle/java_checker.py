"""Oracle extraction for JUnit 3/4/5 files with tree-sitter-java.

tree-sitter parses in-process and needs no classpath: the oracle check is
syntactic, and exception types are resolved through the file's own imports.
"""

from __future__ import annotations

from collections.abc import Iterator

import tree_sitter_java
from tree_sitter import Language, Node, Parser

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

_JAVA = Language(tree_sitter_java.language())

_TEST_ANNOTATIONS = frozenset({"Test", "ParameterizedTest", "RepeatedTest", "TestFactory", "TestTemplate"})
_DATA_ANNOTATIONS = frozenset({"CsvSource", "ValueSource"})
_ARITHMETIC = frozenset({"+", "-", "*", "/", "%", "&", "|", "^", "<<", ">>", ">>>"})
_LITERALS = frozenset(
    {
        "decimal_integer_literal", "hex_integer_literal", "octal_integer_literal", "binary_integer_literal",
        "decimal_floating_point_literal", "hex_floating_point_literal", "string_literal", "character_literal",
        "text_block", "true", "false", "null_literal",
    }
)


def _text(node: Node) -> str:
    return node.text.decode("utf-8")


def _descendants(node: Node) -> Iterator[Node]:
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.children))


def _inside(node: Node, container: Node) -> bool:
    return container.start_byte <= node.start_byte and node.end_byte <= container.end_byte


def _is_skip_annotation(name: str) -> bool:
    return name == "Ignore" or name.startswith(("Disabled", "Enabled"))


def _annotations(declaration: Node) -> list[tuple[str, Node]]:
    """(simple name, node) of every annotation on a class or method declaration."""
    modifiers = next((c for c in declaration.children if c.type == "modifiers"), None)
    if modifiers is None:
        return []
    return [
        (_text(c.child_by_field_name("name")).rsplit(".", 1)[-1], c)
        for c in modifiers.children
        if c.type in ("annotation", "marker_annotation")
    ]


def _imports(root: Node) -> dict[str, str]:
    """Simple type name -> qualified name, from single-type imports."""
    bound: dict[str, str] = {}
    for node in root.children:
        if node.type != "import_declaration" or any(c.type in ("static", "asterisk") for c in node.children):
            continue
        name = next(c for c in node.children if c.type in ("scoped_identifier", "identifier"))
        qualified = _text(name)
        bound[qualified.rsplit(".", 1)[-1]] = qualified
    return bound


class _Fingerprinter:
    def __init__(self, checker: OracleChecker, imports: dict[str, str]) -> None:
        self._checker = checker
        self._imports = imports

    def expr(self, node: Node) -> str:
        kind = node.type
        if kind in _LITERALS:
            return _text(node)
        if kind == "parenthesized_expression":
            return self.expr(node.named_children[0])
        if kind == "unary_expression":
            operator = _text(node.child_by_field_name("operator"))
            operand = self.expr(node.child_by_field_name("operand"))
            # Arithmetic on a hole is still a hole (`MIN` -> `-MAX`); `!` is assert logic.
            if operand == HOLE and operator != "!":
                return HOLE
            return f"({operator} {operand})"
        if kind == "binary_expression":
            operator = _text(node.child_by_field_name("operator"))
            left, right = self.expr(node.child_by_field_name("left")), self.expr(node.child_by_field_name("right"))
            if left == HOLE and right == HOLE and operator in _ARITHMETIC:
                return HOLE
            return f"({left} {operator} {right})"
        if kind == "class_literal":
            return self.type_ref(node.named_children[0])
        if kind in ("array_initializer", "element_value_array_initializer"):
            return "{" + ", ".join(self.expr(c) for c in node.named_children) + "}"
        if kind == "method_invocation" and node.child_by_field_name("object") is None:
            # A bare call inside an assert is a matcher (`equalTo(200)`): its name is part of the oracle.
            return self._call(node)
        parts = [part for child in node.named_children if (part := self.expr(child)) != HOLE]
        return HOLE + (f"({', '.join(parts)})" if parts else "")

    def _call(self, node: Node) -> str:
        arguments = node.child_by_field_name("arguments")
        rendered = ", ".join(self.expr(a) for a in arguments.named_children) if arguments else ""
        return f"{_text(node.child_by_field_name('name'))}({rendered})"

    def type_ref(self, node: Node) -> str:
        written = _text(node)
        qualified = written if "." in written else self._imports.get(written)
        if qualified is None:
            # java.lang or the test's own package: either way the type must not change.
            return builtin_type(written)
        if self._checker.is_library_name(qualified):
            return LIBRARY_TYPE
        return replacement_type(qualified) if self._checker.is_replacement_name(qualified) else other_type(qualified)

    def assertion(self, node: Node) -> tuple[str, Node] | None:
        """The fingerprint of an assert call, with its AssertJ chain, and the outermost node."""
        if node.type != "method_invocation":
            return None
        name = _text(node.child_by_field_name("name"))
        if not (name.startswith("assert") or name == "fail"):
            return None
        fingerprint = self._call(node)
        outer = node
        while outer.parent is not None and outer.parent.type == "method_invocation" and outer.parent.child_by_field_name("object") == outer:
            outer = outer.parent
            fingerprint += "." + self._call(outer)
        return fingerprint, outer


class JavaOracleChecker(OracleChecker):
    def extract(self, source: str) -> TestFileOracle:
        root = Parser(_JAVA).parse(source.encode("utf-8")).root_node
        if root.has_error:
            broken = next(n for n in _descendants(root) if n.type == "ERROR" or n.is_missing)
            raise OracleParseError(f"line {broken.start_point[0] + 1}: syntax error")
        fingerprinter = _Fingerprinter(self, _imports(root))
        tests: dict[str, TestOracle] = {}
        scope_skips: dict[str, tuple[str, ...]] = {}
        for node in root.children:
            if node.type == "class_declaration":
                self._collect_class(node, "", fingerprinter, tests, scope_skips)
        return TestFileOracle(tests=tests, scope_skips=scope_skips)

    def _collect_class(
        self,
        node: Node,
        prefix: str,
        fingerprinter: _Fingerprinter,
        tests: dict[str, TestOracle],
        scope_skips: dict[str, tuple[str, ...]],
    ) -> None:
        qualified = prefix + _text(node.child_by_field_name("name"))
        scope_skips[qualified] = tuple(name for name, _ in _annotations(node) if _is_skip_annotation(name))
        superclass = node.child_by_field_name("superclass")
        junit3 = superclass is not None and _text(superclass).endswith("TestCase")
        for member in node.child_by_field_name("body").named_children:
            if member.type == "class_declaration":
                self._collect_class(member, f"{qualified}.", fingerprinter, tests, scope_skips)
            elif member.type == "method_declaration" and _is_test_method(member, junit3):
                name = _text(member.child_by_field_name("name"))
                tests[f"{qualified}.{name}"] = _test_oracle(member, fingerprinter)


def _is_test_method(method: Node, junit3: bool) -> bool:
    if any(name in _TEST_ANNOTATIONS for name, _ in _annotations(method)):
        return True
    return junit3 and _text(method.child_by_field_name("name")).startswith("test")


def _test_oracle(method: Node, fingerprinter: _Fingerprinter) -> TestOracle:
    annotations = _annotations(method)
    cases = [
        fingerprinter.expr(value)
        for name, annotation in annotations
        if name in _DATA_ANNOTATIONS
        for value in _data_values(annotation)
    ]
    skips = [name for name, _ in annotations if _is_skip_annotation(name)]
    asserts = [f"expected({fingerprinter.type_ref(t)})" for t in _junit4_expected(annotations)]
    body = method.child_by_field_name("body")
    if body is not None:
        skips += [
            f"{_text(n.child_by_field_name('name'))}()"
            for n in _descendants(body)
            if n.type == "method_invocation" and _text(n.child_by_field_name("name")).startswith("assume")
        ]
        asserts += _assert_fingerprints(body, fingerprinter)
    return TestOracle(
        asserts=tuple(asserts), cases=tuple(cases), case_groups=(tuple(cases),) if cases else (), skips=tuple(skips)
    )


def _data_values(annotation: Node) -> list[Node]:
    """The cases of `@CsvSource({...})` / `@ValueSource(ints = {...})`."""
    arrays = [n for n in _descendants(annotation) if n.type == "element_value_array_initializer"]
    if arrays:
        return [value for array in arrays for value in array.named_children]
    arguments = annotation.child_by_field_name("arguments")
    return [n for n in _descendants(arguments) if n.type in _LITERALS] if arguments else []


def _junit4_expected(annotations: list[tuple[str, Node]]) -> list[Node]:
    """The type in `@Test(expected = X.class)`."""
    return [
        pair.child_by_field_name("value").named_children[0]
        for name, annotation in annotations
        if name == "Test"
        for pair in _descendants(annotation)
        if pair.type == "element_value_pair"
        and _text(pair.child_by_field_name("key")) == "expected"
        and pair.child_by_field_name("value").type == "class_literal"
    ]


def _assert_fingerprints(body: Node, fingerprinter: _Fingerprinter) -> list[str]:
    bindings = _literal_bindings(body, fingerprinter)
    guards = _try_guards(body, fingerprinter)
    fingerprints: list[str] = []
    for node in _descendants(body):
        found = fingerprinter.assertion(node)
        if found is None:
            continue
        fingerprint, outer = found
        # An expected value kept in a local (`int expected = 3;`) is part of the assert.
        read = {_text(n) for n in _descendants(outer) if n.type == "identifier"}
        bound = sorted(value for name in read for value in bindings.get(name, ()))
        if bound:
            fingerprint += " where " + "; ".join(bound)
        fingerprint += "".join(
            f" ⟨inside try catch {handlers}⟩" for block, handlers in guards if _inside(node, block)
        )
        fingerprints.append(fingerprint)
    return fingerprints


def _literal_bindings(body: Node, fingerprinter: _Fingerprinter) -> dict[str, list[str]]:
    """Locals initialised with a pure literal: the only expected values followed outside the assert."""
    bindings: dict[str, list[str]] = {}
    for node in _descendants(body):
        if node.type != "variable_declarator" or node.child_by_field_name("value") is None:
            continue
        fingerprint = fingerprinter.expr(node.child_by_field_name("value"))
        if HOLE not in fingerprint:
            bindings.setdefault(_text(node.child_by_field_name("name")), []).append(fingerprint)
    return bindings


def _try_guards(body: Node, fingerprinter: _Fingerprinter) -> list[tuple[Node, str]]:
    """(try block, its catch clauses) for every `try` with a `catch` in the method.

    A `try` without `catch` (`finally` only, or try-with-resources) cannot hide a failing assert.
    """
    guards: list[tuple[Node, str]] = []
    for node in _descendants(body):
        if node.type not in ("try_statement", "try_with_resources_statement"):
            continue
        catch_types = [
            fingerprinter.type_ref(t)
            for clause in node.children
            if clause.type == "catch_clause"
            for t in _descendants(clause)
            if t.parent is not None and t.parent.type == "catch_type" and t.is_named
        ]
        if catch_types:
            guards.append((node.child_by_field_name("body"), ", ".join(catch_types)))
    return guards
