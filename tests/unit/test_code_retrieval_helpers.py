from pathlib import Path

from models import CodeOccurrence
from utils.code_retrieval import (
    CodeRetrievalLimits,
    build_search_summary,
    dedupe_and_cap,
    import_name_for,
    is_production_python_file,
    merge_code_retrieval_limits,
    occurrence_from_row,
)

SOURCE = """import bs4


def parse(markup):
    soup = bs4.BeautifulSoup(
        markup,
        "html.parser",
    )
    return soup.title
"""


def write_source(tmp_path: Path) -> Path:
    path = tmp_path / "app.py"
    path.write_text(SOURCE, encoding="utf-8")
    return path


def row(path: Path, start: int, end: int, member: str = "BeautifulSoup") -> dict[str, str]:
    return {
        "filePath": str(path),
        "startLine": str(start),
        "endLine": str(end),
        "memberName": member,
    }


def occurrence(file_path: str, line: int, api_call: str = "read") -> CodeOccurrence:
    return CodeOccurrence(
        file_path=file_path,
        line_start=line,
        line_end=line,
        snippet="x",
        package_name="pandas",
        api_call=api_call,
    )


def test_import_name_overrides_ignore_case_and_separators():
    assert import_name_for("BeautifulSoup4") == "bs4"
    assert import_name_for("Pillow") == "PIL"
    assert import_name_for("PyYAML") == "yaml"
    assert import_name_for("scikit_learn") == "sklearn"
    assert import_name_for("  python-dateutil ") == "dateutil"


def test_import_name_falls_back_to_normalized_distribution():
    assert import_name_for("Flask-SQLAlchemy") == "flask_sqlalchemy"
    assert import_name_for("my.pkg") == "my_pkg"
    assert import_name_for("requests") == "requests"


def test_production_file_filter():
    assert is_production_python_file(Path("src/app.py"))
    assert not is_production_python_file(Path("src/app.txt"))
    assert not is_production_python_file(Path(".venv/lib/site.py"))
    assert not is_production_python_file(Path("vendor/site-packages/bs4/__init__.py"))
    assert not is_production_python_file(Path("tests/helpers.py"))
    assert not is_production_python_file(Path("src/test_app.py"))
    assert not is_production_python_file(Path("src/app_test.py"))


def test_occurrence_from_row_reads_snippet_and_context(tmp_path):
    path = write_source(tmp_path)
    limits = CodeRetrievalLimits(context_lines=2)

    result = occurrence_from_row(
        row(path, 5, 8),
        package_name="beautifulsoup4",
        target_root=tmp_path,
        limits=limits,
        file_cache={},
    )

    assert result is not None
    assert result.file_path == str(path)
    assert result.line_start == 5
    assert result.line_end == 8
    assert result.snippet == (
        '    soup = bs4.BeautifulSoup(\n'
        '        markup,\n'
        '        "html.parser",\n'
        "    )"
    )
    assert result.context_before == "\ndef parse(markup):"
    assert result.context_after == "    return soup.title"
    # The distribution name, not the import name — the migrator looks it up on PyPI.
    assert result.package_name == "beautifulsoup4"
    assert result.api_call == "BeautifulSoup"


def test_occurrence_from_row_rejects_paths_outside_the_target_repo(tmp_path):
    outside = tmp_path.parent / "elsewhere.py"
    outside.write_text("x = 1\n", encoding="utf-8")

    assert (
        occurrence_from_row(
            row(outside, 1, 1),
            package_name="pandas",
            target_root=tmp_path,
            limits=CodeRetrievalLimits(),
            file_cache={},
        )
        is None
    )


def test_occurrence_from_row_rejects_venv_and_test_files(tmp_path):
    vendored = tmp_path / ".venv" / "lib" / "mod.py"
    vendored.parent.mkdir(parents=True)
    vendored.write_text("x = 1\n", encoding="utf-8")

    test_file = tmp_path / "tests" / "test_app.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text("x = 1\n", encoding="utf-8")

    for path in (vendored, test_file):
        assert (
            occurrence_from_row(
                row(path, 1, 1),
                package_name="pandas",
                target_root=tmp_path,
                limits=CodeRetrievalLimits(),
                file_cache={},
            )
            is None
        )


