"""Test classes that may judge a migration: all their tests passed and their source does not use the TPL.

usage: eligible_tests.py <checkout> <surefire-reports-dir> <tpl-regex> <eligible.txt>

Prints a summary; writes one fully qualified class name per line.
"""
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def suite_results(reports: Path) -> dict[str, tuple[int, int, int, int]]:
    """class name -> (tests, failures, errors, skipped), summed over the class's report files."""
    results: dict[str, tuple[int, int, int, int]] = {}
    for report in sorted(reports.glob("TEST-*.xml")):
        suite = ET.parse(report).getroot()
        counts = tuple(int(suite.get(key, "0")) for key in ("tests", "failures", "errors", "skipped"))
        before = results.get(suite.get("name"), (0, 0, 0, 0))
        results[suite.get("name")] = tuple(a + b for a, b in zip(before, counts))
    return results


def source_of(checkout: Path, class_name: str) -> Path | None:
    relative = class_name.split("$", 1)[0].replace(".", "/")
    for suffix in (".java", ".kt"):
        found = sorted(checkout.glob(f"**/src/test/*/{relative}{suffix}"))
        if found:
            return found[0]
    return None


def eligible(checkout: Path, reports: Path, tpl: re.Pattern) -> tuple[list[str], dict[str, int]]:
    kept, stats = [], {"classes": 0, "failing": 0, "uses_tpl": 0, "all_skipped": 0, "no_source": 0}
    for name, (tests, failures, errors, skipped) in sorted(suite_results(reports).items()):
        stats["classes"] += 1
        source = source_of(checkout, name)
        if failures or errors:
            stats["failing"] += 1
        elif tests <= skipped:
            stats["all_skipped"] += 1
        elif source is None:
            stats["no_source"] += 1
        elif tpl.search(source.read_text(errors="ignore")):
            stats["uses_tpl"] += 1
        else:
            kept.append(name)
    return kept, stats


if __name__ == "__main__":
    checkout, reports, regex, out = sys.argv[1:]
    kept, stats = eligible(Path(checkout), Path(reports), re.compile(regex))
    Path(out).write_text("".join(f"{name}\n" for name in kept))
    print(stats | {"eligible": len(kept)})
