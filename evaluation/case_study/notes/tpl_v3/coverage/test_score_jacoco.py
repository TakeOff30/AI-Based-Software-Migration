from pathlib import Path

import pytest

from score_jacoco import executed_lines, score


REPORT = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<!DOCTYPE report PUBLIC "-//JACOCO//DTD Report 1.1//EN" "report.dtd">
<report name="r">
  <package name="tech/powerjob/client">
    <class name="tech/powerjob/client/PowerJobClient" sourcefilename="PowerJobClient.java"/>
    <sourcefile name="PowerJobClient.java">
      <line nr="10" mi="0" ci="3" mb="0" cb="0"/>
      <line nr="11" mi="4" ci="0" mb="0" cb="0"/>
      <line nr="12" mi="1" ci="2" mb="0" cb="0"/>
    </sourcefile>
  </package>
  <package name="tech/powerjob/server">
    <sourcefile name="Util.java">
      <line nr="5" mi="0" ci="1" mb="0" cb="0"/>
    </sourcefile>
  </package>
</report>
"""


@pytest.fixture
def report(tmp_path: Path) -> Path:
    path = tmp_path / "report.xml"
    path.write_text(REPORT)
    return path


def test_executed_lines_keeps_only_lines_with_covered_instructions(report):
    lines = executed_lines(report)
    assert lines["tech/powerjob/client/PowerJobClient.java"] == {10, 12}
    assert lines["tech/powerjob/server/Util.java"] == {5}


def test_site_counts_when_any_line_of_a_multiline_call_ran(report):
    sites = [("powerjob-client/src/main/java/tech/powerjob/client/PowerJobClient.java", 11, 12)]
    covered, uncovered = score(sites, executed_lines(report))
    assert covered == sites and uncovered == []


def test_site_on_a_line_without_covered_instructions_is_uncovered(report):
    sites = [("powerjob-client/src/main/java/tech/powerjob/client/PowerJobClient.java", 11, 11)]
    covered, uncovered = score(sites, executed_lines(report))
    assert covered == [] and uncovered == sites


def test_same_package_path_in_two_modules_is_matched_by_the_source_root(report):
    # Two modules may both contain tech/powerjob/server/Util.java; only a path under a
    # src/main/java root that ends with the report's package path is a match.
    sites = [
        ("powerjob-server/src/main/java/tech/powerjob/server/Util.java", 5, 5),
        ("powerjob-server/src/main/java/tech/powerjob/serverx/Util.java", 5, 5),
    ]
    covered, uncovered = score(sites, executed_lines(report))
    assert covered == sites[:1] and uncovered == sites[1:]
