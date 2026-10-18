import subprocess
from pathlib import Path

import pytest

import graph.codeql_code_reviewer as node
from models import Blackboard, SBOMDiff, VersionChange
from models.input_layer import MigrationSpec

SOURCE = """import bs4
import requests


def parse(markup):
    return bs4.BeautifulSoup(markup)


def fetch(url):
    return requests.get(url)
"""


def build_board(tmp_path: Path, **spec_kwargs) -> Blackboard:
    (tmp_path / "app.py").write_text(SOURCE, encoding="utf-8")
    defaults = dict(
        migration_type="version",
        sbom_diff=SBOMDiff(
            upgraded={
                "beautifulsoup4": VersionChange(from_version="4.9.0", to_version="4.12.0"),
                "requests": VersionChange(from_version="2.25.0", to_version="2.31.0"),
            }
        ),
        source_repo_path=tmp_path,
        target_repo_path=tmp_path,
        test_command="{python} -m pytest",
        python_version="3.12",
    )
    defaults.update(spec_kwargs)
    return Blackboard(spec=MigrationSpec(**defaults))


def row(tmp_path: Path, line: int, member: str) -> dict[str, str]:
    return {
        "filePath": str(tmp_path / "app.py"),
        "startLine": str(line),
        "endLine": str(line),
        "memberName": member,
    }


class FakeInterpreter:
    """Stdlib surfaces by version, and what a resolution probe answers."""

    def __init__(self, by_version=None, resolving=None):
        self.by_version = by_version or {}
        self.resolving = resolving or {}

    def paths(self, version):
        return self.by_version.get(version)

    def resolves(self, version, paths):
        known = self.resolving.get(version)
        return None if known is None else {p: p in known for p in paths}


@pytest.fixture(autouse=True)
def codeql_on_path(monkeypatch):
    monkeypatch.setattr(node.shutil, "which", lambda _: "/opt/codeql/codeql")
    # API surfaces are exercised in test_api_status; here every row stays unknown.
    monkeypatch.setattr(node, "annotate_blackboard_manifest", lambda board, judge=None: None)
    # No interpreter unless a test installs one: the stdlib scan is skipped.
    with_interpreter(monkeypatch, FakeInterpreter())


def with_interpreter(monkeypatch, interpreter):
    from graph.api_status import InterpreterJudge

    monkeypatch.setattr(
        node, "interpreter_judge_for",
        lambda spec: InterpreterJudge(interpreter, spec.sbom_diff.upgraded["python"]),
    )


def review(board: Blackboard) -> dict:
    return node.invoke_codeql_code_reviewer(board)


def reviewed_manifest(board: Blackboard):
    review(board)
    return board.manifest


def stub_codeql(monkeypatch, *, rows_by_import, calls, build_error=None):
    class FakeAnalyzer:
        def __init__(self, ecosystem, *, output_dir, removed_libraries=None):
            self.output_dir = Path(output_dir)

        def create_database(self, repo_path):
            calls.setdefault("build", []).append((str(repo_path), self.output_dir))
            if build_error is not None:
                raise build_error
            return "/db/repo-db"

        def query(self, prefixes, db_path, *, label):
            calls.setdefault("query", []).append((label, db_path))
            calls.setdefault("prefixes", {})[label] = list(prefixes)
            result = rows_by_import.get(label, [])
            if isinstance(result, Exception):
                raise result
            return result

    monkeypatch.setattr(node, "ResolvingCodeQLAnalyzer", FakeAnalyzer)
    return calls


