import pytest
"""Manifest rows are judged against the package's API surface at both versions."""

from graph.api_status import (
    ApiStatusAnnotator,
    annotate_blackboard_manifest,
    describe_parameter_change,
    status_fields,
)
from models import Blackboard, CodeOccurrence, OccurrenceManifest, SBOMDiff, VersionChange

from tests.conftest import minimal_migration_spec


class FakeSurfaces:
    def __init__(
        self,
        surfaces: dict[tuple[str, str], set[str] | None],
        params: dict[tuple[str, str], dict[str, list] | None] | None = None,
    ):
        self._surfaces = surfaces
        self._params = params or {}
        self.calls: list[tuple[str, str]] = []

    def paths(self, package: str, version: str) -> set[str] | None:
        self.calls.append((package, version))
        return self._surfaces.get((package, version))

    def params(self, package: str, version: str) -> dict[str, list] | None:
        return self._params.get((package, version))


def occ(member: str, path: str | None, package: str = "numpy", line: int = 1) -> CodeOccurrence:
    return CodeOccurrence(
        file_path="/t/a.py", line_start=line, line_end=line, snippet="s",
        package_name=package, api_call=member, api_path=path,
    )


def diff(**upgraded: tuple[str, str]) -> SBOMDiff:
    return SBOMDiff(
        upgraded={name: VersionChange(from_version=a, to_version=b) for name, (a, b) in upgraded.items()}
    )


def test_members_missing_from_the_new_surface_but_present_in_the_old_are_removed():
    surfaces = FakeSurfaces({
        ("numpy", "1.26.4"): {"numpy.NaN", "numpy.nan", "numpy.ndarray", "numpy.linalg.norm"},
        ("numpy", "2.0.0"): {"numpy.nan", "numpy.ndarray", "numpy.linalg.norm"},
    })
    manifest = OccurrenceManifest(
        occurrences=[
            occ("NaN", "numpy.NaN"),
            occ("ndarray", "numpy.ndarray"),
            occ("norm", "numpy.linalg.norm"),
            occ("made_up", "numpy.made_up"),
        ],
        search_summary="scan.",
        empty=False,
    )

    result = ApiStatusAnnotator(surfaces).annotate(manifest, diff(numpy=("1.26.4", "2.0.0")))

    assert [o.api_status for o in result.manifest.occurrences] == ["removed", "kept", "kept", "unknown"]
    assert "numpy 1.26.4 -> 2.0.0: removed 1, kept 2, unknown 1" in result.manifest.search_summary
    # One surface per (package, version), whatever the row count.
    assert sorted(set(surfaces.calls)) == [("numpy", "1.26.4"), ("numpy", "2.0.0")]


def test_paths_match_exactly_so_a_moved_class_counts_as_removed():
    # openpyxl 3 moved Worksheet one module down; a tail match on
    # `worksheet.Worksheet` would call the old import path kept.
    surfaces = FakeSurfaces({
        ("openpyxl", "2.6.4"): {"openpyxl.worksheet.Worksheet", "openpyxl.worksheet.worksheet.Worksheet",
                                "openpyxl.Workbook.active"},
        ("openpyxl", "3.1.5"): {"openpyxl.worksheet.worksheet.Worksheet", "openpyxl.Workbook.active"},
    })
    manifest = OccurrenceManifest(
        occurrences=[occ("Worksheet", "openpyxl.worksheet.Worksheet", "openpyxl"),
                     occ("Worksheet", "openpyxl.worksheet.worksheet.Worksheet", "openpyxl"),
                     occ("active", "openpyxl.Workbook.active", "openpyxl")],
        search_summary="scan.", empty=False,
    )

    result = ApiStatusAnnotator(surfaces).annotate(manifest, diff(openpyxl=("2.6.4", "3.1.5")))

    assert [o.api_status for o in result.manifest.occurrences] == ["removed", "kept", "kept"]


def test_rows_without_a_path_fall_back_to_the_member_name():
    surfaces = FakeSurfaces({
        ("Django", "3.2"): {"django.conf.urls.url", "django.urls.path"},
        ("Django", "4.2"): {"django.urls.path"},
    })
    manifest = OccurrenceManifest(
        occurrences=[occ("url", None, "Django"), occ("path", None, "Django")],
        search_summary="scan.", empty=False,
    )

    result = ApiStatusAnnotator(surfaces).annotate(manifest, diff(Django=("3.2", "4.2")))

    assert [o.api_status for o in result.manifest.occurrences] == ["removed", "kept"]