def test_occurrence_from_row_skips_unreadable_and_malformed_rows(tmp_path):
    path = write_source(tmp_path)
    limits = CodeRetrievalLimits()

    missing = occurrence_from_row(
        row(tmp_path / "gone.py", 1, 1),
        package_name="pandas",
        target_root=tmp_path,
        limits=limits,
        file_cache={},
    )
    out_of_range = occurrence_from_row(
        row(path, 999, 1000),
        package_name="pandas",
        target_root=tmp_path,
        limits=limits,
        file_cache={},
    )
    malformed = occurrence_from_row(
        {"filePath": str(path), "startLine": "nope", "endLine": "1"},
        package_name="pandas",
        target_root=tmp_path,
        limits=limits,
        file_cache={},
    )

    assert missing is None
    assert out_of_range is None
    assert malformed is None


def test_dedupe_and_cap_collapses_duplicates_and_sorts():
    occurrences = [
        occurrence("/repo/b.py", 3, "concat"),
        occurrence("/repo/a.py", 5),
        occurrence("/repo/b.py", 3, "concat"),
    ]

    kept, dropped = dedupe_and_cap(occurrences, CodeRetrievalLimits())

    assert [(o.file_path, o.line_start) for o in kept] == [("/repo/a.py", 5), ("/repo/b.py", 3)]
    assert dropped == 0


def test_dedupe_and_cap_applies_per_file_and_total_caps():
    occurrences = [occurrence("/repo/hot.py", line) for line in range(1, 11)]
    occurrences += [occurrence("/repo/other.py", line) for line in range(1, 4)]

    kept, dropped = dedupe_and_cap(
        occurrences,
        CodeRetrievalLimits(max_occurrences_per_file=2, max_occurrences=3),
    )

    assert len(kept) == 3
    assert [o.file_path for o in kept] == ["/repo/hot.py", "/repo/hot.py", "/repo/other.py"]
    assert dropped == 10


def test_merge_limits_ignores_unknown_and_uncoercible_keys():
    merged = merge_code_retrieval_limits(
        {"context_lines": "5", "max_occurrences": 10, "nonsense": 1, "max_occurrences_per_file": "x"}
    )

    assert merged.context_lines == 5
    assert merged.max_occurrences == 10
    assert merged.max_occurrences_per_file == CodeRetrievalLimits().max_occurrences_per_file
    assert merge_code_retrieval_limits(None) == CodeRetrievalLimits()


def test_search_summary_is_deterministic_and_names_failures():
    summary = build_search_summary(
        target_root=Path("/repo"),
        hits_per_package={"requests": 0, "pandas": 4},
        raw_rows=6,
        kept=4,
        files=2,
        dropped=2,
        failed_packages=["lxml"],
    )

    assert "pandas=4, requests=0" in summary
    assert "6 raw -> 4 occurrences across 2 files" in summary
    assert "Query failures: lxml." in summary


def test_import_name_overrides_cover_distributions_named_after_dotted_or_prefixed_modules():
    # Distribution names that normalise to a module that does not exist:
    # `discord.py` -> `discord_py`, `PyJWT` -> `pyjwt`. Each one silently yields
    # zero CodeQL rows unless mapped to the real import root.
    assert import_name_for("discord.py") == "discord"
    assert import_name_for("github3.py") == "github3"
    assert import_name_for("PyJWT") == "jwt"
    assert import_name_for("pyspellchecker") == "spellchecker"
    assert import_name_for("python-swiftclient") == "swiftclient"
    assert import_name_for("ax-platform") == "ax"