def test_database_is_built_once_and_queried_per_import_name(tmp_path, monkeypatch):
    calls: dict = {}
    stub_codeql(
        monkeypatch,
        rows_by_import={
            "bs4": [row(tmp_path, 6, "BeautifulSoup")],
            "requests": [row(tmp_path, 10, "get")],
        },
        calls=calls,
    )

    board = build_board(tmp_path)
    response = review(board)

    assert len(calls["build"]) == 1
    assert calls["build"][0][0] == str(tmp_path.resolve())
    # Sorted by distribution name: beautifulsoup4 -> bs4, then requests.
    assert [library for library, _ in calls["query"]] == ["bs4", "requests"]
    assert {db for _, db in calls["query"]} == {"/db/repo-db"}

    manifest = board.manifest
    assert set(manifest.packages_found) == {"beautifulsoup4", "requests"}
    assert response["status"] == "ok"
    assert response["subagent"] == node.CODEQL_REVIEWER_NAME
    assert response["coverage"] == "complete" and response["uncovered_packages"] == []
    assert response["occurrences"] == 2 and response["files"] == 1


def test_rows_are_merged_onto_the_blackboard_with_ids(tmp_path, monkeypatch):
    stub_codeql(monkeypatch, rows_by_import={"bs4": [row(tmp_path, 6, "BeautifulSoup")]}, calls={})

    board = build_board(tmp_path)
    review(board)

    occurrence = board.manifest.occurrences[0]
    assert occurrence.id == f"{tmp_path.resolve() / 'app.py'}:6"
    assert occurrence.package_name == "beautifulsoup4"
    assert occurrence.api_call == "BeautifulSoup"
    assert occurrence.snippet == "    return bs4.BeautifulSoup(markup)"


def test_substitution_scans_only_the_source_library(tmp_path, monkeypatch):
    calls: dict = {}
    stub_codeql(monkeypatch, rows_by_import={"yaml": []}, calls=calls)

    review(
        build_board(
            tmp_path,
            migration_type="substitution",
            source_libraries=["PyYAML"],
            target_libraries=["ruamel.yaml"],
        )
    )

    assert [library for library, _ in calls["query"]] == ["yaml"]


def test_no_changed_packages_skips_the_database_build(tmp_path, monkeypatch):
    calls: dict = {}
    stub_codeql(monkeypatch, rows_by_import={}, calls=calls)

    manifest = reviewed_manifest(build_board(tmp_path, sbom_diff=SBOMDiff()))

    assert manifest.empty is True
    assert "build" not in calls


def test_zero_rows_yields_an_empty_manifest(tmp_path, monkeypatch):
    stub_codeql(monkeypatch, rows_by_import={"bs4": [], "requests": []}, calls={})

    manifest = reviewed_manifest(build_board(tmp_path))

    assert manifest.empty is True
    assert manifest.occurrences == []
    assert manifest.search_summary


def test_one_failing_package_does_not_lose_the_others(tmp_path, monkeypatch):
    stub_codeql(
        monkeypatch,
        rows_by_import={
            "bs4": subprocess.CalledProcessError(1, "codeql", stderr="boom"),
            "requests": [row(tmp_path, 10, "get")],
        },
        calls={},
    )

    manifest = reviewed_manifest(build_board(tmp_path))

    assert list(manifest.packages_found) == ["requests"]
    assert "Query failures: beautifulsoup4." in manifest.search_summary
    assert manifest.coverage == "partial" and manifest.uncovered_packages == ["beautifulsoup4"]


def test_missing_codeql_cli_raises_before_any_subprocess(tmp_path, monkeypatch):
    calls: dict = {}
    stub_codeql(monkeypatch, rows_by_import={}, calls=calls)
    monkeypatch.setattr(node.shutil, "which", lambda _: None)

    with pytest.raises(RuntimeError, match="codeql is not installed"):
        review(build_board(tmp_path))

    assert calls == {}


def test_database_build_failure_raises_and_skips_queries(tmp_path, monkeypatch):
    calls: dict = {}
    stub_codeql(
        monkeypatch,
        rows_by_import={},
        calls=calls,
        build_error=subprocess.CalledProcessError(1, "codeql", stderr="extraction failed"),
    )

    with pytest.raises(RuntimeError, match="extraction failed"):
        review(build_board(tmp_path))

    assert "query" not in calls


def test_temporary_output_dir_is_removed(tmp_path, monkeypatch):
    calls: dict = {}
    stub_codeql(monkeypatch, rows_by_import={"bs4": [], "requests": []}, calls=calls)

    review(build_board(tmp_path))

    output_dir = calls["build"][0][1]
    assert not output_dir.exists()