def test_unavailable_surfaces_and_unlisted_packages_leave_rows_unknown():
    surfaces = FakeSurfaces({("numpy", "2.0.0"): None})
    manifest = OccurrenceManifest(
        occurrences=[occ("NaN", "numpy.NaN"), occ("x", "other.x", "other")],
        search_summary="scan.", empty=False,
    )

    result = ApiStatusAnnotator(surfaces).annotate(manifest, diff(numpy=("1.26.4", "2.0.0")))

    assert [o.api_status for o in result.manifest.occurrences] == ["unknown", "unknown"]
    assert "numpy 1.26.4 -> 2.0.0: API surface unavailable" in result.manifest.search_summary


def test_result_reports_totals_removed_members_and_unavailable_packages():
    surfaces = FakeSurfaces({
        ("numpy", "1.26.4"): {"numpy.NaN", "numpy.ndarray"}, ("numpy", "2.0.0"): {"numpy.ndarray"},
        ("Django", "4.2"): None,
    })
    manifest = OccurrenceManifest(
        occurrences=[occ("NaN", "numpy.NaN", line=765), occ("ndarray", "numpy.ndarray"),
                     occ("url", "django.conf.urls.url", "Django")],
        search_summary="scan.", empty=False,
    )

    result = ApiStatusAnnotator(surfaces).annotate(
        manifest, diff(numpy=("1.26.4", "2.0.0"), Django=("3.2", "4.2"))
    )

    assert result.totals == {"removed": 1, "kept": 1, "unknown": 0}
    assert result.unavailable_packages == ["Django"]
    assert result.removed_members("/t") == ["numpy.NaN  a.py:765"]
    assert status_fields(result, "/t") == {
        "api_status": {"removed": 1, "kept": 1, "unknown": 0},
        "removed_members": ["numpy.NaN  a.py:765"],
        "surface_unavailable_packages": ["Django"],
        "signature_changes": 0,
    }
    assert status_fields(None) == {
        "api_status": None, "removed_members": [], "surface_unavailable_packages": [],
        "signature_changes": 0,
    }


def test_blackboard_helper_skips_empty_manifests_and_annotates_in_place(monkeypatch):
    calls = []
    monkeypatch.setattr(
        "graph.api_status.surfaces_for",
        lambda ecosystem, python_version=None: calls.append((ecosystem, python_version))
        or FakeSurfaces({("numpy", "2.0.0"): {"numpy.nan"}, ("numpy", "1.26.4"): {"numpy.NaN"}}),
    )
    spec = minimal_migration_spec()
    spec.sbom_diff.upgraded["numpy"] = VersionChange(from_version="1.26.4", to_version="2.0.0")
    board = Blackboard(spec=spec)
    assert annotate_blackboard_manifest(board) is None

    board.manifest = OccurrenceManifest(occurrences=[], search_summary="empty", empty=True)
    assert annotate_blackboard_manifest(board) is None
    assert calls == []

    board.manifest = OccurrenceManifest(
        occurrences=[occ("NaN", "numpy.NaN")], search_summary="scan.", empty=False
    )
    result = annotate_blackboard_manifest(board)
    assert result.totals["removed"] == 1
    assert board.manifest.occurrences[0].api_status == "removed"
    assert calls == [("pypi", "3.12")]


def test_package_names_match_the_sbom_regardless_of_case_and_separators():
    # The LLM retriever writes package names as it likes ("NumPy", "Flask_JWT_Extended");
    # the SBOM diff keys are distribution names. Both normalise to the PyPI canonical form.
    surfaces = FakeSurfaces({
        ("numpy", "1.26.4"): {"numpy.NaN"}, ("numpy", "2.0.0"): {"numpy.nan"},
        ("Flask-JWT-Extended", "3.25.1"): {"flask_jwt_extended.get_raw_jwt"},
        ("Flask-JWT-Extended", "4.7.1"): {"flask_jwt_extended.get_jwt"},
    })
    manifest = OccurrenceManifest(
        occurrences=[occ("NaN", None, "NumPy"), occ("get_raw_jwt", None, "flask_jwt_extended")],
        search_summary="scan.", empty=False,
    )
    sbom = diff(**{"numpy": ("1.26.4", "2.0.0"), "Flask-JWT-Extended": ("3.25.1", "4.7.1")})

    result = ApiStatusAnnotator(surfaces).annotate(manifest, sbom)

    assert [o.api_status for o in result.manifest.occurrences] == ["removed", "removed"]


