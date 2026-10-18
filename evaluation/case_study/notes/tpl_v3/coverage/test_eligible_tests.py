import re
from pathlib import Path

from eligible_tests import eligible


def _report(reports: Path, name: str, tests: int, failures: int = 0, errors: int = 0, skipped: int = 0) -> None:
    (reports / f"TEST-{name}.xml").write_text(
        f'<testsuite name="{name}" tests="{tests}" failures="{failures}" errors="{errors}" skipped="{skipped}"/>'
    )


def _source(checkout: Path, name: str, text: str) -> None:
    path = checkout / "mod" / "src" / "test" / "java" / (name.replace(".", "/") + ".java")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_only_passing_classes_that_do_not_use_the_tpl_are_kept(tmp_path):
    reports = tmp_path / "reports"
    reports.mkdir()
    for name, text in {
        "a.Clean": "class Clean {}",
        "a.Broken": "class Broken {}",
        "a.UsesTpl": "import com.alibaba.fastjson.JSON;",
        "a.Skipped": "class Skipped {}",
    }.items():
        _source(tmp_path, name, text)
    _report(reports, "a.Clean", 3)
    _report(reports, "a.Broken", 3, failures=1)
    _report(reports, "a.UsesTpl", 2)
    _report(reports, "a.Skipped", 2, skipped=2)

    kept, stats = eligible(tmp_path, reports, re.compile(r"com\.alibaba\.fastjson"))

    assert kept == ["a.Clean"]
    assert stats == {"classes": 4, "failing": 1, "uses_tpl": 1, "all_skipped": 1, "no_source": 0}


def test_a_nested_class_is_judged_by_its_outer_source_file(tmp_path):
    reports = tmp_path / "reports"
    reports.mkdir()
    _source(tmp_path, "a.Outer", "import com.alibaba.fastjson.JSONObject;")
    _report(reports, "a.Outer$Inner", 1)

    kept, _ = eligible(tmp_path, reports, re.compile(r"com\.alibaba\.fastjson"))

    assert kept == []
