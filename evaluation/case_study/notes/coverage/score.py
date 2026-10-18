"""Helpers for the two-pass coverage run of a subject's Lightning call sites (R).

usage:
  score.py lightning-free <repo>            test files that do not use Lightning, one per line
  score.py passed <pytest json report>...   node ids of the passed tests, one per line
  score.py score <R_pre.csv> <.coverage> <repo> <uncovered.csv>
"""
import csv
import json
import re
import sys
from functools import cache
from pathlib import Path

from coverage import CoverageData
from coverage.parser import PythonParser

USES_LIGHTNING = re.compile(r"^\s*(from|import)\s+(lightning|pytorch_lightning)\b|\bpl\.(Trainer|LightningModule)\b", re.M)


def lightning_test_files(repo: Path) -> set[str]:
    return {
        str(p.relative_to(repo))
        for p in (repo / "tests").rglob("test_*.py")
        if USES_LIGHTNING.search(p.read_text(errors="ignore"))
    }


@cache
def _parser(path: Path) -> PythonParser:
    parser = PythonParser(text=path.read_text(errors="ignore"))
    parser.parse_source()
    return parser


def uncovered_sites(
    sites: list[tuple[str, int, int]], executed: dict[str, set[int]], repo: Path
) -> list[tuple[str, int, int]]:
    """Coverage records a multi-line statement under its first line only, so each site line is
    mapped to the first line of its statement before the lookup."""
    missing = []
    for f, start, end in sites:
        parser = _parser(repo / f)
        if not any(parser.first_line(n) in executed.get(f, set()) for n in range(start, end + 1)):
            missing.append((f, start, end))
    return missing


def _read_sites(rows_csv: str) -> list[tuple[str, int, int]]:
    sites = {}
    for r in csv.DictReader(open(rows_csv)):
        sites[(r["file"], int(r["line_start"]))] = int(r["line_end"])
    return [(f, start, end) for (f, start), end in sorted(sites.items())]


def _executed_lines(coverage_file: str, repo: Path, files: set[str]) -> dict[str, set[int]]:
    data = CoverageData(basename=coverage_file)
    data.read()
    return {f: set(data.lines(str((repo / f).resolve())) or ()) for f in files}


def _score(rows_csv: str, coverage_file: str, repo: Path, out_csv: str) -> None:
    sites = _read_sites(rows_csv)
    executed = _executed_lines(coverage_file, repo, {f for f, _, _ in sites})
    missing = uncovered_sites(sites, executed, repo)
    n, hit = len(sites), len(sites) - len(missing)
    print(f"R sites executed by passing Lightning-free tests: {hit}/{n} = {hit / n:.0%}")
    print("files with uncovered sites (uncovered / sites):")
    per_file = {}
    for f, _, _ in sites:
        per_file.setdefault(f, [0, 0])[1] += 1
    for f, _, _ in missing:
        per_file[f][0] += 1
    for f, (u, total) in sorted(per_file.items(), key=lambda kv: kv[1][0], reverse=True):
        if u:
            print(f"  {u:4} / {total:<4} {f}")
    with open(out_csv, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["file", "line_start", "line_end"])
        w.writerows(missing)


if __name__ == "__main__":
    command, *args = sys.argv[1:]
    if command == "lightning-free":
        repo = Path(args[0]).resolve()
        lightning = lightning_test_files(repo)
        for p in sorted((repo / "tests").rglob("test_*.py")):
            if str(p.relative_to(repo)) not in lightning:
                print(p.relative_to(repo))
    elif command == "passed":
        for report in args:
            for t in json.load(open(report))["tests"]:
                if t["outcome"] == "passed":
                    print(t["nodeid"])
    elif command == "score":
        _score(args[0], args[1], Path(args[2]).resolve(), args[3])
    else:
        sys.exit(__doc__)
