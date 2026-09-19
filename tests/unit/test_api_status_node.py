"""Manifest rows are judged against the package's API surface at both versions."""

from graph.api_status_node import ApiStatusAnnotator, annotate_manifest_node
from models import CodeOccurrence, OccurrenceManifest, SBOMDiff, VersionChange
from models.pipeline_state import PipelineState

from tests.conftest import minimal_migration_spec


class FakeSurfaces:
    def __init__(self, surfaces: dict[tuple[str, str], set[str] | None]):
        self._surfaces = surfaces
        self.calls: list[tuple[str, str]] = []

    def paths(self, package: str, version: str) -> set[str] | None:
        self.calls.append((package, version))
        return self._surfaces.get((package, version))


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

    annotated = ApiStatusAnnotator(surfaces).annotate(manifest, diff(numpy=("1.26.4", "2.0.0")))

    assert [o.api_status for o in annotated.occurrences] == ["removed", "kept", "kept", "unknown"]
    assert "numpy 1.26.4 -> 2.0.0: removed 1, kept 2, unknown 1" in annotated.search_summary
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

    annotated = ApiStatusAnnotator(surfaces).annotate(manifest, diff(openpyxl=("2.6.4", "3.1.5")))

    assert [o.api_status for o in annotated.occurrences] == ["removed", "kept", "kept"]


def test_rows_without_a_path_fall_back_to_the_member_name():
    surfaces = FakeSurfaces({
        ("Django", "3.2"): {"django.conf.urls.url", "django.urls.path"},
        ("Django", "4.2"): {"django.urls.path"},
    })
    manifest = OccurrenceManifest(
        occurrences=[occ("url", None, "Django"), occ("path", None, "Django")],
        search_summary="scan.", empty=False,
    )

    annotated = ApiStatusAnnotator(surfaces).annotate(manifest, diff(Django=("3.2", "4.2")))

    assert [o.api_status for o in annotated.occurrences] == ["removed", "kept"]


def test_unavailable_surfaces_and_unlisted_packages_leave_rows_unknown():
    surfaces = FakeSurfaces({("numpy", "2.0.0"): None})
    manifest = OccurrenceManifest(
        occurrences=[occ("NaN", "numpy.NaN"), occ("x", "other.x", "other")],
        search_summary="scan.", empty=False,
    )

    annotated = ApiStatusAnnotator(surfaces).annotate(manifest, diff(numpy=("1.26.4", "2.0.0")))

    assert [o.api_status for o in annotated.occurrences] == ["unknown", "unknown"]
    assert "numpy 1.26.4 -> 2.0.0: API surface unavailable" in annotated.search_summary


def test_node_skips_empty_manifests_and_never_touches_the_original(monkeypatch):
    calls = []
    monkeypatch.setattr(
        "graph.api_status_node._surfaces_for",
        lambda ecosystem, python_version=None: calls.append((ecosystem, python_version)) or FakeSurfaces({}),
    )
    state = PipelineState(migration_spec=minimal_migration_spec(), occurrence_manifest=None)
    assert annotate_manifest_node(state) == {}

    state.occurrence_manifest = OccurrenceManifest(occurrences=[], search_summary="empty", empty=True)
    assert annotate_manifest_node(state) == {}
    assert calls == []

    state.occurrence_manifest = OccurrenceManifest(
        occurrences=[occ("NaN", "numpy.NaN")], search_summary="scan.", empty=False
    )
    update = annotate_manifest_node(state)
    assert update["occurrence_manifest"].occurrences[0].api_status == "unknown"
    assert state.occurrence_manifest.occurrences[0].api_status == "unknown"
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

    annotated = ApiStatusAnnotator(surfaces).annotate(manifest, sbom)

    assert [o.api_status for o in annotated.occurrences] == ["removed", "removed"]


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

    annotated = ApiStatusAnnotator(surfaces).annotate(manifest, diff(numpy=("1.26.4", "2.0.0")))

    assert [o.api_status for o in annotated.occurrences] == ["removed", "kept", "unknown"]