def test_configured_output_dir_is_kept(tmp_path, monkeypatch):
    calls: dict = {}
    stub_codeql(monkeypatch, rows_by_import={"bs4": [], "requests": []}, calls=calls)
    kept = tmp_path / "artifacts"
    monkeypatch.setenv("CODEQL_OUTPUT_DIR", str(kept))

    review(build_board(tmp_path))

    assert calls["build"][0][1] == kept
    assert kept.exists()


def test_interpreter_upgrade_without_a_surface_is_not_scanned(tmp_path, monkeypatch):
    # TimeMachine's builtin tasks anchor the SBOM diff on the Python version. With no
    # interpreter surface the stdlib modules cannot be selected: no database is built,
    # the summary says why and the interpreter stays uncovered.
    calls: dict = {}
    stub_codeql(monkeypatch, rows_by_import={}, calls=calls)
    diff = SBOMDiff(upgraded={"python": VersionChange(from_version="3.6.4", to_version="3.12.11")})

    manifest = reviewed_manifest(build_board(tmp_path, sbom_diff=diff))

    assert manifest.empty is True
    assert "build" not in calls
    # Uncovered, so the orchestrator's "partial coverage -> web search + baseline" rule engages.
    assert manifest.coverage == "partial" and manifest.uncovered_packages == ["python"]
    assert "interpreter" in manifest.search_summary.lower()
    assert "3.6.4" in manifest.search_summary and "3.12.11" in manifest.search_summary
    assert "python=0" not in manifest.search_summary


def test_interpreter_entry_is_dropped_but_libraries_still_scanned(tmp_path, monkeypatch):
    calls: dict = {}
    stub_codeql(monkeypatch, rows_by_import={"requests": [row(tmp_path, 10, "get")]}, calls=calls)
    diff = SBOMDiff(
        upgraded={
            "python": VersionChange(from_version="3.6", to_version="3.12"),
            "requests": VersionChange(from_version="2.25.0", to_version="2.31.0"),
        }
    )

    manifest = reviewed_manifest(build_board(tmp_path, sbom_diff=diff))

    assert [label for label, _ in calls["query"]] == ["requests"]
    assert len(manifest.occurrences) == 1
    assert "interpreter" in manifest.search_summary.lower()


JAVA_SOURCE = """package com.acme;

import javax.servlet.http.HttpServlet;

public class Client extends HttpServlet {
    void run() { doGet(null, null); }
}
"""


def test_maven_spec_uses_the_java_ecosystem_and_explicit_prefixes(tmp_path, monkeypatch):
    calls: dict = {}
    main_file = tmp_path / "src" / "main" / "java" / "com" / "acme" / "Client.java"
    test_file = tmp_path / "src" / "test" / "java" / "com" / "acme" / "ClientTest.java"
    for path in (main_file, test_file):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(JAVA_SOURCE, encoding="utf-8")
    ecosystems: list = []

    class FakeAnalyzer:
        def __init__(self, ecosystem, *, output_dir, removed_libraries=None):
            ecosystems.append(ecosystem)
            self.output_dir = Path(output_dir)

        def create_database(self, repo_path):
            return "/db/java"

        def query(self, prefixes, db_path, *, label):
            calls.setdefault("query", []).append((label, prefixes))
            return [
                {"filePath": str(main_file), "startLine": "7", "endLine": "7", "memberName": "HttpServlet.doGet"},
                {"filePath": str(test_file), "startLine": "7", "endLine": "7", "memberName": "HttpServlet.doGet"},
            ]

    monkeypatch.setattr(node, "ResolvingCodeQLAnalyzer", FakeAnalyzer)

    manifest = reviewed_manifest(build_board(tmp_path, ecosystem="maven", scan_prefixes=["javax.servlet", "javax.persistence"]))

    assert type(ecosystems[0]).__name__ == "MavenEcosystem"
    assert calls["query"] == [("javax.servlet", ["javax.servlet"]), ("javax.persistence", ["javax.persistence"])]
    # The src/test tree is filtered out; only the main-tree hit survives.
    assert [o.file_path for o in manifest.occurrences] == [str(main_file), str(main_file)]
    assert manifest.occurrences[0].package_name == "javax.servlet"