def test_free_form_member_names_fall_back_to_their_last_identifier():
    # The LLM retriever writes `np.NaN` or `numpy.linalg.norm(...)`; only the last
    # identifier is comparable with the surface.
    surfaces = FakeSurfaces({
        ("numpy", "1.26.4"): {"numpy.NaN", "numpy.linalg.norm"},
        ("numpy", "2.0.0"): {"numpy.linalg.norm"},
    })
    manifest = OccurrenceManifest(
        occurrences=[occ("np.NaN", None), occ("numpy.linalg.norm(x)", None), occ("np.made_up()", None)],
        search_summary="scan.", empty=False,
    )

    result = ApiStatusAnnotator(surfaces).annotate(manifest, diff(numpy=("1.26.4", "2.0.0")))

    assert [o.api_status for o in result.manifest.occurrences] == ["removed", "kept", "unknown"]


def test_unknown_source_versions_are_not_looked_up():
    # Benchmark tasks without pinned source versions carry "unknown"; there is no
    # surface to fetch for that, so rows can only be kept or unknown, and no
    # install is attempted for the pseudo-version.
    surfaces = FakeSurfaces({("numpy", "2.0.0"): {"numpy.nan"}})
    manifest = OccurrenceManifest(
        occurrences=[occ("nan", "numpy.nan"), occ("NaN", "numpy.NaN")],
        search_summary="scan.", empty=False,
    )

    result = ApiStatusAnnotator(surfaces).annotate(manifest, diff(numpy=("unknown", "2.0.0")))

    assert [o.api_status for o in result.manifest.occurrences] == ["kept", "unknown"]
    assert surfaces.calls == [("numpy", "2.0.0")]



class FakeInterpreter:
    """Surfaces per version plus what a resolution probe would answer."""

    def __init__(self, by_version, resolving):
        self.by_version = by_version
        self.resolving = resolving
        self.probes = []

    def paths(self, version):
        return self.by_version.get(version)

    def resolves(self, version, paths):
        self.probes.append((version, list(paths)))
        known = self.resolving.get(version)
        return None if known is None else {p: p in known for p in paths}


def stdlib_row(path):
    from models import CodeOccurrence

    return CodeOccurrence(file_path="/repo/app.py", line_start=1, line_end=1, snippet="x",
                          package_name="python", api_call=path.rsplit(".", 1)[-1], api_path=path)


def test_interpreter_judge_probes_only_paths_in_neither_surface():
    from graph.api_status import InterpreterJudge
    from models import VersionChange

    interpreter = FakeInterpreter(
        by_version={"3.12.11": {"os.path.join", "collections.abc.Mapping"},
                    "3.6.4": {"os.path.join", "inspect.getargspec"}},
        # `dir()` never listed these; the interpreters answer for them.
        resolving={"3.12.11": {"os.environ.get"}, "3.6.4": {"os.environ.get", "collections.Mapping"}},
    )
    judge = InterpreterJudge(interpreter, VersionChange(from_version="3.6.4", to_version="3.12.11"))
    rows = [stdlib_row(p) for p in ("os.path.join", "inspect.getargspec", "collections.Mapping",
                                    "os.environ.get", "typing.Nope")]

    counts = judge.judge(rows)

    assert [r.api_status for r in rows] == ["kept", "removed", "removed", "kept", "unknown"]
    assert counts == {"kept": 2, "removed": 2, "unknown": 1}
    # New interpreter asked about the three ambiguous paths; the old one only about what it rejected.
    assert interpreter.probes == [
        ("3.12.11", ["collections.Mapping", "os.environ.get", "typing.Nope"]),
        ("3.6.4", ["collections.Mapping", "typing.Nope"]),
    ]
    assert judge.known_modules == {"os", "collections", "inspect"}


def test_interpreter_judge_without_a_new_interpreter_leaves_rows_unknown():
    from graph.api_status import InterpreterJudge
    from models import VersionChange

    interpreter = FakeInterpreter({}, {})
    judge = InterpreterJudge(interpreter, VersionChange(from_version="3.6.4", to_version="3.12.11"))
    rows = [stdlib_row("collections.Mapping")]
    assert not judge.available
    assert judge.judge(rows) == {"unknown": 1} and interpreter.probes == []


