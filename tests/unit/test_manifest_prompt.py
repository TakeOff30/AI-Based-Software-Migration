"""The migrator sees one line per (file, member): status, lines used, one example."""

from pathlib import Path

from graph.manifest_prompt import ManifestPromptRenderer, members_named_in_errors
from models import CodeOccurrence, OccurrenceManifest

ROOT = Path("/tmp/t")

BASELINE = (
    "base_urls.py:12: in <module>\n"
    "    from django.conf import settings\n"
    "E   ImportError: cannot import name 'url' from 'django.conf.urls'\n"
    "FAILED tests/test_x.py::test_y - AttributeError: `np.NaN` was removed\n"
)


def occ(path, line, member, snippet, end=None, status="unknown", package="Django"):
    return CodeOccurrence(
        file_path=str(ROOT / path), line_start=line, line_end=end or line, snippet=snippet,
        package_name=package, api_call=member, api_status=status,
        context_before="ctx", context_after="ctx",
    )


def test_error_lines_name_members_but_passing_context_does_not():
    names = members_named_in_errors(BASELINE)

    assert {"url", "NaN"} <= names
    assert "settings" not in names


def test_renders_one_row_per_member_per_file_with_status_lines_and_an_example():
    manifest = OccurrenceManifest(
        occurrences=[
            occ("faktura/admin.py", 3, "gettext", "from django.utils.translation import gettext"),
            occ("base_urls.py", 9, "get_version", "from django import get_version", status="kept"),
            occ("base_urls.py", 12, "url", "from django.conf.urls import url", status="removed"),
            occ("base_urls.py", 20, "url", "    url(r'^admin/', admin.site.urls),", end=21, status="removed"),
        ],
        search_summary="CodeQL scan. Packages: Django=4.",
        empty=False,
    )

    text = ManifestPromptRenderer(ROOT).render(manifest, error_text=BASELINE)

    assert text.startswith("OccurrenceManifest: 4 uses of 3 members in 2 files.")
    assert "removed = the member no longer exists" in text
    assert "CodeQL scan. Packages: Django=4." in text
    assert "## base_urls.py  (/tmp/t/base_urls.py)" in text
    assert "## faktura/admin.py  (/tmp/t/faktura/admin.py)" in text
    # The example prefers a real use over the import line; lines list every use.
    assert "  removed*  Django.url          L12 L20-21  url(r'^admin/', admin.site.urls)," in text
    assert "  kept      Django.get_version  L9          from django import get_version" in text
    assert "  unknown   Django.gettext      L3          from django.utils.translation import gettext" in text
    assert text.index("## base_urls.py") < text.index("## faktura/admin.py")
    assert text.index("removed*  Django.url") < text.index("kept      Django.get_version")
    assert "ctx" not in text


def test_long_line_lists_are_abbreviated_and_removed_rows_lead_within_a_file():
    rows = [occ("m.py", 10 + i, "ndarray", "x: np.ndarray", status="kept", package="numpy") for i in range(12)]
    rows.append(occ("m.py", 765, "NaN", "h.append(np.NaN)", status="removed", package="numpy"))
    manifest = OccurrenceManifest(occurrences=rows, search_summary="s", empty=False)

    text = ManifestPromptRenderer(ROOT).render(manifest, error_text=None)
    body = text.split("## m.py")[1]

    assert body.index("removed   numpy.NaN") < body.index("kept      numpy.ndarray")
    assert "L10 L11 L12 L13 L14 L15 L16 L17 (+4 more)" in body
    assert "*" not in text


def test_empty_and_missing_manifests_render_their_summary():
    empty = OccurrenceManifest(occurrences=[], search_summary="skipped: nothing to scan", empty=True)

    assert ManifestPromptRenderer(ROOT).render(empty, error_text=None) == (
        "OccurrenceManifest: empty. skipped: nothing to scan"
    )
    assert ManifestPromptRenderer(ROOT).render(None, error_text=None) == "OccurrenceManifest: null"


def test_headings_are_repo_relative_even_when_the_root_is_given_relative(tmp_path, monkeypatch):
    # The benchmark spec carries `workspace/repos_x/target/<repo>` while CodeQL
    # reports absolute paths; both must resolve to the same root.
    monkeypatch.chdir(tmp_path)
    root = Path("workspace/target/repo")
    manifest = OccurrenceManifest(
        occurrences=[
            CodeOccurrence(
                file_path=str((tmp_path / root / "pkg/mod.py")), line_start=1, line_end=1,
                snippet="import x", package_name="x", api_call="x",
            )
        ],
        search_summary="s", empty=False,
    )

    text = ManifestPromptRenderer(root).render(manifest, error_text=None)

    assert f"## pkg/mod.py  ({tmp_path / root / 'pkg/mod.py'})" in text


def test_test_harness_rows_render_in_their_own_section_after_production():
    manifest = OccurrenceManifest(
        occurrences=[occ("app.py", 4, "Flask", "app = flask.Flask(__name__)", package="flask")],
        test_occurrences=[
            occ("tests/test_app.py", 12, "test_client", "client = app.test_client()", status="removed", package="flask"),
        ],
        search_summary="CodeQL scan.",
        empty=False,
    )

    text = ManifestPromptRenderer(ROOT).render(manifest, error_text=None)

    production, harness = text.split("# Test harness")
    assert "## app.py" in production and "test_app.py" not in production
    assert "Asserts, expected values, test names and skip markers are checked" in harness
    assert "## tests/test_app.py" in harness
    assert "removed" in harness and "flask.test_client" in harness and "L12" in harness


def test_manifest_with_only_test_harness_rows_still_renders_them():
    manifest = OccurrenceManifest(
        occurrences=[],
        test_occurrences=[occ("tests/test_app.py", 3, "get", "requests.get(url)", package="requests")],
        search_summary="CodeQL scan.",
        empty=True,
    )

    text = ManifestPromptRenderer(ROOT).render(manifest, error_text=None)

    assert text.startswith("OccurrenceManifest: empty.")
    assert "## tests/test_app.py" in text


def test_harness_section_names_the_test_companions():
    from models import TestCompanion

    manifest = OccurrenceManifest(
        occurrences=[],
        test_occurrences=[occ("tests/test_app.py", 6, "add", "responses.add(GET, url)", package="responses")],
        test_companions=[TestCompanion(import_root="responses", distribution="responses", depends_on=["requests"])],
        search_summary="CodeQL scan.",
        empty=True,
    )

    text = ManifestPromptRenderer(ROOT).render(manifest, error_text=None)

    assert "responses requires requests" in text
    assert "responses.add" in text


def test_a_signature_change_is_rendered_under_its_member():
    changed = occ("app.py", 4, "load", "yaml.load(stream)", status="kept", package="PyYAML")
    changed.signature_change = "`Loader` is now required"
    manifest = OccurrenceManifest(
        occurrences=[changed, occ("app.py", 9, "dump", "yaml.dump(data)", status="kept", package="PyYAML")],
        search_summary="scan.", empty=False,
    )

    lines = ManifestPromptRenderer(ROOT).render(manifest, error_text=None).splitlines()

    member_line = next(i for i, line in enumerate(lines) if "PyYAML.load" in line)
    assert lines[member_line + 1] == "        signature: `Loader` is now required"
    assert sum(line.startswith("        signature:") for line in lines) == 1