STDLIB_SOURCE = """import collections
from collections.abc import Mapping as AbcMapping
import requests


class Config(collections.Mapping):
    pass


def fetch(url):
    return requests.get(url)
"""


def stdlib_row(tmp_path: Path, line: int, member: str, api_path: str) -> dict[str, str]:
    steps = "".join(f'.getMember("{part}")' for part in api_path.split(".")[1:])
    return {**row(tmp_path, line, member), "apiPath": f'moduleImport("{api_path.split(".")[0]}"){steps}'}


def test_interpreter_upgrade_scans_imported_stdlib_modules_in_one_query(tmp_path, monkeypatch):
    (tmp_path / "app.py").write_text(STDLIB_SOURCE, encoding="utf-8")
    with_interpreter(monkeypatch, FakeInterpreter(
        by_version={"3.6.4": {"collections.OrderedDict", "collections.abc.Mapping"},
                    "3.12.11": {"collections.OrderedDict", "collections.abc.Mapping"}},
        # `collections.Mapping` is in neither dir(): 3.6 answers it through the probe, 3.12 does not.
        resolving={"3.12.11": set(), "3.6.4": {"collections.Mapping"}},
    ))
    calls: dict = {}
    stub_codeql(
        monkeypatch,
        rows_by_import={
            "requests": [row(tmp_path, 11, "get")],
            "stdlib": [
                stdlib_row(tmp_path, 6, "Mapping", "collections.Mapping"),
                stdlib_row(tmp_path, 2, "Mapping", "collections.abc.Mapping"),
                # A flow path through a call result: no interpreter resolves it as a name.
                stdlib_row(tmp_path, 12, "findall", "re.compile.findall"),
            ],
        },
        calls=calls,
    )
    diff = SBOMDiff(
        upgraded={
            "python": VersionChange(from_version="3.6.4", to_version="3.12.11"),
            "requests": VersionChange(from_version="2.25.0", to_version="2.31.0"),
        }
    )

    board = build_board(tmp_path, sbom_diff=diff)
    (tmp_path / "app.py").write_text(STDLIB_SOURCE, encoding="utf-8")
    manifest = reviewed_manifest(board)

    # One library query, one stdlib query over the imported modules; `requests` is not stdlib.
    assert [label for label, _ in calls["query"]] == ["requests", "stdlib"]
    assert calls["prefixes"] == {"requests": ["requests"], "stdlib": ["collections"]}
    stdlib_rows = [o for o in manifest.occurrences if o.package_name == "python"]
    # `collections.abc.Mapping` still resolves at 3.12 (kept) and `re.compile.findall` is
    # unresolvable on both (unknown): neither is a lead, only the removed row stays.
    assert [(o.line_start, o.api_path, o.api_status) for o in stdlib_rows] == [
        (6, "collections.Mapping", "removed")
    ]
    assert manifest.coverage == "complete" and manifest.uncovered_packages == []
    assert "1 imported stdlib modules (collections)" in manifest.search_summary


def test_stdlib_only_upgrade_builds_the_database_for_the_stdlib_scan(tmp_path, monkeypatch):
    (tmp_path / "app.py").write_text(STDLIB_SOURCE, encoding="utf-8")
    with_interpreter(monkeypatch, FakeInterpreter({"3.12.11": {"collections.abc.Mapping"}}))
    calls: dict = {}
    stub_codeql(monkeypatch, rows_by_import={"stdlib": []}, calls=calls)
    diff = SBOMDiff(upgraded={"python": VersionChange(from_version="3.6.4", to_version="3.12.11")})

    board = build_board(tmp_path, sbom_diff=diff)
    (tmp_path / "app.py").write_text(STDLIB_SOURCE, encoding="utf-8")
    manifest = reviewed_manifest(board)

    assert len(calls["build"]) == 1 and [label for label, _ in calls["query"]] == ["stdlib"]
    assert manifest.empty and manifest.coverage == "complete"