def test_annotator_hands_python_rows_to_the_interpreter_judge():
    from graph.api_status import ApiStatusAnnotator, InterpreterJudge
    from models import OccurrenceManifest, SBOMDiff, VersionChange

    interpreter = FakeInterpreter({"3.12.11": set(), "3.6.4": {"imp.load_source"}}, {})
    change = VersionChange(from_version="3.6.4", to_version="3.12.11")
    manifest = OccurrenceManifest(occurrences=[stdlib_row("imp.load_source")], search_summary="s", empty=False)

    class NoPackages:
        def paths(self, package, version):
            raise AssertionError("stdlib rows must not go through the package surfaces")

    result = ApiStatusAnnotator(NoPackages(), InterpreterJudge(interpreter, change)).annotate(
        manifest, SBOMDiff(upgraded={"python": change})
    )
    assert result.totals == {"removed": 1, "kept": 0, "unknown": 0}
    assert result.removed_members("/repo") == ["imp.load_source  app.py:1"]
    assert "python 3.6.4 -> 3.12.11: removed 1" in result.manifest.search_summary


def test_interpreter_judge_reads_agent_rows_as_paths_and_never_by_last_identifier():
    from graph.api_status import InterpreterJudge
    from models import CodeOccurrence, VersionChange

    interpreter = FakeInterpreter(
        by_version={"3.12.11": {"typing.Callable", "collections.abc.Callable", "collections.OrderedDict"},
                    "3.6.4": {"typing.Callable", "collections.abc.Callable", "collections.OrderedDict"}},
        resolving={"3.12.11": set(), "3.6.4": {"collections.Callable"}},
    )
    judge = InterpreterJudge(interpreter, VersionChange(from_version="3.6.4", to_version="3.12.11"))

    def agent_row(member):
        return CodeOccurrence(file_path="/repo/app.py", line_start=5, line_end=5, snippet="x",
                              package_name="python", api_call=member)

    rows = [agent_row("collections.Callable"), agent_row("collections.OrderedDict"),
            agent_row("Callable"), agent_row("c.Callable")]
    judge.judge(rows)

    # The dotted chain is probed like a CodeQL path: 3.6 serves it, 3.12 does not.
    # A bare name or an aliased chain cannot be judged; `Callable` must not become
    # `kept` because `typing.Callable` exists.
    assert [r.api_status for r in rows] == ["removed", "kept", "unknown", "unknown"]


def test_every_use_of_a_package_that_leaves_the_environment_is_removed():
    manifest = OccurrenceManifest(
        occurrences=[occ("get", "requests.get", package="requests"),
                     occ("OAuth1Session", "requests_oauthlib.OAuth1Session", package="requests_oauthlib", line=2),
                     occ("Client", "httpx.Client", package="httpx", line=3)],
        search_summary="scan.", empty=False,
    )
    sbom = SBOMDiff(added={"httpx": "0.28.1"}, removed={"requests": "2.34.2", "requests-oauthlib": "2.0.0"})

    result = ApiStatusAnnotator(FakeSurfaces({})).annotate(manifest, sbom)

    assert [o.api_status for o in result.manifest.occurrences] == ["removed", "removed", "unknown"]
    assert result.totals == {"removed": 2, "kept": 0, "unknown": 0}
    assert "requests: leaves the environment" in result.manifest.search_summary


def test_a_substitution_marks_every_use_of_its_source_libraries_removed(monkeypatch):
    # pyOpenSSL stays installed (OpenSSL.SSL is kept), but the substitution replaces its crypto module.
    monkeypatch.setattr("graph.api_status.surfaces_for", lambda ecosystem, python_version=None: FakeSurfaces({}))
    spec = minimal_migration_spec().model_copy(update={
        "migration_type": "substitution", "source_libraries": ["pyOpenSSL"], "target_libraries": ["cryptography"],
    })
    board = Blackboard(spec=spec)
    board.manifest = OccurrenceManifest(
        occurrences=[occ("X509", "OpenSSL.crypto.X509", package="OpenSSL.crypto")], search_summary="scan.", empty=False,
    )

    result = annotate_blackboard_manifest(board)

    assert board.manifest.occurrences[0].api_status == "removed"
    assert result.totals["removed"] == 1