def test_rows_sharing_a_location_collapse_to_the_most_specific_member():
    # Any-depth matching yields one row per API-graph node on the same statement:
    # `sync` and `ModbusTcpClient` for one import line. Keep the member that
    # appears furthest right in the source, which is the deepest one.
    line = "from pymodbus.client.sync import ModbusTcpClient"
    rows = [
        CodeOccurrence(file_path="/t/fatek.py", line_start=4, line_end=4, snippet=line,
                       package_name="pymodbus", api_call="sync"),
        CodeOccurrence(file_path="/t/fatek.py", line_start=4, line_end=4, snippet=line,
                       package_name="pymodbus", api_call="ModbusTcpClient"),
        CodeOccurrence(file_path="/t/fatek.py", line_start=9, line_end=9,
                       snippet="self.client = ModbusTcpClient(address, port)",
                       package_name="pymodbus", api_call="ModbusTcpClient"),
    ]

    kept, dropped = dedupe_and_cap(rows, CodeRetrievalLimits())

    assert [(o.line_start, o.api_call) for o in kept] == [(4, "ModbusTcpClient"), (9, "ModbusTcpClient")]
    # Like exact duplicates, collapsed rows are not "dropped": the summary counts
    # them from the raw row total.
    assert dropped == 0


def test_per_file_cap_spreads_across_members_instead_of_truncating_by_line():
    # A file with many uses of one member (`ndarray` annotations on top) and a
    # single deep call site of another (`NaN` on line 765): the break sits in the
    # deep one. Truncating by line number kept only the annotations.
    rows = [occurrence("/t/minimize.py", line, "ndarray") for line in range(10, 40)]
    rows.append(occurrence("/t/minimize.py", 765, "NaN"))

    kept, dropped = dedupe_and_cap(rows, CodeRetrievalLimits(max_occurrences_per_file=12))

    assert len(kept) == 12
    assert ("NaN", 765) in {(o.api_call, o.line_start) for o in kept}
    assert kept == sorted(kept, key=lambda o: (o.file_path, o.line_start, o.api_call))
    assert dropped == len(rows) - 12


def test_total_cap_keeps_every_file_instead_of_dropping_the_last_ones_by_path():
    # Nine files that each fill the per-file cap: the alphabetically last file
    # used to vanish entirely once the total cap was reached.
    rows = [
        occurrence(f"/t/{name}.py", line)
        for name in ("__init__", "adaptive_filt", "eq", "farina", "prony")
        for line in range(1, 13)
    ]

    kept, dropped = dedupe_and_cap(
        rows, CodeRetrievalLimits(max_occurrences_per_file=12, max_occurrences=20)
    )

    assert len(kept) == 20
    assert {o.file_path for o in kept} == {o.file_path for o in rows}
    assert dropped == len(rows) - 20


def test_codeql_api_paths_fold_to_dotted_names_without_flow_steps():
    from utils.code_retrieval import dotted_api_path

    assert dotted_api_path('moduleImport("numpy").getMember("NaN")') == "numpy.NaN"
    assert (
        dotted_api_path('moduleImport("django").getMember("conf").getMember("urls").getMember("url")')
        == "django.conf.urls.url"
    )
    # Subclass / return / instance steps carry no name and are dropped.
    assert (
        dotted_api_path(
            'moduleImport("marshmallow").getMember("Schema").getASubclass().getReturn().getMember("load")'
        )
        == "marshmallow.Schema.load"
    )
    assert dotted_api_path("") is None
    assert dotted_api_path(None) is None


def test_occurrence_from_row_carries_the_api_path(tmp_path):
    path = write_source(tmp_path)
    r = row(path, 5, 8)
    r["apiPath"] = 'moduleImport("bs4").getMember("BeautifulSoup")'

    occurrence = occurrence_from_row(
        r, package_name="beautifulsoup4", target_root=tmp_path,
        limits=CodeRetrievalLimits(), file_cache={},
    )

    assert occurrence.api_path == "bs4.BeautifulSoup"
    assert occurrence.api_status == "unknown"


def test_default_caps_are_safety_bounds_now_that_the_prompt_aggregates_rows():
    limits = CodeRetrievalLimits()

    assert limits.max_occurrences_per_file >= 100
    assert limits.max_occurrences >= 1000
