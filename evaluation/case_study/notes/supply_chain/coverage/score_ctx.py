"""Share of a subject's call sites (R) that passing tests execute, from one per-test coverage run.

usage:
  score_ctx.py <R_pre.csv> <.coverage> <repo> <pytest json report> <uses-TPL regex> <uncovered.csv>

A test counts as TPL-free when its file does not match the regex: a test that imports or patches the
TPL breaks once the TPL is gone, so it cannot judge the migration.
"""
import csv
import json
import re
import sys
from functools import cache
from pathlib import Path

from coverage import CoverageData
from coverage.parser import PythonParser


IMPORT_TIME = ""


@cache
def _parser(path: Path) -> PythonParser:
    parser = PythonParser(text=path.read_text(errors="ignore"))
    parser.parse_source()
    return parser


def read_sites(rows_csv: str) -> list[tuple[str, int, int]]:
    sites = {}
    for r in csv.DictReader(open(rows_csv)):
        sites[(r["file"], int(r["line_start"]))] = int(r["line_end"])
    return [(f, start, end) for (f, start), end in sorted(sites.items())]


def test_file(nodeid: str) -> str:
    return nodeid.split("::", 1)[0]


def tpl_test_files(repo: Path, test_files: set[str], uses: re.Pattern) -> set[str]:
    return {f for f in test_files if (repo / f).is_file() and uses.search((repo / f).read_text(errors="ignore"))}


def line_tests(data: CoverageData, repo: Path, files: set[str]) -> dict[str, dict[int, set[str]]]:
    """Per R file, the node ids of the tests that executed each line ("<nodeid>|run" contexts).
    A line executed while pytest imported the module carries the empty context, IMPORT_TIME."""
    by_suffix = {}
    for measured in data.measured_files():
        for f in files:
            if measured.endswith("/" + f):
                by_suffix[f] = measured
    out = {}
    for f in files:
        measured = by_suffix.get(f)
        lines = data.contexts_by_lineno(measured) if measured else {}
        out[f] = {n: {c.rsplit("|", 1)[0] for c in ctxs} for n, ctxs in lines.items()}
    return out


def site_tests(site: tuple[str, int, int], tests_by_line: dict[int, set[str]], repo: Path) -> set[str]:
    """Coverage records a multi-line statement under its first line only, so each line of the site
    is mapped to the first line of its statement before the lookup."""
    f, start, end = site
    parser = _parser(repo / f)
    found = set()
    for n in range(start, end + 1):
        found |= tests_by_line.get(parser.first_line(n), set())
    return found


def score(sites, tests_by_file, repo, passed: set[str], tpl_files: set[str]):
    """A site that only runs at import time (a module-level import) is credited to the passing tests
    that ran code in the same file: those tests fail if the import breaks."""
    rows = []
    for site in sites:
        by_line = tests_by_file.get(site[0], {})
        found = site_tests(site, by_line, repo)
        tests = found & passed
        if IMPORT_TIME in found:
            tests |= {t for ts in by_line.values() for t in ts} & passed
        free = {t for t in tests if test_file(t) not in tpl_files}
        rows.append((site, bool(tests), bool(free)))
    return rows


def main(rows_csv, coverage_file, repo, report, uses, out_csv):
    repo = Path(repo).resolve()
    sites = read_sites(rows_csv)
    tests = json.load(open(report))["tests"]
    passed = {t["nodeid"] for t in tests if t["outcome"] == "passed"}
    tpl_files = tpl_test_files(repo, {test_file(t["nodeid"]) for t in tests}, re.compile(uses, re.M))
    data = CoverageData(basename=coverage_file)
    data.read()
    rows = score(sites, line_tests(data, repo, {f for f, _, _ in sites}), repo, passed, tpl_files)
    n = len(rows)
    any_hit = sum(a for _, a, _ in rows)
    free_hit = sum(fr for _, _, fr in rows)
    outcomes = {}
    for t in tests:
        outcomes[t["outcome"]] = outcomes.get(t["outcome"], 0) + 1
    print(f"tests: {outcomes}; test files using the TPL: {len(tpl_files)}")
    print(f"R sites executed by passing tests:              {any_hit}/{n} = {any_hit / n:.0%}")
    print(f"R sites executed by passing TPL-free tests:     {free_hit}/{n} = {free_hit / n:.0%}")
    per_file = {}
    for (f, _, _), a, fr in rows:
        u = per_file.setdefault(f, [0, 0, 0])
        u[0] += not fr
        u[1] += not a
        u[2] += 1
    print("files with uncovered sites (not by TPL-free / not by any / sites):")
    for f, (u_free, u_any, total) in sorted(per_file.items(), key=lambda kv: -kv[1][0]):
        if u_free:
            print(f"  {u_free:4} / {u_any:4} / {total:<4} {f}")
    print("TPL test files:", ", ".join(sorted(tpl_files)))
    with open(out_csv, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["file", "line_start", "line_end", "covered_by_any_passing_test"])
        w.writerows((f, s, e, int(a)) for (f, s, e), a, fr in rows if not fr)


if __name__ == "__main__":
    if len(sys.argv) != 7:
        sys.exit(__doc__)
    main(*sys.argv[1:])