def test_rescan_reports_the_removed_rows_left_after_apply(tmp_path, monkeypatch):
    monkeypatch.setattr(
        node, "invoke_codeql_code_reviewer",
        lambda board: {"status": "ok", "occurrences": 3, "files": 2, "coverage": "complete",
                       "api_status": {"removed": 1, "kept": 2, "unknown": 0},
                       "removed_members": ["collections.Mapping  app.py:6"]},
    )
    rescan = node.rescan_after_apply(build_board(tmp_path))
    assert rescan == {
        "status": "ok", "occurrences": 3, "files": 2, "coverage": "complete",
        "remaining_removed": 1, "removed_members": ["collections.Mapping  app.py:6"],
    }


def test_rescan_of_an_empty_tree_reports_zero_remaining(tmp_path, monkeypatch):
    monkeypatch.setattr(
        node, "invoke_codeql_code_reviewer",
        lambda board: {"status": "ok", "occurrences": 0, "files": 0, "coverage": "complete",
                       "api_status": None, "removed_members": []},
    )
    assert node.rescan_after_apply(build_board(tmp_path))["remaining_removed"] == 0


def _fake_analyzer(monkeypatch, rows, calls):
    class FakeAnalyzer:
        def __init__(self, ecosystem, *, output_dir, removed_libraries=None):
            self.output_dir = Path(output_dir)

        def create_database(self, repo_path):
            return "/db/python"

        def query(self, prefixes, db_path, *, label):
            calls.append((label, prefixes))
            return rows

    monkeypatch.setattr(node, "ResolvingCodeQLAnalyzer", FakeAnalyzer)


def test_dotted_prefix_queries_its_root_and_keeps_only_that_api_subtree(tmp_path, monkeypatch):
    crypto = dict(row(tmp_path, 1, "X509"), apiPath='moduleImport("OpenSSL").getMember("crypto").getMember("X509")')
    ssl = dict(row(tmp_path, 2, "Context"), apiPath='moduleImport("OpenSSL").getMember("SSL").getMember("Context")')
    calls: list = []
    _fake_analyzer(monkeypatch, [crypto, ssl], calls)

    manifest = reviewed_manifest(build_board(tmp_path, scan_prefixes=["OpenSSL.crypto"]))

    assert calls == [("OpenSSL", ["OpenSSL"])]
    assert [o.line_start for o in manifest.occurrences] == [1]
    assert manifest.occurrences[0].package_name == "OpenSSL.crypto"