def test_a_maven_substitution_marks_every_use_under_its_scanned_packages_removed(monkeypatch):
    # Maven rows carry the scanned Java package, not the artifact's group:artifact coordinates.
    monkeypatch.setattr("graph.api_status.surfaces_for", lambda ecosystem, python_version=None: FakeSurfaces({}))
    spec = minimal_migration_spec().model_copy(update={
        "ecosystem": "maven", "migration_type": "substitution", "scan_prefixes": ["com.alibaba.fastjson"],
        "source_libraries": ["com.alibaba:fastjson"], "target_libraries": ["com.google.code.gson:gson"],
        "sbom_diff": SBOMDiff(removed={"com.alibaba:fastjson": "1.2.61"}),
    })
    board = Blackboard(spec=spec)
    board.manifest = OccurrenceManifest(
        occurrences=[occ("JSON.parseObject", None, package="com.alibaba.fastjson"),
                     occ("JSONObject.getString", None, package="com.alibaba.fastjson", line=2),
                     occ("Lists.newArrayList", None, package="com.google.common", line=3)],
        search_summary="scan.", empty=False,
    )

    result = annotate_blackboard_manifest(board)

    assert [o.api_status for o in board.manifest.occurrences] == ["removed", "removed", "unknown"]
    assert result.totals == {"removed": 2, "kept": 0, "unknown": 0}
    assert "replaced by the substitution, every use must go (2 rows)" in board.manifest.search_summary


PK, KW, VAR_KW = "POSITIONAL_OR_KEYWORD", "KEYWORD_ONLY", "VAR_KEYWORD"


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        ([["stream", PK, False], ["Loader", PK, True]], [["stream", PK, False], ["Loader", PK, False]],
         "`Loader` is now required"),
        ([["sentences", PK, True], ["size", PK, True]], [["sentences", PK, True], ["vector_size", PK, True]],
         "`size` renamed to `vector_size`"),
        ([["host", PK, False], ["port", PK, True]], [["host", PK, False], ["port", KW, True]],
         "`port` is now keyword-only"),
        ([["bind", PK, True], ["app", PK, True]], [["bind", PK, True]], "`app` removed"),
        ([["self", PK, False]], [["self", PK, False], ["intents", KW, False]], "`intents` is now required"),
        ([["a", PK, False], ["b", PK, True]], [["a", PK, False], ["b", PK, True]], None),
        ([["a", PK, False], ["b", PK, True]], None, None),
        (None, [["a", PK, False]], None),
        ([["a", PK, False], ["gone", PK, True]], [["a", PK, False], ["kwargs", VAR_KW, False]], None),
    ],
)
def test_describe_parameter_change(old, new, expected):
    assert describe_parameter_change(old, new) == expected


def test_kept_rows_carry_the_signature_change_of_their_api_path():
    surfaces = FakeSurfaces(
        {("PyYAML", "5.1"): {"yaml.load"}, ("PyYAML", "6.0"): {"yaml.load"}},
        params={
            ("PyYAML", "5.1"): {"yaml.load": [["stream", PK, False], ["Loader", PK, True]]},
            ("PyYAML", "6.0"): {"yaml.load": [["stream", PK, False], ["Loader", PK, False]]},
        },
    )
    manifest = OccurrenceManifest(
        occurrences=[occ("load", "yaml.load", "PyYAML"), occ("load", None, "PyYAML", line=2)],
        search_summary="scan.", empty=False,
    )

    result = ApiStatusAnnotator(surfaces).annotate(manifest, diff(PyYAML=("5.1", "6.0")))

    with_path, without_path = result.manifest.occurrences
    assert with_path.api_status == "kept"
    assert with_path.signature_change == "`Loader` is now required"
    assert without_path.signature_change is None
    assert status_fields(result)["signature_changes"] == 1


def test_many_changes_of_one_kind_are_grouped_and_capped():
    """pandas 2.0 made 50 read_csv parameters keyword-only; one line per parameter flooded the prompt."""
    names = [f"p{i}" for i in range(8)]
    old = [["path", PK, False], ["gone1", PK, True], ["gone2", PK, True]] + [[n, PK, True] for n in names]
    new = [["path", PK, False]] + [[n, KW, True] for n in names]

    assert describe_parameter_change(old, new) == (
        "`gone1`, `gone2` removed; "
        "`p0`, `p1`, `p2`, `p3`, `p4` and 3 more are now keyword-only"
    )