def test_scan_paths_drop_rows_outside_the_migration_scope(tmp_path, monkeypatch):
    for rel in ("server/api.py", "deployer/app.py"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("import fastapi\n", encoding="utf-8")
    rows = [
        {"filePath": str(tmp_path / rel), "startLine": "1", "endLine": "1", "memberName": "fastapi"}
        for rel in ("server/api.py", "deployer/app.py")
    ]
    _fake_analyzer(monkeypatch, rows, [])

    manifest = reviewed_manifest(build_board(tmp_path, scan_prefixes=["fastapi"], scan_paths=["server"]))

    assert [o.file_path for o in manifest.occurrences] == [str(tmp_path / "server" / "api.py")]


TEST_SOURCE = """import requests


def test_fetch():
    assert requests.get("https://x.org").status_code == 200
"""


def _rows_with_a_test_file(tmp_path: Path) -> list[dict[str, str]]:
    (tmp_path / "tests").mkdir(exist_ok=True)
    (tmp_path / "tests" / "test_app.py").write_text(TEST_SOURCE, encoding="utf-8")
    test_row = {**row(tmp_path, 5, "get"), "filePath": str(tmp_path / "tests" / "test_app.py")}
    return [row(tmp_path, 10, "get"), test_row]


def test_test_rows_are_dropped_when_test_edits_are_forbidden(tmp_path, monkeypatch):
    stub_codeql(monkeypatch, rows_by_import={"requests": _rows_with_a_test_file(tmp_path)}, calls={})

    manifest = reviewed_manifest(build_board(tmp_path))

    assert [o.line_start for o in manifest.occurrences] == [10]
    assert manifest.test_occurrences == []


def test_harness_only_keeps_test_rows_apart_from_production_rows(tmp_path, monkeypatch):
    stub_codeql(monkeypatch, rows_by_import={"requests": _rows_with_a_test_file(tmp_path)}, calls={})

    board = build_board(tmp_path, test_edit_policy="harness_only")
    response = review(board)

    manifest = board.manifest
    assert [(Path(o.file_path).name, o.line_start) for o in manifest.occurrences] == [("app.py", 10)]
    assert [(Path(o.file_path).name, o.line_start) for o in manifest.test_occurrences] == [("test_app.py", 5)]
    assert response["occurrences"] == 1 and response["files"] == 1
    assert response["test_occurrences"] == 1


def test_rescan_reports_removed_rows_left_in_tests_under_harness_only(tmp_path, monkeypatch):
    from models import CodeOccurrence, OccurrenceManifest

    removed_in_test = CodeOccurrence(
        file_path="tests/test_app.py", line_start=5, line_end=5, snippet="x", package_name="requests",
        api_call="get", api_status="removed",
    )

    def scan(board):
        board.manifest = OccurrenceManifest(
            occurrences=[], test_occurrences=[removed_in_test], search_summary="", empty=True
        )
        return {"status": "ok", "occurrences": 0, "files": 0, "coverage": "complete",
                "api_status": None, "removed_members": []}

    monkeypatch.setattr(node, "invoke_codeql_code_reviewer", scan)
    rescan = node.rescan_after_apply(build_board(tmp_path, test_edit_policy="harness_only"))
    assert rescan["remaining_removed"] == 0
    assert rescan["remaining_removed_in_tests"] == 1


class FixedCompanions:
    def __init__(self, companions):
        self.companions = companions
        self.calls = 0

    def find(self, spec, installed=None):
        self.calls += 1
        self.installed = installed
        return self.companions


def _substitution_board(tmp_path: Path, policy: str = "harness_only") -> Blackboard:
    return build_board(
        tmp_path, migration_type="substitution", source_libraries=["requests"], target_libraries=["httpx"],
        sbom_diff=SBOMDiff(removed={"requests": "2.32.3"}, added={"httpx": "0.28.1"}),
        test_edit_policy=policy,
    )


def test_companion_uses_in_tests_join_the_test_harness_rows(tmp_path, monkeypatch):
    from models import TestCompanion

    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_app.py").write_text(
        "import responses\n\n\n@responses.activate\ndef test_fetch():\n    responses.add(responses.GET, 'u')\n"
    )
    test_file = str(tmp_path / "tests" / "test_app.py")
    responses_rows = [
        {**row(tmp_path, 6, "add"), "filePath": test_file},
        row(tmp_path, 10, "add"),  # a production use is not a harness site
    ]
    calls: dict = {}
    stub_codeql(monkeypatch, rows_by_import={"requests": [row(tmp_path, 10, "get")], "responses": responses_rows},
                calls=calls)
    finder = FixedCompanions([TestCompanion(import_root="responses", distribution="responses", depends_on=["requests"])])
    monkeypatch.setattr(node, "build_companion_finder", lambda: finder)

    board = _substitution_board(tmp_path)
    response = review(board)

    manifest = board.manifest
    assert [(o.package_name, o.line_start) for o in manifest.occurrences] == [("requests", 10)]
    assert [(o.package_name, o.line_start) for o in manifest.test_occurrences] == [("responses", 6)]
    assert [c.import_root for c in manifest.test_companions] == ["responses"]
    assert response["test_companions"] == ["responses (requires requests)"]
    assert "responses" not in manifest.search_summary

    node.rescan_after_apply(board)
    assert finder.calls == 1  # the rescan reuses what the first review found


def test_companions_are_not_looked_up_when_test_edits_are_forbidden(tmp_path, monkeypatch):
    stub_codeql(monkeypatch, rows_by_import={"requests": []}, calls={})
    finder = FixedCompanions([])
    monkeypatch.setattr(node, "build_companion_finder", lambda: finder)

    reviewed_manifest(_substitution_board(tmp_path, policy="forbid"))

    assert finder.calls == 0


def test_rescan_counts_companion_uses_left_in_tests(tmp_path, monkeypatch):
    from models import CodeOccurrence, OccurrenceManifest, TestCompanion

    left = CodeOccurrence(file_path="tests/test_app.py", line_start=6, line_end=6, snippet="x",
                          package_name="responses", api_call="add")
    companion = TestCompanion(import_root="responses", distribution="responses", depends_on=["requests"])

    def scan(board):
        board.manifest = OccurrenceManifest(occurrences=[], test_occurrences=[left], test_companions=[companion],
                                            search_summary="", empty=True)
        return {"status": "ok", "occurrences": 0, "files": 0, "coverage": "complete",
                "api_status": None, "removed_members": []}

    monkeypatch.setattr(node, "invoke_codeql_code_reviewer", scan)
    assert node.rescan_after_apply(_substitution_board(tmp_path))["remaining_companion_uses"] == 1


def test_harness_only_keeps_test_rows_outside_the_production_scope(tmp_path, monkeypatch):
    """tweepy's scope is ["tweepy"]: its tests/ rows must still reach the harness under harness_only."""
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "client.py").write_text("import requests\n", encoding="utf-8")
    rows = _rows_with_a_test_file(tmp_path)
    rows[0] = {**rows[0], "filePath": str(tmp_path / "app" / "client.py"), "startLine": "1", "endLine": "1"}
    stub_codeql(monkeypatch, rows_by_import={"requests": rows}, calls={})

    board = build_board(tmp_path, test_edit_policy="harness_only", scan_paths=["app"])
    review(board)

    assert [Path(o.file_path).name for o in board.manifest.occurrences] == ["client.py"]
    assert [Path(o.file_path).name for o in board.manifest.test_occurrences] == ["test_app.py"]


def test_companion_rows_on_parameters_or_protected_paths_are_not_harness_sites(tmp_path, monkeypatch):
    """`monkeypatch.setattr` inside a `@pytest.fixture` reaches CodeQL as `pytest.fixture...setattr`."""
    from models import TestCompanion

    (tmp_path / "tests" / "oracle").mkdir(parents=True)
    test_file = tmp_path / "tests" / "test_app.py"
    test_file.write_text("import responses\n\n\n@responses.activate\ndef test_fetch(r):\n    r.add(1)\n    responses.add(2)\n")
    oracle_file = tmp_path / "tests" / "oracle" / "test_o.py"
    oracle_file.write_text("import responses\nresponses.add(3)\n")
    rows = [
        {**row(tmp_path, 6, "add"), "filePath": str(test_file),
         "apiPath": 'moduleImport("responses").getMember("activate").getParameter(0).getParameter(0).getMember("add")'},
        {**row(tmp_path, 7, "add"), "filePath": str(test_file), "apiPath": 'moduleImport("responses").getMember("add")'},
        {**row(tmp_path, 2, "add"), "filePath": str(oracle_file), "apiPath": 'moduleImport("responses").getMember("add")'},
    ]
    stub_codeql(monkeypatch, rows_by_import={"requests": [], "responses": rows}, calls={})
    finder = FixedCompanions([TestCompanion(import_root="responses", distribution="responses", depends_on=["requests"])])
    monkeypatch.setattr(node, "build_companion_finder", lambda: finder)
    board = _substitution_board(tmp_path)
    board.spec.protected_test_paths = ["tests/oracle"]
    board.installed_distributions = ["httpx", "responses"]

    review(board)

    assert [o.line_start for o in board.manifest.test_occurrences] == [7]
    assert finder.installed == {"httpx", "responses"}
